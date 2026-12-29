"""Inventário contínuo, censo e painel, com site e HD simulados."""

import json
import re
from itertools import count

import httpx
import pytest

from helpers import GB, JPG, FakeSite, station_html, volume
from memoria_ferroviaria.crawler.engine import Engine
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.errors import ConnectionLost, CrawlBlocked, WrongVolume
from memoria_ferroviaria.inventory.census import take_census
from memoria_ferroviaria.inventory.continuous import OFFLINE_WAITS, ContinuousInventory
from memoria_ferroviaria.inventory.dashboard import write_dashboard
from memoria_ferroviaria.storage.manager import StorageManager

STATIONS = 25


def station(n: int) -> str:
    company = "E. F. Sorocabana" if n % 2 else "E.F. SOROCABANA"
    uf = "MG" if n % 5 == 0 else "SP"
    return (
        station_html(
            name=f"ESTACAO {n}",
            code=f"{uf}-{n:04d}",
            municipality=f"Munic&iacute;pio de Cidade {n % 7}, {uf}",
            opening=f"<b>Inaugura&ccedil;&atilde;o:</b> 16.02.{1870 + n}",
        )
        .replace("Cia. de Ferro Exemplo", company)
        .replace("fotos/patio.jpg", f"fotos/patio{n}.jpg")
    )


@pytest.fixture
def site():
    links = "".join(f'<a href="e{n}.htm">E{n}</a>' for n in range(STATIONS))
    routes = {
        "": '<a href="index_sp.htm">SP</a><a href="sumiu.htm">x</a><a href="copia.htm">c</a>',
        "index_sp.htm": links + '<a href="http://exemplo.org/a.htm">fora</a>',
        "copia.htm": links + '<a href="http://exemplo.org/a.htm">fora</a>',
    }
    for n in range(STATIONS):
        routes[f"e{n}.htm"] = station(n)
        if n % 3:
            routes[f"fotos/patio{n}.jpg"] = JPG + b"x" * 100 * n
    return FakeSite(routes)


def run(engine, sleeps=None, **options):
    waits = sleeps if sleeps is not None else []
    return ContinuousInventory(engine, sleep=waits.append).run(**options)


def test_vai_ate_o_fim_com_pausas_e_sem_repetir_acessos(site, make_engine, settings, db):
    chosen = settings.model_copy(update={"inventory_limit_max": 10})
    sleeps = []
    assert run(make_engine(site, chosen), sleeps)
    census = take_census(db)
    assert census.paginas_lidas == census.paginas_descobertas == STATIONS + 3
    assert len(sleeps) >= 4 and set(sleeps) == {60}
    pages = [hit for hit in site.hits if hit.endswith(".htm") and "/" not in hit]
    assert len(pages) == len(set(pages))
    hits = len(site.hits)
    assert run(make_engine(site, chosen))  # tudo pronto: nenhum acesso novo
    assert len(site.hits) == hits


def test_nao_grava_conteudo_nem_texto_autoral(site, make_engine, settings, db, storage):
    run(make_engine(site, settings))
    write_dashboard(storage, db, settings)
    assert not [p for p in storage.path("bronze").rglob("*") if p.is_file()]
    assert not [p for p in storage.path("warc").rglob("*") if p.is_file()]
    stored = "\n".join(r["dados"] for r in db.query("SELECT dados FROM fatos_estacao"))
    html = storage.path("control/reports/dashboard.html").read_text("utf-8")
    for private in ("Bar do Fim", "Linha inventada", "Texto sint", "Pátio em 1966"):
        assert private not in stored and private not in html


def test_censo(site, make_engine, settings, db):
    run(make_engine(site, settings))
    c = take_census(db)
    assert c.estacoes == STATIONS
    assert dict(c.por_uf) == {"SP": 20, "MG": 5}
    assert dict(c.por_companhia)["Rede Modelo"] == STATIONS and c.companhias == 2
    assert dict(c.por_decada) == {"1870": 10, "1880": 10, "1890": 5}
    assert c.municipios == len({(n % 7, n % 5 == 0) for n in range(STATIONS)})
    assert c.dominios_externos == [("exemplo.org", c.externos)]
    assert any(q["url"].endswith("/sumiu.htm") for q in c.quebrados)
    assert {"copia.htm", "index_sp.htm"} == {
        url.rsplit("/", 1)[1] for url in c.paginas_repetidas[0]["urls"]
    }
    assert c.midias["fotografia"] > 0


def test_tempo_maximo_pausa_e_depois_continua(site, make_engine, settings, db):
    chosen = settings.model_copy(update={"inventory_limit_max": 5})
    clock = iter([0, 0, 0, 999])
    first = ContinuousInventory(
        make_engine(site, chosen), sleep=lambda s: None, clock=lambda: next(clock)
    )
    assert first.run(max_seconds=100) is False
    partial = take_census(db).paginas_lidas
    assert 0 < partial < STATIONS
    assert run(make_engine(site, chosen))
    assert take_census(db).paginas_lidas == STATIONS + 3


class Outage:
    """Internet que cai no acesso `start` e volta depois de `length` tentativas."""

    def __init__(self, site, start, length):
        self.site, self.start, self.length, self.calls = site, start, length, 0

    def __call__(self, request):
        self.calls += 1
        if self.start <= self.calls < self.start + self.length:
            raise httpx.ConnectError("sem rede", request=request)
        return self.site(request)


def test_queda_da_internet_espera_e_continua(site, make_engine, settings, db, monkeypatch):
    # Nos testes as esperas não passam de verdade; o relógio avança a cada consulta.
    ticks = count()
    monkeypatch.setattr(
        "memoria_ferroviaria.crawler.engine.now_iso",
        lambda: f"2026-01-01T{next(ticks):08d}",
    )
    sleeps = []
    engine = make_engine(site, settings)
    engine.fetcher = Fetcher(
        settings, transport=httpx.MockTransport(Outage(site, 8, 12)), sleep=lambda s: None
    )
    assert run(engine, sleeps)
    assert OFFLINE_WAITS[0] in sleeps
    c = take_census(db)
    assert c.paginas_lidas == STATIONS + 3 and c.erros == 0


def test_internet_que_nao_volta_encerra_com_aviso(site, make_engine, settings):
    engine = make_engine(site, settings)
    engine.fetcher = Fetcher(
        settings, transport=httpx.MockTransport(Outage(site, 8, 10**6)), sleep=lambda s: None
    )
    sleeps = []
    with pytest.raises(ConnectionLost):
        run(engine, sleeps)
    assert [s for s in sleeps if s in OFFLINE_WAITS] == list(OFFLINE_WAITS)


def test_bloqueio_do_site_para_tudo(site, make_engine, settings):
    for n in range(STATIONS):
        site.routes[f"e{n}.htm"] = httpx.Response(403)
    with pytest.raises(CrawlBlocked):
        run(make_engine(site, settings))


def test_painel_abre_sem_internet_e_escapa_conteudo(site, make_engine, settings, db, storage):
    site.routes["e1.htm"] = site.routes["e1.htm"].replace(
        "Rede Modelo", "Rede &lt;/script&gt;&lt;img src=x&gt;"
    )
    run(make_engine(site, settings))
    html = storage.path(write_dashboard(storage, db, settings)).read_text("utf-8")
    assert not re.search(r'<(script|link|img)[^>]+(src|href)="?http', html)
    assert "<img src=x>" not in html
    block = re.search(r'id="dados">(.*?)</script>', html, re.S).group(1)
    charts = json.loads(block)
    assert dict(zip(charts[0]["nomes"], charts[0]["valores"], strict=True)) == {"SP": 20, "MG": 5}
    assert "100,0%" in html


def test_painel_sem_dados_nao_inventa_graficos(db, settings, storage):
    html = storage.path(write_dashboard(storage, db, settings)).read_text("utf-8")
    assert 'id="dados">[]</script>' in html and "Nenhuma página lida" in html


def test_capacidade_diferente_bloqueia_a_inicializacao(settings, probe, tmp_path):
    (tmp_path / "hd").mkdir()
    probe.current = volume()
    real = 4000 * GB / 1024**4
    right = settings.model_copy(update={"expected_capacity_tb": round(real, 2)})
    wrong = settings.model_copy(update={"expected_capacity_tb": 1.82})
    with pytest.raises(WrongVolume, match="TB"):
        StorageManager(wrong, probe, tmp_path / "id.json").initialize()
    assert not (tmp_path / "hd" / "Memoria").exists()
    StorageManager(right, probe, tmp_path / "id.json").initialize()


def test_retoma_com_outro_processo_e_outro_banco(site, make_engine, settings, db, storage):
    chosen = settings.model_copy(update={"inventory_limit_max": 10})
    make_engine(site, chosen).inventory(10)
    db.close()
    other = ControlDB(storage)
    try:
        fetcher = Fetcher(chosen, transport=httpx.MockTransport(site), sleep=lambda s: None)
        assert run(Engine(chosen, storage, other, fetcher))
        assert take_census(other).paginas_lidas == STATIONS + 3
        assert site.count("index_sp.htm") == 1
    finally:
        other.close()
