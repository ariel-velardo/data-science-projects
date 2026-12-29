"""Releitura das páginas anotadas: retomada, valores preservados e comparação. Dados sintéticos."""

import json

import httpx
import pytest

from helpers import BASE, FakeSite, station_html
from memoria_ferroviaria.crawler import engine as engine_module
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.errors import ConnectionLost
from memoria_ferroviaria.inventory import comparison
from memoria_ferroviaria.inventory.continuous import ContinuousInventory, revisit_phases
from memoria_ferroviaria.inventory.quality import reclassify, refresh_facts
from memoria_ferroviaria.inventory.revision import merge_facts
from memoria_ferroviaria.utils.common import now_iso

TOTAL = 6
LATER = "2999-01-01T00:00:00+00:00"


def page(n: int, **options) -> str:
    return station_html(name=f"ESTACAO {n}", code=f"SP-{n:04d}", **options)


@pytest.fixture
def site(make_engine, settings, db):
    fake = FakeSite(
        {
            "": "".join(f'<a href="e{n}.htm">{n}</a>' for n in range(TOTAL)),
            **{f"e{n}.htm": page(n) for n in range(TOTAL)},
        }
    )
    make_engine(fake, settings).inventory(TOTAL + 1)
    # As datas de acesso ficam no passado, como em uma releitura de verdade.
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2026-01-01T00:00:00+00:00' "
                  "WHERE verificado_em IS NOT NULL")  # fmt: skip
    fake.hits.clear()
    return fake


def ident(db, name):
    return db.scalar("SELECT id FROM recursos WHERE url=?", (BASE + name,))


def mark(db, *numbers):
    db.mark_revisits([(ident(db, f"e{n}.htm"), "ficha_incompleta") for n in numbers])


def pending(db):
    return db.scalar("SELECT COUNT(*) FROM revisitas WHERE situacao='pendente'")


def facts(db, n):
    return json.loads(
        db.scalar("SELECT dados FROM fatos_estacao WHERE recurso_id=?", (ident(db, f"e{n}.htm"),))
    )


def edit(db, n, **fields):
    data = {**facts(db, n), **fields}
    with db.tx() as c:
        c.execute("UPDATE fatos_estacao SET dados=?, versao_parser='4' WHERE recurso_id=?",
                  (json.dumps(data), ident(db, f"e{n}.htm")))  # fmt: skip


def continuous(engine, sleeps=None, **options):
    waits = sleeps if sleeps is not None else []
    return ContinuousInventory(
        engine, sleep=waits.append, phases=lambda: revisit_phases(engine)
    ).run(**options)


# -------------------------------------------------------------------- o que é acessado
def test_acessa_so_as_paginas_anotadas_e_uma_vez(site, make_engine, settings, db):
    edit(db, 1, nome=None)
    mark(db, 1, 3)
    engine = make_engine(site, settings.model_copy(update={"inventory_limit_max": 1}))
    sleeps = []
    assert continuous(engine, sleeps)
    assert sorted(h for h in site.hits if h != "robots.txt") == ["e1.htm", "e3.htm"]
    assert sleeps.count(60) >= 1  # pausa entre blocos
    assert pending(db) == 0 and facts(db, 1)["nome"]["normalizado"] == "ESTACAO 1"
    [change] = db.query("SELECT * FROM divergencias")
    assert (change["campo"], change["tipo"]) == ("nome", "recuperado")
    hits = len(site.hits)
    assert continuous(engine) and len(site.hits) == hits
    assert db.scalar("SELECT COUNT(*) FROM versoes") == 0  # nenhum conteúdo gravado


# ------------------------------------------------------------------- valores anteriores
def test_valor_bom_nao_e_trocado_por_vazio(site, make_engine, settings, db):
    site.routes["e2.htm"] = page(
        2, altitude="", opening="<b>Inaugura&ccedil;&atilde;o:</b> 17.03.1868"
    )
    mark(db, 2)
    make_engine(site, settings).revisit(5, now_iso())
    data = facts(db, 2)
    assert data["altitude_m"]["normalizado"] == 771
    assert data["inauguracao"][0]["normalizado"] == "1868-03-17"
    assert any("altitude_m" in a for a in data["alertas"])
    kinds = {r["campo"]: (r["tipo"], r["situacao"]) for r in db.query("SELECT * FROM divergencias")}
    assert kinds == {
        "altitude_m": ("mantido", "revisar"),
        "inauguracao": ("alterado", "revisar"),
    }


def test_linha_tomada_por_companhia_e_corrigida():
    base = {"alertas": [], "companhias": [{"original": "L - km 1", "nome": "L - km 1"}]}
    merged, [change] = merge_facts(base, {"alertas": [], "companhias": []})
    assert merged["companhias"] == [] and change["tipo"] == "corrigido"


def test_vizinhas_sao_trocadas_juntas():
    a, b = {"nome": "A", "url": None}, {"nome": "B", "url": None}
    old = {"alertas": [], "estacoes_anteriores": [a], "proximas_estacoes": [b]}
    blank = {"alertas": ["vizinhas não separadas: x"], "estacoes_anteriores": [],
             "proximas_estacoes": []}  # fmt: skip
    merged, changes = merge_facts(old, blank)
    assert merged["estacoes_anteriores"] == [a] and merged["proximas_estacoes"] == [b]
    assert {c["tipo"] for c in changes} == {"mantido"}
    assert not any("não separadas" in text for text in merged["alertas"])
    other = {"alertas": [], "estacoes_anteriores": [], "proximas_estacoes": [a, b]}
    merged, changes = merge_facts(old, other)
    assert merged["estacoes_anteriores"] == [] and {c["tipo"] for c in changes} == {"alterado"}


def test_pagina_de_aviso_nao_apaga_a_ficha(site, make_engine, settings, db):
    before = facts(db, 4)
    media = db.scalar("SELECT COUNT(*) FROM midias_pagina")
    site.routes["e4.htm"] = "<html><body>Site em manuten&ccedil;&atilde;o</body></html>"
    mark(db, 4)
    assert make_engine(site, settings).revisit(5, now_iso()).extraction_failures == 1
    assert facts(db, 4) == before and pending(db) >= 1
    assert db.scalar("SELECT COUNT(*) FROM midias_pagina") == media
    assert db.scalar("SELECT categoria FROM recursos WHERE id=?", (ident(db, "e4.htm"),)) == (
        "estacao"
    )


def test_classe_conhecida_so_muda_com_revisao(site, make_engine, settings, db):
    image = ident(db, "fotos/patio.jpg")
    db.update_resource(image, classe="recorte_jornal")
    mark(db, 0)
    make_engine(site, settings).revisit(5, now_iso())
    assert db.scalar("SELECT classe FROM recursos WHERE id=?", (image,)) == "recorte_jornal"
    [row] = db.query("SELECT * FROM divergencias WHERE campo='classe_imagem'")
    assert (json.loads(row["anterior"]), json.loads(row["novo"])) == (
        "recorte_jornal",
        "fotografia",
    )


# ------------------------------------------------------------------ interrupção e retomada
def test_interromper_e_retomar_sem_repetir(site, make_engine, settings, db, storage, monkeypatch):
    mark(db, *range(TOTAL))
    engine = make_engine(site, settings)
    original, calls = engine_module.Engine._read_page, []

    def stop(self, row, stats):
        calls.append(row["url"])
        if len(calls) == 4:
            raise KeyboardInterrupt
        original(self, row, stats)

    monkeypatch.setattr(engine_module.Engine, "_read_page", stop)
    assert not continuous(engine)
    assert pending(db) == 3
    assert db.scalar("SELECT COUNT(*) FROM recursos WHERE estado=?", (State.IN_PROGRESS,)) == 0
    assert list(storage.path("control/checkpoints").glob("*.sqlite3"))
    monkeypatch.setattr(engine_module.Engine, "_read_page", original)
    assert continuous(make_engine(site, settings))
    assert pending(db) == 0
    assert all(site.count(f"e{n}.htm") == 1 for n in range(TOTAL))


def test_tempo_maximo_pausa_e_depois_continua(site, make_engine, settings, db):
    mark(db, *range(TOTAL))
    chosen = settings.model_copy(update={"inventory_limit_max": 2})
    engine = make_engine(site, chosen)
    ticks = iter([0, 0, 7200])
    limited = ContinuousInventory(
        engine,
        sleep=lambda s: None,
        clock=lambda: next(ticks),
        phases=lambda: revisit_phases(engine),
    )
    assert not limited.run(max_seconds=3600)
    assert pending(db) == TOTAL - 2
    assert continuous(engine) and pending(db) == 0
    assert all(site.count(f"e{n}.htm") == 1 for n in range(TOTAL))


def test_queda_da_internet_nao_gasta_tentativas(site, make_engine, settings, db, monkeypatch):
    mark(db, 1)
    engine = make_engine(site, settings)
    original, calls = engine.fetcher.fetch, []

    def fetch(*args, **kwargs):
        calls.append(1)
        if len(calls) <= 4:
            raise ConnectionLost("sem internet")
        return original(*args, **kwargs)

    monkeypatch.setattr(engine.fetcher, "fetch", fetch)
    assert continuous(engine) and pending(db) == 0


def test_erro_passageiro_mantem_a_leitura_anterior(site, make_engine, settings, db):
    good = site.routes["e1.htm"]
    site.routes["e1.htm"] = httpx.Response(404)
    site.routes["e2.htm"] = httpx.Response(500)
    before = facts(db, 1), facts(db, 2)
    mark(db, 1, 2)
    continuous(make_engine(site, settings))
    states = {
        n: db.scalar("SELECT estado FROM recursos WHERE id=?", (ident(db, f"e{n}.htm"),))
        for n in (1, 2)
    }
    assert states == {1: State.MISSING, 2: State.INVENTORIED}
    assert (facts(db, 1), facts(db, 2)) == before and pending(db) == 2
    site.routes["e2.htm"] = good


# --------------------------------------------------------------- reprocessamento e comparação
def test_reinterpreta_fichas_ja_lidas_sem_acessar_o_site(site, db):
    edit(db, 5, altitude_m={"original": "1.043 m", "normalizado": None, "ano_referencia": None,
                            "observacao": None})  # fmt: skip
    assert refresh_facts(db) == 1 and refresh_facts(db) == 0
    assert facts(db, 5)["altitude_m"]["normalizado"] == 1043
    assert db.scalar("SELECT origem FROM divergencias") == "textos guardados"
    assert not site.hits


def test_corrige_municipio_sem_nome_e_municipio_como_companhia(site, db):
    def value(text, name):
        return {"original": text, "normalizado": name, "ano_referencia": None, "observacao": None}

    def company(text):
        return {"original": text, "nome": text, "ano_inicio": None, "ano_fim": None,
                "em_aberto": False}  # fmt: skip

    edit(db, 1, municipio=value("Município de ?, SP", "?"),
         alertas=["valor da leitura anterior mantido: municipio"])  # fmt: skip
    lines = ["ALFA", "Município de Beta (1884-1960)", "Município de Alfa (1960-)"]
    edit(db, 2, nome=None, municipio=None, companhias=[company(t) for t in lines],
         alertas=["município ausente na página"])  # fmt: skip
    assert refresh_facts(db) == 2 and refresh_facts(db) == 0
    assert facts(db, 1)["municipio"] is None
    assert facts(db, 1)["alertas"] == ["município sem nome na página: 'Município de ?, SP'"]
    data = facts(db, 2)
    assert (data["nome"]["normalizado"], data["municipio"]["normalizado"]) == ("ALFA", "Alfa")
    assert [p["nome"] for p in data["municipios_anteriores"]] == ["Beta"]
    assert data["companhias"] == [] and data["alertas"] == []


def test_pagina_ja_relida_nao_e_anotada_de_novo(site, db):
    edit(db, 1, nome=None)
    edit(db, 2, nome=None)
    with db.tx() as c:
        c.execute("UPDATE fatos_estacao SET versao_parser='6' WHERE recurso_id=?",
                  (ident(db, "e2.htm"),))  # fmt: skip
    reclassify(db)
    assert [r[0] for r in db.query("SELECT recurso_id FROM revisitas")] == [ident(db, "e1.htm")]


def test_compara_com_o_backup(site, make_engine, settings, db, storage):
    edit(db, 1, nome=None, inauguracao=[])
    mark(db, 1)
    copy = storage.path("control/backups/antes.sqlite3")
    copy.parent.mkdir(parents=True, exist_ok=True)
    storage.path(db.checkpoint()).replace(copy)
    content = copy.read_bytes()
    make_engine(site, settings).revisit(5, now_iso())
    baseline = ControlDB.snapshot(storage, "control/backups/antes.sqlite3")
    rows = {r["indicador"]: r for r in comparison.compare(baseline, db)}
    assert rows["Páginas processadas na releitura"]["diferenca"] == 1
    assert rows["Fichas completas"]["melhoria_absoluta"] == 1
    assert rows["Fichas incompletas"]["melhoria_percentual"] == 100
    assert rows["Inaugurações interpretadas"]["diferenca"] == 1
    assert comparison.new_resources(baseline, db) == []
    assert {r["campo"] for r in comparison.divergence_rows(db)} >= {"nome", "inauguracao"}
    assert copy.read_bytes() == content
