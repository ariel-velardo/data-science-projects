"""Sessões de coleta: limites, quedas de internet, conferência inicial e retomada."""

import json

import httpx
import pytest

from helpers import BASE, JPG, FakeSite, station_html
from memoria_ferroviaria.crawler import preserve
from memoria_ferroviaria.crawler.engine import Engine
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.crawler.preserve import MANIFEST
from memoria_ferroviaria.crawler.reconcile import reconcile
from memoria_ferroviaria.crawler.session import collect_session
from memoria_ferroviaria.errors import (
    BulkCollectionDisabled,
    DatabaseOutdated,
    ServerUnavailable,
    StorageDisconnected,
    StorageWriteError,
)
from memoria_ferroviaria.inventory.continuous import OFFLINE_WAITS
from memoria_ferroviaria.inventory.progress import PROGRESS


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def site(photos: int = 10) -> FakeSite:
    links = "".join(f'<img src="fotos/{i}.jpg">' for i in range(photos))
    images = {f"fotos/{i}.jpg": JPG + bytes([i]) for i in range(photos)}
    return FakeSite({"": f'{links}<a href="f/vila.htm">V</a>', "f/vila.htm": "ola", **images})


@pytest.fixture
def world(storage, db, full_settings):
    """Motor com relógio simulado, internet que pode cair e site falso."""

    class World:
        clock = Clock()
        outage = (0, 0)

        def online(self) -> bool:
            return not self.outage[0] <= self.clock.now < self.outage[1]

        def engine(self, fake, settings=full_settings) -> Engine:
            def respond(request):
                if not self.online():
                    raise httpx.ConnectError("sem rede")
                return fake(request)

            fetcher = Fetcher(
                settings,
                transport=httpx.MockTransport(respond),
                sleep=self.clock.sleep,
                clock=self.clock,
                online=self.online,
            )
            return Engine(settings, storage, db, fetcher)

        def session(self, fake, **options):
            return collect_session(
                self.engine(fake), clock=self.clock, sleep=self.clock.sleep, **options
            )

    return World()


def last_session(db):
    return db.query("SELECT * FROM sessoes ORDER BY id DESC LIMIT 1")[0]


def test_limite_de_tempo_e_retomada(world, db, storage):
    fake = site()
    first = world.session(fake, seconds=20)
    assert (first.situacao, first.detalhe) == ("pausada", "limite de tempo")
    assert 0 < first.stats.processed < 12 and world.clock.now <= 20
    assert db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='em_coleta'") == 0
    assert db.scalar("SELECT COUNT(*) FROM warc_volumes WHERE situacao='aberto'") == 0
    row = last_session(db)
    assert row["fim"] and row["limite_segundos"] == 20 and row["recursos"] == first.stats.processed
    saved = json.loads(storage.path(PROGRESS).read_text("utf-8"))
    assert saved["em_execucao"] is False and saved["preservados"] == first.stats.collected

    second = world.session(fake)
    assert second.finished and first.stats.processed + second.stats.processed == 12
    assert all(fake.count(p) == 1 for p in fake.routes if p != "robots.txt")


def test_limite_de_quantidade_combinado_com_o_de_tempo(world):
    fake = site()
    assert world.session(fake, seconds=3600, limit=4).detalhe == "limite de quantidade"
    assert len(fake.hits) == 5  # robots.txt e quatro recursos
    assert world.session(fake, seconds=6, limit=400).detalhe == "limite de tempo"
    assert world.session(fake).finished


def test_prazo_vencido_durante_a_espera_nao_gasta_tentativa(world, db):
    fake = site(0)
    fake.routes[""] = httpx.Response(503, headers={"retry-after": "300"})
    result = world.session(fake, seconds=60)
    assert result.detalhe == "limite de tempo" and world.clock.now < 60
    row = db.query("SELECT estado, tentativas FROM recursos WHERE url=?", (BASE,))[0]
    assert tuple(row) == ("descoberto", 0)


def test_queda_de_internet_espera_e_continua(world, db):
    fake, waits = site(), []
    world.outage = (10, 200)
    result = world.session(fake, on_wait=lambda s, reason: waits.append((s, reason)))
    assert result.finished and result.stats.errors == 0
    offline = [s for s, reason in waits if "sem internet" in reason]
    assert offline[:4] == [15, 30, 60, 120] and offline[-1] == 10  # confirma antes de seguir
    assert db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='erro'") == 0
    assert last_session(db)["segundos_offline"] == sum(offline)
    assert all(fake.count(p) == 1 for p in fake.routes if p != "robots.txt")


def test_queda_de_internet_respeita_o_limite_da_sessao(world, db):
    world.outage = (10, 10**6)
    result = world.session(site(), seconds=1000)
    assert result.detalhe == "limite de tempo" and world.clock.now == 1000
    assert db.scalar("SELECT MAX(tentativas) FROM recursos WHERE estado<>'coletado'") == 0


def test_sem_internet_desde_o_inicio(world, db):
    world.outage = (0, 100)
    assert world.session(site()).finished


def test_site_fora_do_ar_com_internet_boa(world, db):
    def down(request):
        raise httpx.ConnectTimeout("sem resposta")

    waits = []
    fake = site(40)
    for path in fake.routes:
        if path not in ("robots.txt", ""):
            fake.routes[path] = down
    with pytest.raises(ServerUnavailable, match="A internet funciona"):
        world.session(fake, on_wait=lambda s, reason: waits.append((s, reason)))
    assert [s for s, reason in waits if "site não responde" in reason] == list(OFFLINE_WAITS)
    assert last_session(db)["situacao"] == "falhou"
    # A fila não vira uma lista de indisponíveis: só os poucos que foram mesmo tentados.
    assert db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='descoberto'") > 0


def test_ctrl_c_encerra_em_estado_limpo(world, db, storage):
    fake = site()

    def interrupt(request):
        raise KeyboardInterrupt

    fake.routes["fotos/3.jpg"] = interrupt
    result = world.session(fake)
    assert result.situacao == "interrompida" and result.volume_fechado
    assert not list(storage.path("temp").iterdir())
    fake.routes["fotos/3.jpg"] = JPG
    assert world.session(fake).finished


def test_sessao_exige_autorizacao(world, storage, db, settings):
    fake = site()
    with pytest.raises(BulkCollectionDisabled):
        collect_session(world.engine(fake, settings))
    assert fake.hits == [] and db.scalar("SELECT COUNT(*) FROM sessoes") == 0


def test_arquivo_corrompido_volta_do_warc_sem_acessar_o_site(world, storage, db):
    fake = site()
    world.session(fake)
    image = sorted(storage.path("bronze/images").rglob("*.jpg"))[0]
    good, hits = image.read_bytes(), len(fake.hits)
    image.write_bytes(b"estragado")
    result = world.session(fake)
    assert len(result.reconciliacao.restaurados) == 1 and image.read_bytes() == good
    assert next(storage.path("quarantine").glob("*.corrompido")).read_bytes() == b"estragado"
    assert len(fake.hits) == hits


def test_arquivo_perdido_sem_warc_volta_para_a_fila(world, storage, db, full_settings):
    fake = site()
    off = full_settings.model_copy(update={"warc_mode": "off"})
    collect_session(world.engine(fake, off), clock=world.clock, sleep=world.clock.sleep)
    image = sorted(storage.path("bronze/images").rglob("*.jpg"))[0]
    image.unlink()
    result = collect_session(world.engine(fake, off), clock=world.clock, sleep=world.clock.sleep)
    assert len(result.reconciliacao.a_baixar_de_novo) == 1 == result.stats.processed
    assert image.exists() and db.scalar("SELECT COUNT(*) FROM versoes WHERE atual=1") == 12


def test_queda_entre_preservar_a_pagina_e_ler_os_links(world, storage, db, monkeypatch):
    fake = FakeSite({"": '<a href="f/vila.htm">V</a>', "f/vila.htm": station_html()})

    def power_cut(*args):
        raise RuntimeError("queda de energia")

    with monkeypatch.context() as patch:
        patch.setattr(Engine, "_discover", power_cut)
        with pytest.raises(RuntimeError):
            world.session(fake)
    assert db.scalar("SELECT COUNT(*) FROM recursos") == 1  # os links não foram registrados
    result = world.session(fake)
    assert result.reconciliacao.paginas_relidas == 1
    assert fake.count("") == 1 == fake.count("f/vila.htm")


def test_arquivo_que_difere_do_recebido_nunca_vale(world, storage, db, monkeypatch):
    monkeypatch.setattr(preserve, "sha256_file", lambda path: "0" * 64)
    with pytest.raises(StorageWriteError, match="difere do recebido"):
        world.session(site())
    assert db.scalar("SELECT COUNT(*) FROM versoes") == 0
    assert not storage.path(MANIFEST).exists()
    assert not [p for p in storage.path("bronze").rglob("*") if p.is_file()]


def test_banco_mais_antigo_que_o_acervo_e_recusado(world, storage, db):
    fake = site()
    world.session(fake, limit=2)
    world.session(fake)
    with db.tx() as c:  # o que restaria com um backup feito antes da segunda sessão
        c.execute("DELETE FROM warc_registros WHERE volume_id=2")
        c.execute("DELETE FROM warc_volumes WHERE id=2")
    sizes = [p.stat().st_size for p in sorted(storage.path("bronze/warc").iterdir())]
    with pytest.raises(DatabaseOutdated, match="rebuild-db --base"):
        reconcile(world.engine(fake))
    assert [p.stat().st_size for p in sorted(storage.path("bronze/warc").iterdir())] == sizes


def test_linha_cortada_no_manifesto_nao_estraga_a_seguinte(storage):
    path = storage.path(MANIFEST)
    path.write_bytes(b'{"url": "completa"}\n{"url": "cort')
    storage.append_line(MANIFEST, {"url": "nova"})
    lines = path.read_text("utf-8").splitlines()
    assert lines == ['{"url": "completa"}', '{"url": "cort', '{"url": "nova"}']


def test_redirecionamento_visto_no_inventario_entra_no_warc(world, db):
    moved = httpx.Response(301, headers={"location": "/f/vila.htm"})
    fake = FakeSite({"": '<a href="velha.htm">V</a>', "velha.htm": moved, "f/vila.htm": "ola"})
    world.engine(fake).inventory(10)
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2026-01-01T00:00:00+00:00'")
    world.session(fake)
    query = "SELECT COUNT(*) FROM warc_registros WHERE status_http=301"
    assert db.scalar(query) == 1
    hits = len(fake.hits)
    world.session(fake)
    assert len(fake.hits) == hits and db.scalar(query) == 1


def test_fila_concluida_com_erros_nao_se_diz_perfeita(world):
    fake = site(2)
    fake.routes["fotos/1.jpg"] = httpx.Response(500)
    result = world.session(fake)
    assert result.finished and "1 recursos com erro" in result.detalhe


def test_hd_desconectado_no_meio_da_sessao(world, db, probe):
    fake = site()
    volume = probe.current

    def unplugged(request):
        probe.current = None
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPG)

    fake.routes["fotos/3.jpg"] = unplugged
    with pytest.raises(StorageDisconnected):
        world.session(fake)
    assert last_session(db)["situacao"] == "em_andamento"  # sem HD, não há como registrar o fim
    probe.current = volume
    fake.routes["fotos/3.jpg"] = JPG + b"3"
    assert world.session(fake).finished
    situations = [r[0] for r in db.query("SELECT situacao FROM sessoes ORDER BY id")]
    assert situations == ["interrompida", "concluida"]
    assert db.scalar("SELECT COUNT(*) FROM versoes") == 12
