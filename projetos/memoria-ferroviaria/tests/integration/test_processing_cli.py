import json
import sqlite3

import httpx
import polars as pl
import pytest
from typer.testing import CliRunner

from helpers import BASE as SITE
from helpers import JPG, FakeSite, station_html
from memoria_ferroviaria import cli
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.errors import BulkCollectionDisabled, MemoriaError, StorageUnavailable
from memoria_ferroviaria.inventory.pilot import run_pilot, save_pilot
from memoria_ferroviaria.processing.export import export_station
from memoria_ferroviaria.processing.gold import GOLD_DB, build_gold
from memoria_ferroviaria.processing.silver import process_pages
from memoria_ferroviaria.storage.manager import StorageManager
from memoria_ferroviaria.validation.integrity import validate_archive

FOLDER = "silver/stations/SP/SP-9001-vila-ficticia"


@pytest.fixture
def collected(make_engine):
    """Duas estações homônimas com o mesmo código em páginas diferentes, e uma foto."""
    home = '<a href="f/vila.htm">1</a><a href="mmg/vila.htm">2</a>'
    fake = FakeSite(
        {"": home, "f/vila.htm": station_html(), "mmg/vila.htm": station_html(),
         "f/fotos/capa.jpg": JPG}
    )  # fmt: skip
    make_engine(fake).collect()
    return fake


def test_silver_completa_e_sem_colisao(collected, storage, db):
    assert process_pages(storage, db).stations == 2
    folders = sorted(p.name for p in storage.path("silver/stations/SP").iterdir())
    assert len(folders) == 2 and folders[0] == "SP-9001-vila-ficticia"
    assert {p.name for p in storage.path(FOLDER).iterdir()} == {
        "conteudo_completo.txt", "historia_estacao.txt", "historia_linha.txt",
        "depoimentos.txt", "referencias.txt", "metadados.json", "creditos.json", "midias.json",
    }  # fmt: skip
    media = json.loads(storage.path(f"{FOLDER}/midias.json").read_text("utf-8"))
    cover = next(m for m in media if m["url"].endswith("capa.jpg"))
    assert cover["caminho"].startswith("bronze/images/")
    assert "Fictícia" in storage.path(f"{FOLDER}/conteudo_completo.txt").read_text("utf-8")


def test_processamento_idempotente(collected, storage, db):
    process_pages(storage, db)
    with db.tx() as c:  # separa no tempo a coleta e o processamento
        c.execute("UPDATE versoes SET coletado_em='2000-01-01T00:00:00+00:00'")
    before = storage.path(f"{FOLDER}/metadados.json").stat().st_mtime_ns
    again = process_pages(storage, db)
    assert again.stations == 0 and again.skipped == 3
    assert storage.path(f"{FOLDER}/metadados.json").stat().st_mtime_ns == before


def test_gold_sqlite_e_parquet(collected, storage, db):
    process_pages(storage, db)
    counts = build_gold(storage, db)
    assert counts["estacoes"] == 2 and counts["companhias"] == 4
    frame = pl.read_parquet(storage.path("gold/parquet/datas.parquet"))
    approx = frame.filter(pl.col("original") == "c.1902 (antiga)")
    assert approx["aproximada"].all() and approx["inicio"].null_count() == approx.height
    conn = sqlite3.connect(storage.path(GOLD_DB))
    assert conn.execute("SELECT DISTINCT km, km_original FROM estacoes").fetchall() == [
        (117.45, "117,450 (1935)")
    ]
    conn.close()
    assert build_gold(storage, db) == counts


def test_paginas_sem_ficha_chegam_a_silver_e_a_gold(collected, storage, db):
    assert process_pages(storage, db).other_pages == 1
    folder = next(storage.path("silver/pages").iterdir())
    assert json.loads((folder / "metadados.json").read_text("utf-8"))["categoria"] == "outra"
    assert (folder / "conteudo_completo.txt").read_text("utf-8").strip() == "12"
    assert build_gold(storage, db)["paginas"] == 3


def test_pasta_da_silver_perdida_e_refeita(collected, storage, db):
    process_pages(storage, db)
    storage.path(f"{FOLDER}/metadados.json").unlink()
    assert process_pages(storage, db).stations >= 1
    assert storage.path(f"{FOLDER}/metadados.json").exists()


def test_original_ausente_e_relatado_sem_apagar_o_resultado_anterior(collected, storage, db):
    process_pages(storage, db)
    for page in storage.path("bronze/html").rglob("*.htm"):
        page.unlink()
    stats = process_pages(storage, db, force=True)
    assert len(stats.failures) == 3 and "FileNotFoundError" in stats.failures[0]
    assert build_gold(storage, db)["estacoes"] == 2


def test_gold_vazia(storage, db):
    assert build_gold(storage, db)["estacoes"] == 0


def test_validacao_detecta_corrupcao_e_ausencia(collected, storage, db):
    process_pages(storage, db)
    build_gold(storage, db)
    assert validate_archive(storage, db).ok
    image = next(storage.path("bronze/images").rglob("*.jpg"))
    image.write_bytes(b"x")
    storage.path(f"{FOLDER}/creditos.json").unlink()
    problems = " ".join(validate_archive(storage, db).problems)
    assert "SHA-256 não confere" in problems and "creditos.json" in problems


def test_exportacao_autossuficiente(collected, storage, db):
    process_pages(storage, db)
    with pytest.raises(MemoriaError, match="mais de uma página"):
        export_station(storage, db, "SP-9001")
    key = json.loads(storage.path(f"{FOLDER}/metadados.json").read_text("utf-8"))["id_interno"]
    relative, copied, missing = export_station(storage, db, key)
    assert copied == 1 and missing > 0
    exported = storage.path(relative)
    media = json.loads((exported / "midias.json").read_text("utf-8"))
    local = next(m for m in media if m["caminho"])
    assert (exported / local["caminho"]).read_bytes() == JPG


def test_piloto_nao_grava_textos_autorais(settings, storage):
    fake = FakeSite({"f/vila.htm": station_html()})
    fetcher = Fetcher(settings, transport=httpx.MockTransport(fake), sleep=lambda s: None)
    items = run_pilot(fetcher, ("f/vila.htm", "f/sumiu.htm"))
    assert items[0].checked > 10 and not items[0].mismatches
    assert items[1].error == "HTTP 404"
    text = storage.path(save_pilot(storage, items)).read_text("utf-8")
    everything = text + "".join(
        p.read_text("utf-8") for p in storage.path("control/reports").glob("*.json")
    )
    assert "SP-9001" in text and "| fechamento | 0/1 | todas |" in text
    assert "Linha inventada" not in everything and "Bar do Fim" not in everything


# ------------------------------------------------------------------------------ CLI
@pytest.fixture
def run(monkeypatch, settings, manager, probe, tmp_path):
    """Executa a CLI com o HD simulado e um site falso."""
    fake = FakeSite({"": '<a href="f/vila.htm">V</a>', "f/vila.htm": station_html()})
    state = {"settings": settings}
    monkeypatch.setattr(cli, "load_settings", lambda: state["settings"])
    monkeypatch.setattr(
        cli, "StorageManager", lambda s: StorageManager(s, probe, manager.identity_path)
    )
    monkeypatch.setattr(
        cli,
        "Fetcher",
        lambda s: Fetcher(s, transport=httpx.MockTransport(fake), sleep=lambda x: None),
    )
    monkeypatch.setattr(cli.console, "width", 200, raising=False)

    def invoke(*args, **kwargs):
        return CliRunner().invoke(cli.app, list(args), **kwargs)

    invoke.site, invoke.state = fake, state
    return invoke


def test_cli_fluxo_completo(run, full_settings, storage):
    assert "Tudo certo" in run("doctor").output or cli.sys.prefix == cli.sys.base_prefix
    assert run("inventory", "--limit", "5").exit_code == 0
    assert "bloqueada" in run("collect", "--dry-run").output
    run.state["settings"] = full_settings
    assert "Volume WARC fechado" in run("collect").output  # cada sessão fecha o seu
    assert run("resume").exit_code == 0
    assert run("process").exit_code == 0
    assert run("validate").exit_code == 0
    status = run("status")
    assert "Recursos coletados" in status.output and "dados insuficientes" in status.output
    assert run("report").exit_code == 0
    assert "desconhecido" in run("estimate").output or "medido" in run("estimate").output
    assert "Índice com" in run("warc", "indexar").output
    assert "Recuperado" in run("warc", "extrair", f"{SITE}f/vila.htm").output
    assert "Não há volume" in run("warc", "fechar").output
    assert "Exportado" in run("export-station", "SP-9001").output
    assert run("validate").exit_code == 0
    logs = list(storage.path("logs").glob("*.jsonl"))
    events = [json.loads(line)["evento"] for line in logs[0].read_text("utf-8").splitlines()]
    assert "execucao_iniciada" in events and "execucao_encerrada" in events


def test_cli_coleta_bloqueada_nao_toca_no_hd_nem_no_site(run, manager):
    result = run("collect")
    assert isinstance(result.exception, BulkCollectionDisabled)
    assert run.site.hits == [] and not manager.root.exists()


def test_cli_hd_ausente(run, probe):
    probe.current = None
    assert isinstance(run("status").exception, StorageUnavailable)
    result = run("doctor")
    assert result.exit_code == 1 and "não encontrado" in result.output


def test_cli_doctor_distingue_falta_de_inicializacao(run, manager, monkeypatch):
    monkeypatch.setattr(cli.sys, "base_prefix", "outro")  # simula a .venv ativa
    result = run("doctor")
    assert result.exit_code == cli.EXIT_NEEDS_INIT and "Falta só inicializar" in result.output
    manager.initialize()
    assert run("doctor").exit_code == 0


def test_cli_init_storage_pede_confirmacao(run, manager):
    assert run("init-storage", input="nao\n").exit_code == 1
    assert not manager.root.exists()
    assert run("init-storage", input="sim\n").exit_code == 0
    assert manager.marker_path.exists()


def test_cli_piloto_sem_gravar_dispensa_o_hd(run, probe, monkeypatch):
    probe.current = None
    monkeypatch.setattr(cli, "run_pilot", lambda f, on_item: run_pilot(f, ("f/vila.htm",), on_item))
    result = run("pilot", "--sem-gravar")
    assert result.exit_code == 0 and "SP-9001" in result.output


def test_cli_importa_backup_e_segue_ate_a_gold(run, storage, tmp_path):
    source = tmp_path / "copia" / "f"
    source.mkdir(parents=True)
    (source / "vila.htm").write_bytes(station_html().encode("cp1252"))
    result = run("import-backup", str(tmp_path / "copia"), "--autorizacao", "e-mail de teste")
    assert result.exit_code == 0 and run.site.hits == []
    assert run("process").exit_code == 0
    assert run("validate").exit_code == 0
    conn = sqlite3.connect(storage.path(GOLD_DB))
    assert conn.execute("SELECT codigo FROM estacoes").fetchall() == [("SP-9001",)]
    conn.close()
