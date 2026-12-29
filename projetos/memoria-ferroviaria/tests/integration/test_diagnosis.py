"""Auditorias do inventário, relatórios e planilha. Tudo com dados sintéticos."""

import json
import re
import zipfile
from io import BytesIO

import pytest
from typer.testing import CliRunner

from helpers import BASE, station_html
from memoria_ferroviaria.cli import app
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.inventory import audit, companies, images, sizing
from memoria_ferroviaria.inventory.dashboard import write_dashboard
from memoria_ferroviaria.inventory.diagnosis import (
    WORKBOOK,
    checks,
    diagnose,
    image_classes,
    sheets,
    to_csv,
)
from memoria_ferroviaria.inventory.diagnosis_text import write_diagnosis
from memoria_ferroviaria.parsers.station import parse_station
from memoria_ferroviaria.utils.common import now_iso


def facts(url="f/vila.htm", **kwargs) -> dict:
    data = parse_station(station_html(**kwargs).encode("cp1252"), BASE + url).factual()
    data = json.loads(json.dumps(data, default=str))
    return {**data, "recurso_id": 1, "url": BASE + url}


# --------------------------------------------------------------------- completude
def test_field_status_separates_every_case():
    full = audit.field_status(facts(), set())
    assert {full[k] for k in ("nome", "codigo", "uf", "municipio", "companhia", "linha")} == {
        audit.READ
    }
    assert full["ramal"] == audit.NA and full["quilometragem"] == audit.READ
    blank = audit.field_status(
        facts(altitude="<b>Altitude:</b> -", opening="<b>Inaugura&ccedil;&atilde;o:</b> n/d",
              building="n/d"), set()
    )  # fmt: skip
    assert blank["altitude"] == blank["inauguracao"] == blank["construcao"] == audit.ABSENT
    odd = facts(opening="<b>Inaugura&ccedil;&atilde;o:</b> 31.06.1896")
    assert audit.field_status(odd, set())["inauguracao"] == audit.INVALID
    vague = facts(opening="<b>Inaugura&ccedil;&atilde;o:</b> depois de 1896 ou antes")
    assert audit.field_status(vague, set())["inauguracao"] == audit.UNREAD
    assert audit.field_status(facts(), {"SP-9001"})["codigo"] == audit.REVIEW
    assert audit.field_status(facts(municipality=""), set())["municipio"] == audit.ABSENT


def test_kilometre_zero_is_a_value():
    data = facts(line="<b>Linha-tronco -</b> km 0,000 (1935)")
    assert audit.field_status(data, set())["quilometragem"] == audit.READ


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("1895**", "data ou período"),
        ("(até 1982)", "data ou período"),
        (">> Ramal de Exemplo (1910-1956)", "linha, ramal ou entroncamento"),
        ("<<", "sinal gráfico"),
        ("Minas Gerais", "título ou nota"),
        ("E. F. Exemplo (1889-1939)", "ferrovia"),
        ("Vila Inventada", "possível estação"),
    ],
)
def test_entries_without_page_are_not_all_stations(text, kind):
    assert audit.entry_kind(text) == kind


# --------------------------------------------------------------------- companhias
@pytest.mark.parametrize(
    ("name", "kind", "proposed"),
    [
        ("E. F. Exemplo", companies.COMPANY, "Estrada de Ferro Exemplo"),
        ("Cia. Exemplo (anos 1960-1975)", companies.COMPANY, "Companhia Exemplo"),
        ("RFFSA", companies.COMPANY, "Rede Ferroviária Federal S.A."),
        ("Linha Sul - km 64", companies.LINE, ""),
        ("e também", companies.LOOSE, ""),
        ("CPTM (1994-2010) e", companies.COMPANY, "Companhia Paulista de Trens Metropolitanos"),
        ("Ramal Férreo Campineiro", companies.COMPANY, "Ramal Férreo Campineiro"),
        ("RFFSA/CBTU", companies.SEVERAL,
         "Rede Ferroviária Federal S.A. | Companhia Brasileira de Trens Urbanos"),
    ],
)  # fmt: skip
def test_company_types(name, kind, proposed):
    result = companies.describe(name)
    assert (result["tipo"], result["proposto"]) == (kind, proposed)


# ------------------------------------------------------------ inventário completo
def _page(db, path, category="estacao", **kwargs):
    item = db.add_resource(BASE + path, urls.PAGE)
    db.update_resource(
        item, estado=State.INVENTORIED, categoria=category, tamanho_informado=9000,
        tamanho_gzip=3000, verificado_em=now_iso(),
    )  # fmt: skip
    if category == "estacao":
        data = parse_station(station_html(**kwargs).encode("cp1252"), BASE + path).factual()
        with db.tx() as c:
            c.execute(
                "INSERT INTO fatos_estacao (recurso_id, versao_parser, dados, registrado_em) "
                "VALUES (?,?,?,?)",
                (item, "1", json.dumps(data, default=str), now_iso()),
            )
    return item


@pytest.fixture
def inventory(db):
    index = _page(db, "v/est-v.htm", "indice")
    vila, solta = _page(db, "v/vila.htm"), _page(db, "x/solta.htm", code="SP-9002")
    entries = [
        ("Vila", BASE + "v/vila.htm"),
        ("Vila Velha", BASE + "v/vila.htm"),
        ("Vila Fictícia", ""),
        ("1895**", ""),
        ("Outra", BASE + "v/some.htm"),
    ]
    missing = db.add_resource(BASE + "v/some.htm", urls.PAGE)
    db.update_resource(missing, estado=State.MISSING, status_http=404)
    wrong = db.add_resource(BASE + "v/x/solta.htm", urls.PAGE)
    db.update_resource(wrong, estado=State.MISSING, status_http=404)
    folder = db.add_resource(BASE + "v/fotos", urls.PAGE)
    db.update_resource(folder, estado=State.ERROR, status_http=403, ultimo_erro="HTTP 403")
    noext = db.add_resource(BASE + "v/fotos/vila9001", urls.PAGE)
    db.update_resource(noext, estado=State.MISSING, status_http=404)
    photo = db.add_resource(BASE + "v/fotos/vila9001.jpg", urls.IMAGE)
    db.update_resource(photo, classe="fotografia", papel="conteudo")
    other = db.add_resource(BASE + "v/fotos/vila9002.jpg", urls.IMAGE)
    db.update_resource(other, classe="desconhecida", papel="conteudo")
    with db.tx() as c:
        for i, (name, url) in enumerate(entries):
            c.execute(
                "INSERT INTO entradas_indice (origem_id, nome, companhia, linha, url) "
                "VALUES (?,?,?,?,?)",
                (index, name, "", str(i), url),
            )
        c.executemany(
            "INSERT INTO vinculos (origem_id, destino_id, relacao) VALUES (?,?,?)",
            [
                (index, vila, "link"),
                (vila, missing, "link"),
                (vila, wrong, "link"),
                (vila, photo, "imagem_incorporada"),
                (solta, other, "imagem_incorporada"),
            ],
        )
    images.classify_images(db)
    return db


def test_counts_of_indexes_and_records_close(inventory):
    data = audit.load(inventory)
    result = audit.reconciliation(data)
    assert (result["citacoes"], result["sem_pagina"], result["fichas"]) == (4, 2, 2)
    assert (result["fichas_citadas"], result["fichas_fora_da_tabela"]) == (1, 1)
    assert result["detalhe_nao_ficha"] == {"página inexistente (404)": 1}
    rows = {r["url"]: r for r in audit.station_rows(data)}
    assert rows[BASE + "v/vila.htm"]["nomes_no_indice"] == "Vila | Vila Velha"
    assert rows[BASE + "x/solta.htm"]["situacao_no_indice"] == "sem vínculo com índices"
    assert rows[BASE + "x/solta.htm"]["homonimas"] == 1
    missing = {r["texto_no_indice"]: r for r in audit.missing_page_rows(data)}
    assert missing["Vila Fictícia"]["fichas_com_o_mesmo_nome"] == 2
    assert missing["1895**"]["interpretacao"] == "data ou período"


def test_broken_links_get_cause_and_known_alternative(inventory):
    rows = {r["url"].removeprefix(BASE): r for r in audit.link_rows(audit.load(inventory))}
    assert rows["v/x/solta.htm"]["alternativa"] == BASE + "x/solta.htm"
    assert rows["v/x/solta.htm"]["confianca_da_alternativa"] == "alta"
    assert rows["v/fotos/vila9001"]["alternativa"] == BASE + "v/fotos/vila9001.jpg"
    assert rows["v/some.htm"]["recuperavel"] == "não"
    assert rows["v/fotos"]["problema"] == "HTTP 403"
    assert "pasta" in rows["v/fotos"]["causa_provavel"]


def test_reports_are_written_and_consistent(inventory, storage, settings):
    db = inventory
    sizing.draw(db)
    with db.tx() as c:
        c.execute("UPDATE recursos SET tamanho_informado=50000 WHERE tipo='imagem'")
    tables = ("recursos", "fatos_estacao", "entradas_indice", "vinculos")
    before = {t: [tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in tables}
    storage.path(db.checkpoint()).replace(storage.path("control/antes.sqlite3"))
    result = diagnose(storage, db, settings, ControlDB.snapshot(storage, "control/antes.sqlite3"))
    assert result.comparacao and all(not r["diferenca"] for r in result.comparacao)
    assert all(r["resultado"] == "ok" for r in checks(result))
    paths = write_diagnosis(storage, result)
    names = {p.replace("\\", "/").rsplit("/", 1)[-1] for p in paths}
    assert len(names) == 17 and WORKBOOK in names
    folder = storage.path("control/reports")
    with zipfile.ZipFile(BytesIO((folder / WORKBOOK).read_bytes())) as book:
        titles = re.findall(r'<sheet name="([^"]+)"', book.read("xl/workbook.xml").decode())
        assert titles == ["Leia-me", *sheets(result)]
        assert b"<autoFilter" in book.read("xl/worksheets/sheet6.xml")
        text = "".join(book.read(n).decode("utf-8") for n in book.namelist() if ".xml" in n)
    text += "".join(p.read_text("utf-8") for p in folder.glob("*.[cm]*"))
    assert "Linha inventada" not in text and "Bar do Fim" not in text
    assert (folder / "qualidade_estacoes.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    html = storage.path(write_dashboard(storage, db, settings, result)).read_text("utf-8")
    assert "Completude das fichas" in html and "Duração" not in html  # sem ritmo medido
    assert not re.search(r'<(?:script|link|img)[^>]+(?:src|href)="http', html)
    assert before == {t: [tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in tables}


def test_without_sample_nothing_is_estimated(inventory, storage, settings):
    result = diagnose(storage, inventory, settings)
    assert result.dimensionamento is None and result.cenarios == []
    write_diagnosis(storage, result)
    text = storage.path("control/reports/dimensionamento_estatistico.md").read_text("utf-8")
    assert "ainda não foi medida" in text


def test_csv_follows_excel_in_portuguese():
    text = to_csv([{"a": 1.5, "b": True, "c": None, "d": "x;y"}])
    assert text == '\ufeffa;b;c;d\r\n1,5;sim;;"x;y"\r\n'


def test_classes_come_from_the_backup_without_changing_it(inventory, storage):
    target = storage.path("control/backups/antes.sqlite3")
    target.parent.mkdir(parents=True, exist_ok=True)
    inventory.conn.execute("VACUUM INTO ?", (str(target),))
    content = target.read_bytes()
    found = image_classes(ControlDB.snapshot(storage, "control/backups/antes.sqlite3"))
    assert found[BASE + "v/fotos/vila9002.jpg"] == "desconhecida"
    assert target.read_bytes() == content and len(list(target.parent.iterdir())) == 1


def test_diagnostico_is_a_command():
    result = CliRunner().invoke(app, ["diagnostico", "--help"])
    assert result.exit_code == 0 and "--comparar" in result.output


def test_painel_informa_inventario_concluido_e_ano_impossivel(inventory, storage, settings):
    db = inventory
    row = db.query("SELECT recurso_id, dados FROM fatos_estacao LIMIT 1")[0]
    data = json.loads(row["dados"])
    data["inauguracao"][0] |= {"normalizado": "8983", "inicio": "8983-01-01"}
    with db.tx() as c:
        c.execute("UPDATE fatos_estacao SET dados=? WHERE recurso_id=?", (json.dumps(data), row[0]))
    html = storage.path(write_dashboard(storage, db, settings)).read_text("utf-8")
    assert "Inventário em andamento" in html  # ainda restam tentativas
    assert '"Data inválida"' in html and '"8980"' not in html
    with db.tx() as c:
        c.execute("UPDATE recursos SET tentativas=? WHERE estado='erro'", (settings.retry_times,))
    html = storage.path(write_dashboard(storage, db, settings)).read_text("utf-8")
    assert "Inventário concluído. 1 endereços recusaram o acesso" in html
