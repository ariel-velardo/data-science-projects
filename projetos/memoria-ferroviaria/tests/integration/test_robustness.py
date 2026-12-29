"""Falhas isoladas por página, classificação de mídias, reprocessamento e retomada."""

import csv
import json
import sqlite3

import httpx
import pytest

from helpers import BASE, JPG, FakeSite, station_html
from memoria_ferroviaria.crawler import engine as engine_module
from memoria_ferroviaria.crawler.engine import MAX_CONSECUTIVE_FAILURES, MAX_RECENT_FAILURES
from memoria_ferroviaria.database.control import SCHEMA_VERSION, ControlDB, State
from memoria_ferroviaria.errors import (
    ExtractionBlocked,
    InsufficientSpace,
    StorageDisconnected,
    StorageWriteError,
    WrongVolume,
)
from memoria_ferroviaria.inventory.census import take_census
from memoria_ferroviaria.inventory.continuous import ContinuousInventory
from memoria_ferroviaria.inventory.quality import quality, reclassify, write_quality
from memoria_ferroviaria.parsers import station as station_module

BROKEN = "falha provocada"


def site(n=4, **options):
    routes = {"": "".join(f'<a href="e{i}.htm">E{i}</a>' for i in range(n))}
    for i in range(n):
        routes[f"e{i}.htm"] = station_html(name=f"ESTACAO {i}", code=f"SP-{i:04d}", **options)
    return FakeSite(routes)


def break_pages(monkeypatch, names, target="_parse_histories", exc=IndexError):
    """Faz uma etapa do parser falhar só nas páginas indicadas."""
    original_parse, original = station_module.parse_station, getattr(station_module, target)
    current = {}

    def parse(data, url, *args, **kwargs):
        current["url"] = url
        return original_parse(data, url, *args, **kwargs)

    def wrapped(*args, **kwargs):
        if current["url"].removeprefix(BASE) in names:
            raise exc(BROKEN)
        return original(*args, **kwargs)

    monkeypatch.setattr(engine_module, "parse_station", parse)
    monkeypatch.setattr(station_module, target, wrapped)


def facts(db, name):
    rows = db.query(
        "SELECT f.dados, f.erro FROM fatos_estacao f JOIN recursos r ON r.id=f.recurso_id "
        "WHERE r.url=?",
        (BASE + name,),
    )
    return json.loads(rows[0]["dados"]), rows[0]["erro"]


def classes(db):
    rows = db.query("SELECT url, classe FROM recursos WHERE tipo='imagem'")
    return {r["url"].removeprefix(BASE): r["classe"] for r in rows}


# ----------------------------------------------------------------- falhas por página
def test_municipio_vazio_nao_interrompe_o_inventario(make_engine, settings, db):
    fake = site()
    fake.routes["e1.htm"] = station_html(name="TAQUARAS", municipality="Município de , RO")
    make_engine(fake, settings).inventory(50)
    data, error = facts(db, "e1.htm")
    assert data["municipio"] is None and data["uf"] == "RO" and error is None
    assert data["nome"]["normalizado"] == "TAQUARAS" and data["companhias"]
    assert "município ausente na página" in data["alertas"]
    assert take_census(db).estacoes == 4


def test_falha_em_uma_pagina_fica_registrada_e_as_outras_seguem(
    make_engine, settings, db, monkeypatch
):
    break_pages(monkeypatch, {"e1.htm"})
    stats = make_engine(site(), settings).inventory(50)
    assert stats.processed > 5
    assert stats.extraction_failures == 1
    [row] = db.query("SELECT * FROM falhas_extracao")
    assert row["url"] == BASE + "e1.htm" and row["etapa"] == "textos"
    assert row["recurso_id"] == db.scalar("SELECT id FROM recursos WHERE url=?", (row["url"],))
    assert (row["excecao"], row["mensagem"]) == ("IndexError", BROKEN)
    assert "Traceback" in row["traceback"] and "wrapped" in row["traceback"]
    assert row["ocorrido_em"] and row["situacao"] == "pendente"
    # O restante da ficha, os links e as mídias da mesma página são aproveitados.
    data, error = facts(db, "e1.htm")
    assert data["codigo"] == "SP-0001" and data["companhias"] and BROKEN in error
    assert any("textos" in a for a in data["alertas"])
    page = row["recurso_id"]
    assert db.scalar("SELECT COUNT(*) FROM vinculos WHERE origem_id=?", (page,)) > 5
    assert db.scalar("SELECT COUNT(*) FROM midias_pagina WHERE pagina_id=?", (page,)) > 0
    assert db.scalar("SELECT estado FROM recursos WHERE id=?", (page,)) == State.INVENTORIED
    assert db.scalar("SELECT motivo FROM revisitas") == "falha_extracao"


@pytest.mark.parametrize("target", ["extract_links", "classify_page", "parse_index", "make_soup"])
def test_qualquer_etapa_pode_falhar(make_engine, settings, db, monkeypatch, target):
    def explode(*args):
        raise KeyError(BROKEN)

    monkeypatch.setattr(engine_module, target, explode)
    assert make_engine(FakeSite({"": station_html()}), settings).inventory(1).processed == 1
    assert db.scalar("SELECT excecao FROM falhas_extracao LIMIT 1") == "KeyError"
    if target != "extract_links" and target != "make_soup":
        assert db.scalar("SELECT COUNT(*) FROM vinculos") > 5


def test_sequencia_de_falhas_para_por_precaucao_e_retoma_adiante(
    make_engine, settings, db, monkeypatch
):
    total = MAX_CONSECUTIVE_FAILURES + 3
    break_pages(monkeypatch, {f"e{i}.htm" for i in range(MAX_CONSECUTIVE_FAILURES)})
    fake = site(total)
    with pytest.raises(ExtractionBlocked, match=BROKEN):
        make_engine(fake, settings).inventory(200)
    assert db.scalar("SELECT COUNT(*) FROM fatos_estacao") == MAX_CONSECUTIVE_FAILURES
    assert db.scalar("SELECT situacao FROM execucoes") == "falhou"
    make_engine(fake, settings).inventory(200)
    assert db.scalar("SELECT COUNT(*) FROM fatos_estacao") == total
    assert all(fake.count(f"e{i}.htm") == 1 for i in range(total))


def test_falhas_espalhadas_tambem_param(make_engine, settings, monkeypatch):
    break_pages(monkeypatch, {f"e{i}.htm" for i in range(0, 60, 2)})
    engine = make_engine(site(60), settings)
    with pytest.raises(ExtractionBlocked, match=f"{MAX_RECENT_FAILURES} nas últimas"):
        engine.inventory(200)


@pytest.mark.parametrize(
    "error",
    [
        StorageDisconnected,
        InsufficientSpace,
        WrongVolume,
        StorageWriteError,
        OSError,
        MemoryError,
        sqlite3.DatabaseError,
    ],
)
def test_infraestrutura_continua_interrompendo(make_engine, settings, db, monkeypatch, error):
    break_pages(monkeypatch, {"e1.htm"}, exc=error)
    with pytest.raises(error):
        make_engine(site(), settings).inventory(50)
    assert db.scalar("SELECT COUNT(*) FROM falhas_extracao") == 0


def test_falha_do_banco_ao_gravar_a_ficha_interrompe(make_engine, settings, db, monkeypatch):
    def broken(*args, **kwargs):
        raise StorageWriteError("banco")

    monkeypatch.setattr(ControlDB, "save_facts", broken)
    with pytest.raises(StorageWriteError):
        make_engine(site(), settings).inventory(50)


# ------------------------------------------------------------------- imagens
def test_primeira_leitura_ja_classifica_as_imagens(make_engine, settings, db):
    """A classe era gravada antes de a imagem existir no banco e se perdia."""
    make_engine(FakeSite({"": station_html()}), settings).inventory(1)
    found = classes(db)
    assert found["fotos/patio.jpg"] == "fotografia"
    assert found["fotos/jornal_g.jpg"] == "recorte_jornal"
    assert db.scalar("SELECT classe FROM recursos WHERE url LIKE '%/ramais/mapa.jpg'") == "mapa"
    row = db.query(
        "SELECT m.*, t.url AS miniatura FROM midias_pagina m JOIN recursos r ON r.id=m.recurso_id "
        "LEFT JOIN recursos t ON t.id=m.miniatura_id WHERE r.url=?",
        (BASE + "fotos/g1.jpg",),
    )[0]
    assert row["miniatura"] == BASE + "fotos/peq/g1-peq.jpg"
    assert (row["tem_legenda"], row["creditos"], row["exibida"]) == (1, 1, 1)


def test_imagem_sem_indicio_fica_desconhecida_e_nao_e_descartada(make_engine, settings, db):
    extra = '<tr><td><img src="fotos/solta.jpg"></td></tr>'
    make_engine(FakeSite({"": station_html(extra_row=extra)}), settings).inventory(1)
    assert classes(db)["fotos/solta.jpg"] == "desconhecida"
    assert db.scalar("SELECT estado FROM recursos WHERE url LIKE '%solta.jpg'") == "descoberto"
    c = take_census(db)
    assert c.midias_sem_classe == 1 and "desconhecida" not in c.midias


def test_classe_conhecida_nao_volta_a_desconhecida(make_engine, settings, db):
    other = station_html(extra_row='<tr><td><img src="fotos/patio.jpg"></td></tr>')
    other = other.replace("<b>ACIMA:</b>", "").replace("Foto Prof.", "")
    fake = FakeSite({"": station_html() + '<a href="b.htm">b</a>', "b.htm": other})
    make_engine(fake, settings).inventory(10)
    assert classes(db)["fotos/patio.jpg"] == "fotografia"


def test_legendas_nao_sao_gravadas(make_engine, settings, storage, db):
    make_engine(FakeSite({"": station_html()}), settings).inventory(1)
    raw = storage.path("control/inventory/controle.sqlite3").read_bytes().decode("utf-8", "ignore")
    assert "Pátio em 1966" not in raw and "Beltrana" not in raw


# --------------------------------------------------------- reprocessamento e retomada
def as_old_version(db):
    """Deixa o banco como a versão 0.3.0 o deixava: imagens sem classe e sem associação."""
    with db.tx() as c:
        c.execute("UPDATE recursos SET classe=NULL")
        c.execute("DELETE FROM midias_pagina")
        c.execute("UPDATE fatos_estacao SET versao_parser='3'")


def snapshot(db, *tables):
    return {t: [tuple(r) for r in db.query(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in tables}


def test_reprocessamento_local_e_incremental(make_engine, settings, db):
    fake = site()
    make_engine(fake, settings).inventory(50)
    as_old_version(db)
    kept = snapshot(db, "fatos_estacao", "vinculos", "entradas_indice", "execucoes")
    hits = len(fake.hits)
    first = reclassify(db)
    assert first["mapas_reconhecidos"] == 1 and first["marcadas_desconhecidas"] > 0
    assert first["paginas_a_revisitar"] == 4
    after = snapshot(db, "recursos", "revisitas")
    again = reclassify(db)
    assert again["mapas_reconhecidos"] == again["marcadas_desconhecidas"] == 0
    assert snapshot(db, "recursos", "revisitas") == after  # repetir não muda nem duplica
    assert snapshot(db, *kept) == kept and len(fake.hits) == hits


def test_releitura_resolve_sem_duplicar(make_engine, settings, db, monkeypatch):
    fake = site()
    with monkeypatch.context() as patch:
        break_pages(patch, {"e1.htm"})
        make_engine(fake, settings).inventory(50)
    counts = "SELECT (SELECT COUNT(*) FROM recursos), (SELECT COUNT(*) FROM vinculos), "
    counts += "(SELECT COUNT(*) FROM midias_pagina), (SELECT COUNT(*) FROM fatos_estacao)"
    before = tuple(db.query(counts)[0])
    with db.tx() as c:
        c.execute("UPDATE recursos SET estado='descoberto' WHERE url LIKE '%/e1.htm'")
    make_engine(fake, settings).inventory(50)
    assert tuple(db.query(counts)[0]) == before
    assert facts(db, "e1.htm")[1] is None
    assert db.scalar("SELECT situacao FROM falhas_extracao") == "resolvida"
    assert db.scalar("SELECT situacao FROM revisitas") == "resolvida"


def test_releitura_com_falha_preserva_a_ficha_anterior(make_engine, settings, db, monkeypatch):
    fake = site()
    make_engine(fake, settings).inventory(50)
    before = facts(db, "e1.htm")
    with db.tx() as c:
        c.execute("UPDATE recursos SET estado='descoberto' WHERE url LIKE '%/e1.htm'")
    break_pages(monkeypatch, {"e1.htm"}, target="_parse_facts")
    make_engine(fake, settings).inventory(50)
    assert facts(db, "e1.htm") == before
    assert db.scalar("SELECT COUNT(*) FROM falhas_extracao") == 1


def test_banco_da_versao_3_e_atualizado_sem_perder_registros(make_engine, settings, storage, db):
    make_engine(site(), settings).inventory(50)
    tables = ("recursos", "vinculos", "fatos_estacao", "entradas_indice", "execucoes")
    before = snapshot(db, *tables)
    with db.tx() as c:
        for table in ("midias_pagina", "falhas_extracao", "revisitas"):
            c.execute(f"DROP TABLE {table}")
        c.execute("PRAGMA user_version=3")
    db.close()
    other = ControlDB(storage)
    try:
        assert snapshot(other, *tables) == before
        assert other.scalar("PRAGMA user_version") == SCHEMA_VERSION
        assert other.scalar("SELECT COUNT(*) FROM revisitas") == 0
        assert other.integrity_problems() == []
    finally:
        other.close()


def test_retoma_do_ponto_da_queda(make_engine, settings, db, monkeypatch):
    """Reproduz a queda de 28/12/2026: a página fica na fila e é lida depois da correção."""
    fake = site(8)

    def crash(*args, **kwargs):
        raise RuntimeError("processo encerrado")

    with monkeypatch.context() as patch:
        real = ControlDB.save_facts

        def fail_on_third(self, resource_id, **kwargs):
            if self.scalar("SELECT COUNT(*) FROM fatos_estacao") == 2:
                crash()
            return real(self, resource_id, **kwargs)

        patch.setattr(ControlDB, "save_facts", fail_on_third)
        with pytest.raises(RuntimeError):
            make_engine(fake, settings).inventory(50)
    kept = snapshot(db, "fatos_estacao")["fatos_estacao"]
    assert len(kept) == 2
    assert ContinuousInventory(make_engine(fake, settings), sleep=lambda s: None).run()
    assert snapshot(db, "fatos_estacao")["fatos_estacao"][:2] == kept
    assert db.scalar("SELECT COUNT(*) FROM fatos_estacao") == 8
    assert [fake.count(f"e{i}.htm") for i in range(8)] == [1, 1, 2, 1, 1, 1, 1, 1]


# ------------------------------------------------------------------ relatório
def test_relatorio_de_qualidade(make_engine, settings, storage, db, monkeypatch):
    fake = site(6)
    fake.routes["e1.htm"] = station_html(municipality="Município de , RO")
    fake.routes["e2.htm"] = station_html(opening="<b>Inauguração:</b> x.x.xx")
    fake.routes["e3.htm"] = station_html().replace("Rede Modelo (1946-)", "e também")
    fake.routes["e4.htm"] = station_html(opening="<b>Inauguração:</b> n/d (já demolida)")
    fake.routes["fotos/g1.jpg"] = httpx.Response(200, content=JPG)
    break_pages(monkeypatch, {"e5.htm"})
    make_engine(fake, settings).inventory(50)
    summary, issues = quality(db)
    assert (summary["fichas"], summary["fichas_completas"]) == (6, 2)
    assert summary["fichas_com_falha_de_extracao"] == 1
    assert summary["municipios_ausentes"] == 1 and summary["estados_ausentes"] == 0
    assert summary["inauguracoes_sem_data"] == 2 and summary["datas_invalidas"] == 1
    assert summary["companhias_suspeitas"] == 1
    assert summary["revisitas_por_motivo"] == {"falha_extracao": 1}
    _, as_json, as_csv = write_quality(storage, db)
    assert json.loads(storage.path(as_json).read_text("utf-8"))["fichas"] == 6
    with storage.path(as_csv).open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert len(rows) == len(issues) and {r["problema"] for r in rows} >= {"falha_extracao"}
