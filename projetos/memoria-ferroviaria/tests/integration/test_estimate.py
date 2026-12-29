import random

import httpx
import pytest

from helpers import JPG, FakeSite, station_html
from memoria_ferroviaria.inventory.estimate import ESTIMATED, MEASURED, UNKNOWN, estimate

STATIONS, INDEXES, PHOTOS = 600, 12, 3


@pytest.fixture
def big_site():
    """Site com respostas conhecidas: 600 estações, 12 índices, 3 fotos por estação."""
    rng = random.Random(7)
    routes: dict = {"": "".join(f'<a href="i{n}.htm">{n}</a>' for n in range(INDEXES))}
    for n in range(INDEXES):
        routes[f"i{n}.htm"] = "".join(
            f'<table><tr><td class="listaestacoes"><a href="e{s}.htm">E{s}</a></td></tr></table>'
            for s in range(n, STATIONS, INDEXES)
        )
    page = station_html().split("<table>")[0]
    for s in range(STATIONS):
        images = "".join(f'<img src="foto{s}-{p}.jpg">' for p in range(PHOTOS))
        routes[f"e{s}.htm"] = f"{page}<table><tr><td>SP-{s:04d}</td></tr></table>{images}"
        for p in range(PHOTOS):
            routes[f"foto{s}-{p}.jpg"] = JPG + b"x" * rng.randint(20_000, 60_000)
    return FakeSite(routes)


def named(items, name):
    return next(i for i in items if i.nome.startswith(name))


def test_estimativa_progressiva(big_site, make_engine, db, settings):
    chosen = settings.model_copy(update={"inventory_limit_max": 1000})
    engine = make_engine(big_site, chosen)

    engine.inventory(1 + INDEXES)
    early = estimate(db, chosen)
    assert named(early, "Páginas descobertas").valor == 1 + INDEXES + STATIONS
    assert named(early, "Estações citadas").valor == STATIONS
    for name in ("Páginas no site", "Estações com página", "Arquivos originais", "WARC adicional"):
        quantity = named([q for q in early if "já lida" not in q.nome], name)
        assert quantity.situacao == UNKNOWN and quantity.valor is None

    engine.inventory(60, sample=True)
    engine.inventory(60, measure_media=True, sample=True)
    items = estimate(db, chosen)
    real_bytes = sum(
        len(v.encode("cp1252") if isinstance(v, str) else v)
        for v in big_site.routes.values()
        if not isinstance(v, httpx.Response)
    )
    expected = {
        "Páginas no site": 1 + INDEXES + STATIONS,
        "Estações com página": STATIONS,
        "Fotografias, mapas e recortes: no site": STATIONS * PHOTOS,
        "Arquivos originais": real_bytes,
    }
    items = [q for q in items if "já lida" not in q.nome]
    for name, truth in expected.items():
        quantity = named(items, name)
        assert quantity.situacao == ESTIMATED
        assert quantity.minimo * 0.99 <= truth <= quantity.maximo * 1.01, name
    warc = named(items, "WARC adicional")
    assert warc.situacao == ESTIMATED and warc.valor > 0 and "hipóteses" in warc.base
    assert named(items, "Tempo de coleta").situacao == ESTIMATED
    assert not list(engine.storage.path("bronze").rglob("*.jpg"))


def test_inventario_completo_vira_medida(make_engine, settings, db):
    fake = FakeSite({"": '<a href="a.htm">A</a>', "a.htm": station_html()})
    make_engine(fake, settings).inventory(50)
    items = estimate(db, settings)
    pending = [r["url"] for r in db.query("SELECT url FROM recursos WHERE estado='descoberto'")]
    assert all(not url.endswith(".htm") for url in pending)
    total = named(items, "Páginas no site")
    assert (total.situacao, total.valor) == (MEASURED, 2)


def test_banco_vazio(db, settings):
    items = estimate(db, settings)
    assert named(items, "Páginas no site").situacao == UNKNOWN
