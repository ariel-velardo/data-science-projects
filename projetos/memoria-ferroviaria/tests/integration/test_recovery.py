"""Backup, restauração e reconstrução do banco, sempre com acervo sintético."""

import json

import httpx
import pytest
from test_processing_cli import run  # noqa: F401 (fixture)

from helpers import JPG, FakeSite, station_html
from memoria_ferroviaria import cli
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.crawler.preserve import MANIFEST
from memoria_ferroviaria.crawler.session import collect_session
from memoria_ferroviaria.database import recovery
from memoria_ferroviaria.database.control import DB_RELATIVE, ControlDB
from memoria_ferroviaria.errors import (
    BulkCollectionDisabled,
    MemoriaError,
    StorageWriteError,
)
from memoria_ferroviaria.utils.lock import single_instance

WARC_ROWS = (
    "SELECT v.nome, v.situacao, v.sha256, r.tipo, r.record_id, r.url, r.status_http, r.mime, "
    "r.sha256, r.tamanho, r.posicao, r.comprimento, u.url FROM warc_registros r "
    "JOIN warc_volumes v ON v.id=r.volume_id LEFT JOIN recursos u ON u.id=r.recurso_id "
    "ORDER BY v.nome, r.posicao"
)
RESOURCES = (
    # Em um redirecionamento, a coleta guarda o status final, e o WARC, o do próprio endereço.
    "SELECT url, tipo, estado, CASE WHEN estado<>'redirecionado' THEN status_http END, "
    "content_type, modificado_em, url_final, categoria, "
    "sha256_lido, profundidade FROM recursos ORDER BY url"
)
VERSIONS = (
    "SELECT r.url, v.sha256, v.tamanho, v.caminho, v.coletado_em, v.origem, v.http_json, v.atual "
    "FROM versoes v JOIN recursos r ON r.id=v.recurso_id ORDER BY r.url, v.id"
)


@pytest.fixture
def archive(make_engine, storage, db):
    """Acervo com página alterada, foto repetida, redirecionamento, 404 e quarentena."""
    fake = FakeSite(
        {
            "": '<a href="f/vila.htm">V</a><a href="velha.htm">x</a><a href="sumiu.htm">y</a>'
            '<img src="a.jpg"><img src="b.jpg"><img src="falsa.jpg">',
            "velha.htm": httpx.Response(301, headers={"location": "/f/vila.htm"}),
            "f/vila.htm": station_html(),
            "a.jpg": JPG,
            "b.jpg": JPG,
            "falsa.jpg": "<html>aviso</html>",
        }
    )
    collect_session(make_engine(fake), sleep=lambda s: None)
    fake.routes["f/vila.htm"] = station_html(code="SP-9002")
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2026-01-01T00:00:00+00:00'")
    make_engine(fake).collect(update=True)
    return fake


def rows(db, sql):
    return [tuple(r) for r in db.query(sql)]


def test_reconstrucao_so_com_os_arquivos_e_fiel(archive, storage, db, full_settings):
    before = {sql: rows(db, sql) for sql in (WARC_ROWS, RESOURCES, VERSIONS)}
    original = storage.path(DB_RELATIVE).read_bytes()
    trial = recovery.rebuild(storage, full_settings)
    assert trial.ok and trial.saida is None and not storage.path("control/backups").exists()
    built = recovery.rebuild(storage, full_settings, "novo.sqlite3")
    assert built.ok and built.contagens == built.atuais and not built.faltam_no_reconstruido
    assert storage.path(DB_RELATIVE).read_bytes() == original
    new = recovery.check_copy(storage, built.saida)
    for sql, expected in before.items():
        assert rows(new, sql) == expected
    new.close()


def test_reconstrucao_nunca_sobrescreve(archive, storage, full_settings):
    for name in (DB_RELATIVE, DB_RELATIVE.upper().replace("SQLITE3", "sqlite3")):
        with pytest.raises(MemoriaError, match="nunca é sobrescrito"):
            recovery.rebuild(storage, full_settings, name)
    recovery.rebuild(storage, full_settings, "novo.sqlite3")
    with pytest.raises(MemoriaError, match="já existe"):
        recovery.rebuild(storage, full_settings, "novo.sqlite3")
    with pytest.raises(MemoriaError, match="terminado em .sqlite3"):
        recovery.rebuild(storage, full_settings, "novo.txt")


def test_reconstrucao_com_arquivo_perdido_e_linha_cortada(archive, storage, full_settings):
    image = next(storage.path("bronze/images").rglob("*.jpg"))
    image.unlink()
    with storage.path(MANIFEST).open("ab") as handle:
        handle.write(b'{"url": "https://www.esta')
    built = recovery.rebuild(storage, full_settings)
    assert not built.ok and "ausente ou alterado" in built.problemas[0]
    assert any("incompleta" in text for text in built.avisos)
    assert len(built.faltam_no_reconstruido) == 2  # os dois endereços da mesma foto


def test_captura_cortada_no_fim_do_warc(archive, storage, full_settings, db):
    complete = db.scalar("SELECT COUNT(*) FROM warc_registros")
    volume = sorted(storage.path("bronze/warc").iterdir())[-1]
    volume.write_bytes(volume.read_bytes()[:-20])  # a última requisição ficou pela metade
    built = recovery.rebuild(storage, full_settings)
    assert built.contagens["registros WARC"] == complete - 2
    assert any("captura incompleta" in t or "interrompida" in t for t in built.avisos)


def test_base_traz_o_que_os_arquivos_nao_guardam(make_engine, storage, db, full_settings):
    fake = FakeSite({"": '<img src="a.jpg"><img src="b.jpg">', "a.jpg": JPG, "b.jpg": JPG + b"2"})
    make_engine(fake).inventory(5)
    db.mark_revisits([(1, "decisao_manual")])
    saved = recovery.backup(storage, db)
    collect_session(make_engine(fake), sleep=lambda s: None)
    without = recovery.rebuild(storage, full_settings, "sem.sqlite3")
    with_base = recovery.rebuild(storage, full_settings, "com.sqlite3", saved)
    assert without.contagens["coletados"] == with_base.contagens["coletados"] == 3
    query = "SELECT COUNT(*) FROM revisitas WHERE motivo='decisao_manual'"
    counts = []
    for name in (without.saida, with_base.saida):
        copy = recovery.check_copy(storage, name)
        counts.append(copy.scalar(query))
        copy.close()
    assert counts == [0, 1]


def test_restauracao_guarda_o_banco_atual(archive, storage, db):
    saved = recovery.backup(storage, db)
    db.close()
    current = storage.path(DB_RELATIVE)
    current.write_bytes(b"corrompido" * 100)
    replaced = recovery.restore(storage, saved)
    assert storage.path(replaced).read_bytes() == b"corrompido" * 100
    again = ControlDB(storage)
    assert not again.integrity_problems() and again.scalar("SELECT COUNT(*) FROM versoes") > 0
    again.close()


def test_restauracao_recusa_copia_ruim(archive, storage, db):
    saved = storage.path(recovery.backup(storage, db))
    data = bytearray(saved.read_bytes())
    data[len(data) // 2] ^= 255
    saved.write_bytes(data)
    before = storage.path(DB_RELATIVE).read_bytes()
    with pytest.raises(MemoriaError, match="SHA-256"):
        recovery.restore(storage, storage.relative(saved))
    storage.path("control/backups/outro.sqlite3").write_bytes(b"nao e um banco")
    with pytest.raises(MemoriaError):
        recovery.restore(storage, "control/backups/outro.sqlite3")
    assert storage.path(DB_RELATIVE).read_bytes() == before


def test_banco_sumido_nao_vira_banco_vazio(archive, storage, db):
    db.close()
    storage.path(DB_RELATIVE).unlink()
    with pytest.raises(StorageWriteError, match="restore-db"):
        ControlDB(storage)
    assert not storage.path(DB_RELATIVE).exists()


# ------------------------------------------------------------------------------ CLI
def test_cli_backup_reconstrucao_e_restauracao(run, full_settings, storage):  # noqa: F811
    run.state["settings"] = full_settings
    assert run("collect", "--max-horas", "1").exit_code == 0
    assert "Backup conferido" in run("backup-db").output
    assert "nada foi gravado" in run("rebuild-db", "--dry-run").output
    assert isinstance(run("rebuild-db").exception, MemoriaError)
    assert "restore-db novo.sqlite3" in run("rebuild-db", "--output", "novo.sqlite3").output
    assert "Nada foi alterado" in run("restore-db", "novo.sqlite3", input="nao\n").output
    assert "Cópia ativada" in run("restore-db", "novo.sqlite3", "--confirmar").output
    assert run("validate").exit_code == 0
    assert "Reconciliação" in run("reconciliar").output
    assert "Páginas abertas" in run("warc", "conferir").output
    hits = len(run.site.hits)
    assert run("collect").exit_code == 0 and len(run.site.hits) == hits


def test_cli_limite_pausa_com_codigo_proprio(run, full_settings, storage):  # noqa: F811
    run.state["settings"] = full_settings
    result = run("collect", "--max-horas", "1", "--limit", "1")
    assert result.exit_code == cli.EXIT_PAUSED and "limite de quantidade" in result.output
    assert run("resume", "--max-horas", "1").exit_code == 0


def test_cli_retomada_obedece_a_autorizacao(run, settings, full_settings, storage):  # noqa: F811
    run.state["settings"] = full_settings
    run("collect", "--limit", "1")
    run.state["settings"] = settings
    hits = len(run.site.hits)
    assert isinstance(run("resume").exception, BulkCollectionDisabled)
    assert len(run.site.hits) == hits


def test_cli_retomar_inventario_terminado_nao_acessa_o_site(run, storage):  # noqa: F811
    run("inventory", "--limit", "50")
    hits = len(run.site.hits)
    assert "já terminou" in run("resume").output and len(run.site.hits) == hits


def test_cli_panorama_para_o_menu(run, storage, probe):  # noqa: F811
    run("inventory", "--limit", "5")
    output = run("panorama", "--json").output.strip()
    data = json.loads(output)
    assert output.isascii() and data["hd_conectado"] and not data["coleta_liberada"]
    assert data["paginas_lidas"] == 2 and data["segundos_restantes"] is None
    assert "BLOQUEADA" in run("panorama").output
    with single_instance(storage.path("control/execucao.lock")):
        busy = json.loads(run("panorama", "--json").output)
    assert busy["em_execucao"] and "Já existe uma execução" in busy["mensagem"]
    probe.current = None
    assert json.loads(run("panorama", "--json").output)["mensagem"]


def test_cli_consultas_sem_acessar_o_site(run, storage):  # noqa: F811
    run("inventory", "--limit", "5")
    hits = len(run.site.hits)
    assert "Livre" in run("espaco").output
    assert "À espera da coleta" in run("pendencias").output
    ready = run("prontidao").output
    assert "Simulação de ponta a ponta" in ready and "BULK_DOWNLOAD_ENABLED" in ready
    assert len(run.site.hits) == hits


def test_fetcher_real_tem_sonda_e_o_de_teste_nao(settings):
    real = Fetcher(settings)
    assert real.online is not None
    real.close()
    fake = Fetcher(settings, transport=httpx.MockTransport(FakeSite()))
    assert fake.online is None
