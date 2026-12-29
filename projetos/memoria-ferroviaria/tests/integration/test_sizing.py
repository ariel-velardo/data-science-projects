"""Amostragem estratificada, estatísticas e classe provável das imagens."""

import random

import httpx
import pytest

from helpers import BASE, FakeSite
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import State
from memoria_ferroviaria.inventory import images, sizing
from memoria_ferroviaria.inventory.estimate import MEASURED, estimate


def _add(db, name, kind=urls.IMAGE, **fields):
    item = db.add_resource(BASE + name, kind)
    if fields:
        db.update_resource(item, **fields)
    return item


@pytest.fixture
def population(db):
    for i in range(60):
        _add(db, f"a/fotos/foto{i}.jpg", classe="fotografia")
        _add(db, f"a/fotos/x{i}.jpg", classe="desconhecida")
        _add(db, f"a/fotos/fotospeq/m{i}-peq.jpg")
    _add(db, "doc.pdf", urls.DOCUMENT)
    return db


def test_draw_is_reproducible_stratified_and_nested(population):
    db = population
    plan = {"fotografia": 10, "desconhecida": 20, "miniatura": 5}
    assert sizing.draw(db, 7, plan) == {**plan, "documento": 1}
    query = (
        "SELECT recurso_id FROM amostras WHERE semente=7 AND estrato='fotografia' ORDER BY ordem"
    )
    first = [r[0] for r in db.query(query)]
    sizing.draw(db, 7, plan)
    assert [r[0] for r in db.query(query)] == first
    with db.tx() as c:
        c.execute("DELETE FROM amostras")
        c.execute("DELETE FROM amostra_estratos")
    sizing.draw(db, 7, {**plan, "fotografia": 15})
    assert [r[0] for r in db.query(query)][:10] == first
    sizing.draw(db, 8, plan)
    other = [r[0] for r in db.query(query.replace("=7", "=8"))]
    assert other != first
    assert db.scalar("SELECT populacao FROM amostra_estratos WHERE estrato='fotografia'") == 60


def test_measures_only_the_sample_with_head(population, make_engine):
    db = population

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "HEAD"
        return httpx.Response(200, headers={"content-type": "image/jpeg", "content-length": "5000"})

    site = FakeSite({f"a/fotos/foto{i}.jpg": answer for i in range(60)})
    sizing.draw(db, 7, {"fotografia": 10, "desconhecida": 4, "miniatura": 2})
    engine = make_engine(site)
    assert engine.measure_sample(7, 200).processed == 17
    assert engine.measure_sample(7, 200).processed == 0
    result = sizing.measure(db, 7, 200)
    photos, unknown = result.get("fotografia"), result.get("desconhecida")
    assert photos.valores == [5000] * 10 and photos.total == 60 * 5000
    assert unknown.inexistentes == 4 and unknown.total == 0
    assert db.scalar("SELECT COUNT(*) FROM recursos WHERE sorteado=1") == 0


def test_new_classes_split_the_same_total(population):
    """Reclassificar reparte o total entre as categorias, mas não muda a estimativa."""
    db = population
    sizing.draw(db, 7, {"fotografia": 10, "desconhecida": 20, "miniatura": 5})
    for n, item in enumerate(
        db.query("SELECT recurso_id FROM amostras WHERE estrato<>'miniatura'")
    ):
        db.update_resource(item[0], tamanho_informado=1000 + n, estado=State.INVENTORIED)
    before = sizing.measure(db, 7, 50)
    with db.tx() as c:
        c.execute("UPDATE recursos SET classe='recorte_jornal' WHERE classe='desconhecida' "
                  "AND id % 2=0")  # fmt: skip
    after = sizing.measure(db, 7, 50)
    assert after.total == before.total
    rows = {r["categoria"]: r for r in sizing.by_current_class(db, after)}
    clips = rows["Recortes de jornal"]
    assert clips["itens_no_sorteio"] == 0 and clips["itens_hoje"] > 0 and clips["originais"] > 0
    assert rows["Total sem HTML"]["originais"] == pytest.approx(after.total)


def test_missing_items_count_as_zero_and_unknown_sizes_stay_visible():
    stratum = sizing.Stratum("fotografia", 100, 5, False, [1000, 3000], 2, 1)
    assert stratum.total == 100 * 1000  # (1000 + 3000 + 0 + 0) / 4
    assert stratum.expected_items == 50
    info = stratum.describe()
    assert (info["validas"], info["indisponiveis"], info["sem_tamanho"]) == (2, 3, 1)
    assert info["media"] == 2000 and info["ic95_inferior"] is None


def test_bootstrap_interval_covers_the_true_total_of_a_skewed_population(db):
    rng = random.Random(3)
    sizes = {}
    for i in range(1500):
        size = int(rng.lognormvariate(10.5, 0.8))
        sizes[_add(db, f"a/fotos/f{i}.jpg", classe="fotografia")] = size
    truth, covered = sum(sizes.values()), 0
    with db.tx() as c:
        c.executemany(
            "UPDATE recursos SET tamanho_informado=?, status_http=200, estado=? WHERE id=?",
            [(size, State.INVENTORIED, item) for item, size in sizes.items()],
        )
    for seed in range(20):
        sizing.draw(db, seed, {"fotografia": 150})
        result = sizing.measure(db, seed, 400)
        assert result.inferior < result.total < result.superior
        covered += result.inferior <= truth <= result.superior
    assert covered >= 16


def test_scenarios_are_ordered_and_add_up(population, storage, settings):
    db = population
    sizing.draw(db, 7, {})
    with db.tx() as c:
        c.execute(
            "UPDATE recursos SET estado=?, status_http=200, tamanho_informado=1000+id*10",
            (State.INVENTORIED,),
        )
    rows = {
        r["componente"]: r
        for r in sizing.scenarios(db, storage, settings, sizing.measure(db, 7, 200))
    }
    for row in rows.values():
        assert row["otimista"] <= row["central"] <= row["conservador"]
    parts = [
        r["central"] for k, r in rows.items() if k not in {"Total", "Percentual do espaço livre"}
    ]
    assert rows["Total"]["central"] == pytest.approx(sum(parts))
    assert len(parts) == 7


@pytest.mark.parametrize(
    ("name", "group"),
    [
        ("sabara8992.jpg", "código 89xx"),
        ("amparo9601b.jpg", "código 96xx"),
        ("bariri3.jpg", "código de 1 dígito"),
        ("sabara_ponte051.jpg", "código de 3 dígitos"),
        ("vila1935.jpg", "ano por extenso"),
        ("cedofeita.jpg", "sem código final"),
        ("santos_oesp8911.jpg", "sigla OESP"),
    ],
)
def test_name_groups(name, group):
    assert images.name_group(BASE + "a/fotos/" + name) == group


def test_likely_class_needs_measured_evidence_and_never_changes_the_official_one(db):
    for i in range(200):
        _add(db, f"a/fotos/k{i}x011.jpg", classe="fotografia")
        _add(db, f"a/fotos/k{i}x9201.jpg", classe="fotografia" if i % 2 else "recorte_jornal")
    clear = _add(db, "b/fotos/nova021.jpg", classe="desconhecida")
    mixed = _add(db, "b/fotos/nova9211.jpg", classe="desconhecida")
    rare = _add(db, "b/fotos/nova12345.jpg", classe="desconhecida")
    result = images.classify_images(db)
    rows = {r["recurso_id"]: r for r in db.query("SELECT * FROM classificacao_imagens")}
    assert (rows[clear]["classe"], rows[clear]["situacao"]) == ("fotografia", "provavel")
    assert rows[clear]["confianca"] == "alta" and rows[clear]["referencia"] == 200
    assert rows[mixed]["situacao"] == rows[rare]["situacao"] == "desconhecida"
    assert result["total"] == 403 and result["confirmada"] == 400
    assert db.scalar("SELECT classe FROM recursos WHERE id=?", (clear,)) == "desconhecida"


def test_smaller_version_of_another_image_is_not_counted_as_a_photo(db):
    page = db.add_resource(BASE + "a/x.htm", urls.PAGE)
    small = _add(db, "a/fotos/x9601.jpg", classe="desconhecida")
    large = _add(db, "a/fotos/x9601b.jpg", classe="recorte_jornal")
    with db.tx() as c:
        c.execute("INSERT INTO vinculos VALUES (?,?,'imagem_incorporada')", (page, small))
        c.execute("INSERT INTO vinculos VALUES (?,?,'imagem_ampliada')", (page, large))
    images.classify_images(db)
    row = db.query("SELECT * FROM classificacao_imagens WHERE recurso_id=?", (small,))[0]
    assert (row["situacao"], row["classe"]) == ("versao_reduzida", "recorte_jornal")


def test_refused_folder_does_not_keep_the_inventory_incomplete(db, settings, storage):
    """Regressão: 13 endereços recusados deixavam documentos já medidos como 'desconhecido'."""
    page = db.add_resource(BASE + "a/x.htm", urls.PAGE)
    db.update_resource(page, estado=State.INVENTORIED, categoria="outra", tamanho_informado=10)
    folder = db.add_resource(BASE + "b/fotos", urls.PAGE)
    db.update_resource(folder, estado=State.ERROR, tentativas=settings.retry_times)
    _add(db, "doc.pdf", urls.DOCUMENT, estado=State.INVENTORIED, tamanho_informado=700)
    items = {q.nome: q for q in estimate(db, settings, storage)}
    assert (items["Documentos"].situacao, items["Documentos"].valor) == (MEASURED, 700)
