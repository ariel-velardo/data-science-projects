import hashlib
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from helpers import BASE, INDEX_HTML, JPG, FakeSite, station_html
from memoria_ferroviaria import errors
from memoria_ferroviaria.config.settings import AuthorizationScope
from memoria_ferroviaria.crawler.preserve import PartSink, finalize
from memoria_ferroviaria.database.control import DB_RELATIVE, SCHEMA_VERSION, ControlDB, State
from memoria_ferroviaria.inventory.summary import summarize, write_report
from memoria_ferroviaria.processing.backup_import import import_backup

HOME = '<a href="f/vila.htm">V</a><a href="v/est-v.htm">I</a><a href="quebrado.htm">Q</a>'


def site(**extra) -> FakeSite:
    return FakeSite(
        {
            "": HOME,
            "f/vila.htm": station_html(),
            "v/est-v.htm": INDEX_HTML,
            "f/fotos/capa.jpg": JPG,
            "f/fotos/peq/capa-peq.jpg": JPG,  # mesmo conteúdo, outra URL
            "f/fotos/g1.jpg": "<html><body>erro disfarçado</body></html>",
            "f/fotos/patio.jpg": httpx.Response(200, content=b""),
            **extra,
        }
    )


def states(db) -> dict[str, str]:
    return {r["url"].removeprefix(BASE): r["estado"] for r in db.query("SELECT * FROM recursos")}


def bronze_files(storage) -> list[Path]:
    return [p for p in storage.path("bronze").rglob("*") if p.is_file()]


# ---------------------------------------------------------------------- autorização
@pytest.mark.parametrize(
    "change",
    [
        {"bulk_download_enabled": False},
        {"authorization_scope": AuthorizationScope.NONE},
        {"authorization_reference": "  "},
    ],
)
def test_coleta_em_massa_exige_as_tres_condicoes(make_engine, full_settings, change):
    fake = site()
    engine = make_engine(fake, full_settings.model_copy(update=change))
    with pytest.raises(errors.BulkCollectionDisabled):
        engine.collect()
    assert fake.hits == []


def test_escopo_html_nao_baixa_imagens(make_engine, full_settings, db):
    fake = site()
    scope = {"authorization_scope": AuthorizationScope.HTML}
    make_engine(fake, full_settings.model_copy(update=scope)).collect()
    assert fake.count("f/vila.htm") == 1
    assert not [h for h in fake.hits if h.endswith(".jpg")]


# ----------------------------------------------------------------------- inventário
def test_inventario_respeita_limite_e_nao_grava_conteudo(make_engine, settings, storage, db):
    fake = site()
    engine = make_engine(fake, settings)
    assert engine.inventory(2).processed == 2
    assert bronze_files(storage) == []
    assert db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='inventariado'") == 2
    engine.inventory(50)
    assert fake.count("") == 1 and fake.count("f/vila.htm") == 1
    assert states(db)["quebrado.htm"] == State.MISSING
    assert states(db)["http://exemplo.org/x.htm"] == State.EXTERNAL
    names = {r["nome"] for r in db.query("SELECT nome FROM entradas_indice")}
    assert names == {"Vila Fictícia", "Sem Página"}


def test_inventario_repete_erros_de_execucoes_anteriores(make_engine, settings, db):
    fake = FakeSite({"": httpx.Response(500)})
    make_engine(fake, settings).inventory(5)
    assert states(db)[""] == State.ERROR
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2000-01-01T00:00:00+00:00'")
    fake.routes[""] = "<html>ok"
    make_engine(fake, settings).inventory(5)
    assert states(db)[""] == State.INVENTORIED


def test_teto_do_inventario(make_engine, settings):
    engine = make_engine(site(), settings.model_copy(update={"inventory_limit_max": 1}))
    assert engine.inventory(500).processed == 1


def test_medicao_de_midias_usa_head(make_engine, settings, db):
    fake = site()
    engine = make_engine(fake, settings)
    engine.inventory(100)
    engine.inventory(100, measure_media=True)
    methods = {r.method for r in fake.requests if r.url.path.endswith(".jpg")}
    assert methods == {"HEAD"}


# --------------------------------------------------------------------------- coleta
def test_coleta_preserva_bytes_originais(make_engine, storage, db):
    make_engine(site()).collect()
    row = db.query(
        "SELECT v.* FROM versoes v JOIN recursos r ON r.id=v.recurso_id WHERE r.url=?",
        (BASE + "f/vila.htm",),
    )[0]
    data = storage.path(row["caminho"]).read_bytes()
    assert data == station_html().encode("cp1252")
    assert hashlib.sha256(data).hexdigest() == row["sha256"]
    assert json.loads(row["http_json"])["content-type"] == "text/html"
    assert not list(storage.path("temp").iterdir())


def test_duplicados_ocupam_um_arquivo(make_engine, storage, db):
    stats = make_engine(site()).collect()
    assert stats.duplicates == 1
    assert len(list(storage.path("bronze/images").rglob("*.jpg"))) == 1
    assert db.scalar("SELECT COUNT(*) FROM versoes WHERE caminho LIKE 'bronze/images/%'") == 2


def test_html_no_lugar_de_imagem_e_arquivo_vazio_vao_para_quarentena(make_engine, storage, db):
    make_engine(site()).collect()
    current = states(db)
    assert current["f/fotos/g1.jpg"] == current["f/fotos/patio.jpg"] == State.QUARANTINED
    reasons = [json.loads(p.read_text("utf-8"))["motivo"]
               for p in storage.path("quarantine").glob("*.json")]  # fmt: skip
    assert sorted(reasons) == ["HTML recebido no lugar de imagem", "arquivo vazio"]


def test_reexecucao_nao_baixa_de_novo(make_engine, storage, db):
    fake = site()
    engine = make_engine(fake)
    engine.collect()
    hits, files = len(fake.hits), sorted(bronze_files(storage))
    assert engine.collect().processed == 0
    assert len(fake.hits) == hits and sorted(bronze_files(storage)) == files


def test_retomada_apos_interrupcao(make_engine, storage, db):
    fake = site()
    engine = make_engine(fake)
    engine.collect(limit=2)
    done = [h for h in fake.hits if h != "robots.txt"]
    # Simula queda de energia: recurso no meio do download e .part abandonado.
    pending = db.scalar("SELECT id FROM recursos WHERE estado='descoberto' LIMIT 1")
    db.update_resource(pending, estado=State.IN_PROGRESS)
    (storage.path("temp") / "abandonado.part").write_bytes(b"metade")
    engine.collect()
    assert State.IN_PROGRESS not in states(db).values()
    assert not list(storage.path("temp").iterdir())
    assert all(fake.count(h) == 1 for h in done)


def test_ctrl_c_deixa_estado_recuperavel(make_engine, db):
    def interrupt(request):
        raise KeyboardInterrupt

    routes = {"v/est-v.htm": interrupt}
    fake = site(**routes)
    stats = make_engine(fake).collect()
    assert stats.interrupted
    assert states(db)["v/est-v.htm"] == State.DISCOVERED
    fake.routes["v/est-v.htm"] = INDEX_HTML
    make_engine(fake).collect()
    assert states(db)["v/est-v.htm"] == State.COLLECTED


def test_desconexao_do_hd_no_meio_do_download(make_engine, storage, db, probe):
    connected = probe.current

    def unplug(request):
        probe.current = None
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>x")

    fake = site(**{"f/vila.htm": unplug})
    with pytest.raises(errors.StorageDisconnected):
        make_engine(fake).collect()
    probe.current = connected
    fake.routes["f/vila.htm"] = station_html()
    make_engine(fake).collect()
    assert states(db)["f/vila.htm"] == State.COLLECTED
    assert not list(storage.path("temp").iterdir())


def test_espaco_insuficiente_interrompe_a_coleta(make_engine, probe):
    engine = make_engine(site())
    probe.free = 1
    with pytest.raises(errors.InsufficientSpace):
        engine.collect()


def test_versoes_e_desaparecimento_preservam_o_historico(make_engine, storage, db, monkeypatch):
    fake = site()
    make_engine(fake).collect()
    fake.routes["f/vila.htm"] = station_html(use="<b>Uso atual:</b> museu (2030)")
    fake.routes["v/est-v.htm"] = httpx.Response(404)
    # A atualização só reverifica o que é anterior ao início da execução.
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2000-01-01T00:00:00+00:00'")
    make_engine(fake).collect(update=True)
    versions = db.query(
        "SELECT v.atual, v.caminho FROM versoes v JOIN recursos r ON r.id=v.recurso_id "
        "WHERE r.url=? ORDER BY v.id",
        (BASE + "f/vila.htm",),
    )
    assert [v["atual"] for v in versions] == [0, 1]
    assert all(storage.path(v["caminho"]).exists() for v in versions)
    gone = db.query("SELECT * FROM recursos WHERE url=?", (BASE + "v/est-v.htm",))[0]
    assert gone["estado"] == State.MISSING and gone["ausente_desde"]
    assert storage.path(db.current_version(gone["id"])["caminho"]).exists()


def test_atualizacao_condicional_304(make_engine, db):
    stamp = "Wed, 05 Aug 2026 15:45:45 GMT"

    def conditional(request):
        if request.headers.get("if-modified-since") == stamp:
            return httpx.Response(304)
        return httpx.Response(200, headers={"last-modified": stamp}, content=b"<html>ok")

    fake = FakeSite({"": conditional})
    make_engine(fake).collect()
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2000-01-01T00:00:00+00:00'")
    assert make_engine(fake).collect(update=True).unchanged == 1
    assert db.scalar("SELECT COUNT(*) FROM versoes") == 1


def test_update_da_nova_chance_a_quarentena_e_erros(make_engine, db):
    fake = site()
    make_engine(fake).collect()
    assert states(db)["f/fotos/g1.jpg"] == State.QUARANTINED
    fake.routes["f/fotos/g1.jpg"] = JPG + b"agora sim"
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2000-01-01T00:00:00+00:00'")
    make_engine(fake).collect(update=True)
    assert states(db)["f/fotos/g1.jpg"] == State.COLLECTED


def test_banco_da_versao_1_e_atualizado(storage):
    db = ControlDB(storage)
    db.add_resource(BASE, "pagina")
    with db.tx() as c:
        added = ("origem_id", "categoria", "tamanho_gzip", "sorteado", "papel", "classe")
        for column in added:
            c.execute(f"ALTER TABLE recursos DROP COLUMN {column}")
        c.execute("DROP TABLE warc_registros")
        c.execute("PRAGMA user_version=1")
    db.close()
    db = ControlDB(storage)
    assert db.query("SELECT sorteado FROM recursos")[0]["sorteado"] == 0
    assert db.scalar("PRAGMA user_version") == SCHEMA_VERSION
    db.close()


def test_erros_sao_repetidos_em_outra_execucao_ate_o_limite(make_engine, db):
    fake = FakeSite({"": httpx.Response(500)})
    for _ in range(5):
        make_engine(fake).collect()
        with db.tx() as c:
            c.execute("UPDATE recursos SET verificado_em='2000-01-01T00:00:00+00:00'")
    assert db.scalar("SELECT tentativas FROM recursos") == 3
    assert "500" in db.scalar("SELECT ultimo_erro FROM recursos")


def test_redirecionamento_registra_os_dois_enderecos(make_engine, db):
    moved = httpx.Response(301, headers={"location": "/f/vila.htm"})
    make_engine(FakeSite({"": moved, "f/vila.htm": "<html>x"})).collect()
    current = states(db)
    assert (current[""], current["f/vila.htm"]) == (State.REDIRECTED, State.COLLECTED)


def test_arquivo_corrompido_na_bronze_vai_para_quarentena(storage):
    def save():
        sink = PartSink(storage)
        sink.begin()
        sink.write(JPG)
        return finalize(storage, sink, BASE + "x.jpg", "imagem", "site")

    first = save()
    storage.path(first.relative).write_bytes(b"corrompido")
    assert not save().duplicate
    assert storage.path(first.relative).read_bytes() == JPG
    assert len(list(storage.path("quarantine").glob("*.corrompido"))) == 1


# ------------------------------------------------------------- banco e relatórios
def test_pragmas_para_hd_removivel(db):
    assert db.scalar("PRAGMA journal_mode") == "delete"
    assert db.scalar("PRAGMA synchronous") == 3
    assert db.scalar("PRAGMA foreign_keys") == 1


def test_transacao_desfeita_em_erro(db):
    with pytest.raises(RuntimeError), db.tx() as c:
        c.execute("INSERT INTO execucoes (comando, inicio, situacao) VALUES ('x','x','x')")
        raise RuntimeError
    assert db.scalar("SELECT COUNT(*) FROM execucoes") == 0


def test_checkpoint_e_legivel_e_rotativo(storage, db):
    db.add_resource(BASE, "pagina")
    for _ in range(7):
        relative = db.checkpoint()
    assert len(list(storage.path("control/checkpoints").glob("*.sqlite3"))) == 5
    copy = sqlite3.connect(storage.path(relative))
    assert copy.execute("SELECT COUNT(*) FROM recursos").fetchone()[0] == 1
    copy.close()


def test_banco_corrompido_tem_mensagem_clara(storage, db):
    db.close()
    storage.path(DB_RELATIVE).write_bytes(b"lixo" * 500)
    with pytest.raises(errors.StorageWriteError, match="RECOVERY"):
        ControlDB(storage)


def test_estimativas_so_com_amostra(make_engine, storage, db, settings):
    make_engine(site(), settings).inventory(10)
    data = summarize(storage, db, settings)
    assert data["estimativa_segundos"] is None and data["recursos_coletados"] == 0
    text = storage.path(write_report(storage, db, settings)).read_text("utf-8")
    assert "## Dimensionamento" in text and "desconhecido" in text


# --------------------------------------------------------------------------- backup
def test_importacao_de_backup(make_engine, storage, db, tmp_path):
    source = tmp_path / "copia"
    (source / "f" / "fotos").mkdir(parents=True)
    (source / "f" / "vila.htm").write_bytes(station_html().encode("cp1252"))
    (source / "f" / "fotos" / "mapa linha.jpg").write_bytes(JPG)
    fake = site()
    stats = import_backup(make_engine(fake), source, "e-mail do responsável, 01/01/2030")
    assert stats.collected == 2 and fake.hits == []
    assert states(db)["f/fotos/mapa%20linha.jpg"] == State.COLLECTED
    origin = db.query("SELECT origem, http_json FROM versoes")[0]
    assert origin["origem"] == "backup" and "responsável" in origin["http_json"]
    assert (source / "f" / "vila.htm").exists()


def test_importacao_exige_referencia(make_engine, tmp_path):
    with pytest.raises(errors.MemoriaError, match="autorização"):
        import_backup(make_engine(site()), tmp_path, " ")
