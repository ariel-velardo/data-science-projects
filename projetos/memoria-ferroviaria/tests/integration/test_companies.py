"""Normalização das companhias por contexto e decisões históricas. Estações sintéticas."""

import pytest

from helpers import BASE
from memoria_ferroviaria.inventory import companies
from memoria_ferroviaria.inventory.company_decisions import DECISIONS, decision_rows


def station(page, names, *, line="", km=None, uf="", near=()):
    """`names`: textos como 'E. F. Exemplo (1886-1888)'."""
    items = []
    for text in names:
        name, _, period = text.partition(" (")
        years = [int(y) if y.isdigit() else None for y in period.strip(")").split("-")]
        items.append({"nome": name, "original": text, "ano_inicio": years[0], "ano_fim": years[-1]})
    return {
        "companhias": items,
        "url_original": BASE + page,
        "uf": uf,
        "linha": {"normalizado": line} if line else None,
        "quilometragem": {"normalizado": km},
        "proximas_estacoes": [{"nome": "", "url": BASE + n} for n in near],
    }


def by_name(*stations):
    return {o["nome_extraido"]: o for o in companies.audit_companies(list(stations)).ocorrencias}


SAO_PAULO = station(
    "s/a.htm", ["E. F. do Norte (1877-1890)", "E. F. Central do Brasil (1890-1975)"],
    line="Ramal de São Paulo", km=300.0, uf="SP",
)  # fmt: skip
RIO = station(
    "rj/b.htm", ["E. F. Norte (1886-1888)", "R. J. Northern Railway (1888-1890)"],
    line="Linha do Norte", km=19.0, uf="RJ",
)  # fmt: skip
MINAS = station(
    "mg/c.htm", ["E. F. Minas e Rio (1884-1910)", "Rede Sul-Mineira (1910-1931)"],
    line="Linha Cruzeiro-Juréia", km=24.982, uf="MG",
)  # fmt: skip


def variation(km=15.409, line="Linha Cruzeiro-Juréia", uf="SP"):
    names = ["E. F. Minas-Rio (1884-1920)", "E. F. Sul de Minas (1920-1931)"]
    return station("p/d.htm", names, line=line, km=km, uf=uf)


# ------------------------------------------------------------- decisões históricas
def test_dh001_ef_norte_do_rio_e_distinta_da_paulista():
    found = by_name(SAO_PAULO, RIO)
    rio, paulista = found["E. F. Norte"], found["E. F. do Norte"]
    assert rio["entidade_id"] != paulista["entidade_id"]
    assert rio["entidade"] == "Estrada de Ferro Norte (Rio de Janeiro)"
    assert rio["situacao"] == companies.DECIDED and rio["justificativa"].startswith("DH-001")
    assert "efl_rj_petropolis/duque.htm" in rio["fontes"]
    assert "trens_sp_2/efnorte.htm" in rio["fontes"]
    assert paulista["entidade"] == "Estrada de Ferro do Norte"
    assert paulista["situacao"] == companies.SAME


def test_dh002_minas_rio_e_variacao_de_minas_e_rio():
    found = by_name(MINAS, variation())
    a, b = found["E. F. Minas-Rio"], found["E. F. Minas e Rio"]
    assert a["entidade_id"] == b["entidade_id"] and a["entidade"] == b["entidade"]
    assert a["entidade"] == "Estrada de Ferro Minas e Rio"
    assert a["situacao"] == companies.DECIDED and a["justificativa"].startswith("DH-002")
    assert "p/pereque.htm" in a["fontes"] and "celfulgencio.htm" in a["fontes"]
    assert a["texto_original"] == "E. F. Minas-Rio (1884-1920)"  # a fonte não é alterada


@pytest.mark.parametrize("context", [{"km": 300.0}, {"line": "Ramal de Teste"}, {"km": None}])
def test_dh002_so_vale_no_trecho_cruzeiro_tres_coracoes(context):
    found = by_name(MINAS, variation(**context))
    assert found["E. F. Minas-Rio"]["situacao"] == companies.PENDING
    assert found["E. F. Minas-Rio"]["entidade_id"] != found["E. F. Minas e Rio"]["entidade_id"]


@pytest.mark.parametrize("uf", ["SP", "MG", ""])
def test_decisoes_nao_dependem_do_estado(uf):
    assert by_name(MINAS, variation(uf=uf))["E. F. Minas-Rio"]["situacao"] == companies.DECIDED


def test_dh002_preserva_as_datas_de_cada_ficha():
    found = by_name(MINAS, variation())
    assert (found["E. F. Minas e Rio"]["ano_fim"], found["E. F. Minas-Rio"]["ano_fim"]) == (
        1910,
        1920,
    )


def test_dh003_associa_sem_unir_os_identificadores():
    found = by_name(MINAS, variation())
    sul, rede = found["E. F. Sul de Minas"], found["Rede Sul-Mineira"]
    assert sul["entidade_id"] != rede["entidade_id"]
    assert sul["associada_a"] == "Rede Sul-Mineira (DH-003)"
    assert rede["associada_a"] == "Estrada de Ferro Sul de Minas (DH-003)"
    assert (sul["ano_inicio"], rede["ano_inicio"]) == (1920, 1910)
    assert found["E. F. Minas-Rio"]["associada_a"] == ""


def test_decisoes_nao_se_estendem_a_outros_nomes():
    assert {name for d in DECISIONS for name in d.formas} == {
        "Estrada de Ferro Norte",
        "Estrada de Ferro Minas-Rio",
    }


def test_toda_decisao_tem_justificativa_e_fontes():
    for row in decision_rows():
        assert row["justificativa"] and row["fontes"].startswith("https://")


# ---------------------------------------------------------------- regra de contexto
def test_estado_em_comum_sozinho_nao_une():
    found = by_name(
        station("a.htm", ["E. F. Goiaz (1900-1910)"], line="Ramal A", uf="GO"),
        station("b.htm", ["E. F. Goiaz (1900-1910)"], line="Ramal A", uf="GO"),
        station("c.htm", ["E. F. Goyaz (1900-1910)"], line="Ramal B", uf="GO"),
    )
    assert found["E. F. Goyaz"]["situacao"] == companies.PENDING
    assert "estados em comum: GO" in found["E. F. Goyaz"]["justificativa"]
    assert found["E. F. Goyaz"]["entidade_id"] != found["E. F. Goiaz"]["entidade_id"]


@pytest.mark.parametrize(
    ("evidence", "text"),
    [
        ({"line": "Ramal A"}, "mesma linha"),
        ({"near": ["a.htm"]}, "estações vizinhas"),
        ({"next": "Rede Exemplo (1910-1920)"}, "mesma sucessora"),
    ],
)
def test_estados_diferentes_sozinhos_nao_separam(evidence, text):
    after = evidence.pop("next", None)
    found = by_name(
        station("a.htm", ["E. F. Goiaz (1900-1910)", "Rede Exemplo (1910-1920)"],
                line="Ramal A", uf="GO"),
        station("b.htm", ["E. F. Goiaz (1900-1910)"], uf="GO"),
        station("c.htm", ["E. F. Goyaz (1900-1910)", *([after] if after else [])], uf="MG",
                **evidence),
    )  # fmt: skip
    assert found["E. F. Goyaz"]["situacao"] == companies.CONTEXT
    assert found["E. F. Goyaz"]["entidade_id"] == found["E. F. Goiaz"]["entidade_id"]
    assert text in found["E. F. Goyaz"]["justificativa"]


def test_linha_de_nome_generico_nao_e_evidencia():
    found = by_name(
        station("a.htm", ["E. F. Goiaz (1900-1910)"], line="Linha-tronco"),
        station("b.htm", ["E. F. Goiaz (1900-1910)"], line="Linha-tronco"),
        station("c.htm", ["E. F. Goyaz (1900-1910)"], line="Linha-tronco"),
    )
    assert found["E. F. Goyaz"]["situacao"] == companies.PENDING


def test_nomes_distintos_continuam_separados_e_os_originais_ficam():
    audit = companies.audit_companies(
        [
            station("a.htm", ["E. F. Sorocabana (1900-1907)", "Sorocabana Railway (1907-1919)"]),
            station("b.htm", ["E. F. Dom Pedro II (1860-1889)", "E. F. Central do Brasil (1889-)"]),
            station("c.htm", ["Linha Sul - km 64 (1960)", "RFFSA/CBTU (1975-1990)"]),
        ]
    )
    found = {o["nome_extraido"]: o for o in audit.ocorrencias}
    assert len({o["entidade_id"] for o in audit.ocorrencias if o["entidade_id"]}) == 4
    assert found["Linha Sul - km 64"]["situacao"] == companies.NOT_COMPANY
    assert found["RFFSA/CBTU"]["situacao"] == companies.PENDING
    assert found["E. F. Dom Pedro II"]["texto_original"] == "E. F. Dom Pedro II (1860-1889)"
    row = next(r for r in audit.nomes if r["nome_extraido"] == "E. F. Sorocabana")
    assert row["nomes_parecidos_nao_unir"] == "Sorocabana Railway"
    assert (row["ano_mais_antigo"], row["ano_mais_recente"]) == (1900, 1907)
    assert row["sucessoras"] == "Sorocabana Railway: 1"
