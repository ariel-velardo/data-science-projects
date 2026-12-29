import pytest

from helpers import BASE, INDEX_HTML, station_html
from memoria_ferroviaria.inventory.pilot import compare_with_page
from memoria_ferroviaria.models.station import MediaKind, Station
from memoria_ferroviaria.parsers.media import extract_credits, same_picture
from memoria_ferroviaria.parsers.station import (
    _parse_facts,
    _parse_neighbors,
    classify_page,
    coverage,
    parse_index,
    parse_station,
    reinterpret,
)
from memoria_ferroviaria.parsers.text import make_soup
from memoria_ferroviaria.parsers.values import (
    parse_altitude,
    parse_company,
    parse_date,
    parse_dates,
    parse_measure,
    parse_tracks,
)

URL = BASE + "f/vila.htm"


def parse(url=URL, **kwargs):
    return parse_station(station_html(**kwargs).encode("cp1252"), url)


# --------------------------------------------------------------------------- datas
@pytest.mark.parametrize(
    ("text", "normalized", "start", "end", "precision"),
    [
        ("16.02.1867", "1867-02-16", "1867-02-16", "1867-02-16", "dia"),
        ("10/5/2014", "2014-05-10", "2014-05-10", "2014-05-10", "dia"),
        ("02/1911", "1911-02", "1911-02-01", "1911-02-28", "mes"),
        ("1929", "1929", "1929-01-01", "1929-12-31", "ano"),
        ("1871-72", None, "1871-01-01", "1872-12-31", "intervalo"),
        ("1977-9", None, "1977-01-01", "1979-12-31", "intervalo"),
        ("1909/1911", None, "1909-01-01", "1911-12-31", "intervalo"),
        ("anos 1880/90", None, "1880-01-01", "1899-12-31", "decada"),
        ("década de 1950", None, "1950-01-01", "1959-12-31", "decada"),
        ("c.1902", "1902", None, None, "ano"),
        ("1891?", "1891", None, None, "ano"),
        ("n/d", None, None, None, "desconhecida"),
        ("depois da guerra", None, None, None, "desconhecida"),
        ("31.02.1900", None, None, None, "desconhecida"),
    ],
)
def test_datas(text, normalized, start, end, precision):
    date = parse_date(text)
    assert date.original == text
    assert (date.normalizado, date.inicio, date.fim) == (normalized, start, end)
    assert date.precisao == precision


def test_data_aproximada_nunca_vira_exata():
    assert parse_date("c.1897").aproximada
    assert parse_date("1891?").incerta
    assert parse_date("anos 1970").aproximada
    assert not parse_date("1897").aproximada


def test_primeiro_de_janeiro_recebe_ressalva():
    assert "convenção" in parse_date("01.01.1881").observacao


def test_varias_datas_no_mesmo_campo():
    old, new = parse_dates("c.1902 (antiga); 10/5/2014 (nova)")
    assert (old.qualificador, old.aproximada) == ("antiga", True)
    assert (new.qualificador, new.normalizado) == ("nova", "2014-05-10")


# -------------------------------------------------------------- números e companhias
@pytest.mark.parametrize(
    ("text", "value", "year"),
    [
        ("117,450 (1935)", 117.45, 1935),
        ("723,002 m", 723.002, None),
        ("1.023,5 m", 1023.5, None),
        ("0", 0.0, None),
        ("1.023 m", None, None),
        ("n/d", None, None),
    ],
)
def test_medidas(text, value, year):
    measure = parse_measure(text)
    assert (measure.normalizado, measure.ano_referencia) == (value, year)
    assert measure.original == text


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1.023 m", 1023),
        ("881.742 m", 881.742),
        ("796,600 m", 796.6),
        ("5.500 m", None),
        ("-", None),
    ],
)
def test_altitude_com_ponto(text, value):
    altitude = parse_altitude(text)
    assert altitude.normalizado == value and altitude.original == text
    if "." in text and value:
        assert altitude.observacao.startswith("ponto lido como")


@pytest.mark.parametrize(
    ("text", "single", "start", "end", "precision", "uncertain"),
    [
        ("entre 1935 e 1942", None, "1935-01-01", "1942-12-31", "intervalo", False),
        ("anos 1920-30", None, "1920-01-01", "1939-12-31", "decada", False),
        ("provavelmente 1889", "1889", None, None, "ano", True),
        ("prov. 1945 (já demolido)", "1945", None, None, "ano", True),
        ("possivelmente 1891", "1891", None, None, "ano", True),
        ("anos 1950?", None, None, None, "decada", True),
    ],
)
def test_datas_aproximadas(text, single, start, end, precision, uncertain):
    found = parse_date(text)
    assert (found.normalizado, found.inicio, found.fim) == (single, start, end)
    assert (found.precisao, found.incerta, found.original) == (precision, uncertain, text)


@pytest.mark.parametrize("code", ["SPP-0980", "SP--0980"])
def test_codigo_com_erro_de_digitacao(code):
    station = parse_station(station_html(code=code).encode("cp1252"), BASE + "v/x.htm")
    assert station.codigo == "SP-0980" and station.linha
    assert f"código publicado como '{code}'" in station.alertas


def test_abertura_do_predio_e_segunda_linha():
    html = station_html(extra_row="<tr><td>Ramal de Teste - km 12,5</td></tr>").replace(
        "Data de constru&ccedil;&atilde;o", "Data de abertura"
    )
    station = parse_station(html.encode("cp1252"), BASE + "v/x.htm")
    assert station.construcao_predio[0].normalizado == "1902"
    assert any("abertura do prédio" in a for a in station.alertas)
    assert station.linha.normalizado == "Linha-tronco"
    assert station.ramal.normalizado == "Ramal de Teste"
    assert "Ramal de Teste - km 12,5" in station.campos_nao_reconhecidos


def test_reinterpretar_usa_so_os_textos_guardados():
    station = parse_station(station_html().encode("cp1252"), BASE + "v/x.htm")
    facts = station.factual()
    assert reinterpret(facts) == facts
    old = {
        **facts,
        "construcao_predio": [],
        "altitude_m": {"original": "1.023 m", "normalizado": None},
        "campos_nao_reconhecidos": ["Data de abertura do prédio atual: 1916"],
    }
    new = reinterpret(old)
    assert new["construcao_predio"][0]["normalizado"] == "1916"
    assert new["altitude_m"]["normalizado"] == 1023
    assert new["contagens"] == facts["contagens"] and not new["campos_nao_reconhecidos"]
    assert reinterpret(new) == new


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(1867-1946)", (1867, 1946, False)),
        ("(1946-)", (1946, None, True)),
        ("(1951-c.1975)", (1951, 1975, False)),
        ("(1975 - c.1985)", (1975, 1985, False)),
        ("(c.1915-c.1965)", (1915, 1965, False)),
        ("(n/d -1952)", (None, 1952, False)),
        ("(1971-n/d)", (1971, None, False)),
        ("(1891-1966/7)", (1891, 1966, False)),
        ("(1910?-1920?)", (1910, 1920, False)),
    ],
)
def test_periodo_da_companhia(text, expected):
    company = parse_company(f"E. F. Exemplo {text}")
    assert company.nome == "E. F. Exemplo"
    assert (company.ano_inicio, company.ano_fim, company.em_aberto) == expected
    assert company.original.endswith(text)


def test_parenteses_que_nao_sao_periodo_ficam_no_nome():
    assert parse_company("E. F. Exemplo (Ramal Sul)").nome == "E. F. Exemplo (Ramal Sul)"


def test_companhias():
    ended = parse_company("E. F. Exemplo (1946-1975)")
    assert (ended.nome, ended.ano_inicio, ended.ano_fim) == ("E. F. Exemplo", 1946, 1975)
    assert parse_company("CPTM (1992-)").em_aberto
    assert parse_company("Sem Período").ano_inicio is None


def test_trilhos():
    values = [parse_tracks(t).normalizado for t in ("com trilhos", "sem trilhos", "com? trilhos")]
    assert values == ["com_trilhos", "sem_trilhos", "incerto"]


# ------------------------------------------------------------------- página completa
def test_ficha_completa():
    s = parse()
    assert (s.codigo, s.uf, s.nome.normalizado) == ("SP-9001", "SP", "VILA FICTÍCIA")
    assert s.nomes_anteriores == ["PARADA VELHA"]
    assert s.municipio.normalizado == "Cidade Exemplo"
    assert s.linha.normalizado == "Linha-tronco" and s.ramal is None
    assert s.quilometragem.normalizado == 117.45
    assert [c.nome for c in s.companhias] == ["Cia. de Ferro Exemplo", "Rede Modelo"]
    assert s.uso_informado.ano_referencia == 2007
    assert "pode não valer hoje" in s.uso_informado.observacao
    assert [n.nome for n in s.estacoes_anteriores] == ["Antes"]
    assert [n.url for n in s.proximas_estacoes] == [BASE + "d/depois.htm"]
    assert s.historia_linha == "Linha inventada para teste."
    assert "ACIMA" not in s.historia_estacao and "Fontes" not in s.historia_estacao
    assert s.referencias == ["Fulano, pesquisa local", "Guia Fictício, 1960"]
    assert s.atualizacao_pagina.normalizado == "2021-07-26"
    assert s.autor_pagina == "Autor Exemplo"
    assert s.campos_nao_reconhecidos == [] and s.alertas == []


def test_depoimento_com_aspas_internas():
    (testimony,) = parse().depoimentos
    assert testimony.atribuicao == "Pessoa Inventada, 11/11/2002"
    assert '"Bar do Fim"' in testimony.texto


def test_midias_legendas_e_creditos():
    media = {m.url.rsplit("/", 1)[1]: m for m in parse().midias}
    assert media["mapa.jpg"].tipo is MediaKind.MAP and media["mapa.jpg"].legenda is None
    assert media["jornal_g.jpg"].tipo is MediaKind.NEWSPAPER
    assert media["patio.jpg"].creditos == ["Prof. Fulano A. de Tal"]
    assert media["g1.jpg"].creditos == ["Beltrana Silva"]
    assert media["g1.jpg"].url_miniatura.endswith("peq/g1-peq.jpg")


def test_dados_ausentes_ficam_vazios():
    s = parse(altitude="", opening="", use="", tracks="", building="n/d", line="")
    assert s.altitude_m is None and s.inauguracao == [] and s.uso_informado is None
    assert s.trilhos is None and s.quilometragem is None and s.conservacao is None
    assert s.construcao_predio[0].normalizado is None
    assert not coverage(s)["altitude_m"]


def test_campo_desconhecido_e_sinalizado():
    s = parse(extra_row="<tr><td>Bitola: 1,60 m</td></tr>")
    assert s.campos_nao_reconhecidos == ["Bitola: 1,60 m"]


def test_variacoes_de_layout():
    s = parse(
        line="Ramal de Teste - km 12,3 (1960)",
        municipality="Munic&iacute;pio do Rio de Janeiro, RJ",
        code="RJ-0001",
        altitude="Altitude: 8 m",
        sidebar_title="Esta&ccedil;&otilde;es da linha:",
        use="<b>Uso atual:</b> demolida (2001)",
    )
    assert s.ramal.normalizado == "Ramal de Teste" and s.linha is None
    assert s.municipio.normalizado == "Rio de Janeiro"
    assert s.altitude_m.normalizado == 8
    assert [n.nome for n in s.proximas_estacoes] == ["Depois"]
    assert (s.conservacao.normalizado, s.conservacao.ano_referencia) == ("demolida", 2001)


def test_sequencia_de_municipios():
    s = parse(
        municipality="Munic&iacute;pios de Alfa (1883-1889);<br> Beta (atual Gama) (1889-1934);"
        " Delta (1934-), SP"
    )
    assert s.nome.normalizado == "VILA FICTÍCIA"
    assert s.municipio.normalizado == "Delta" and s.uf == "SP"
    assert s.municipio.original.startswith("Municípios de Alfa")
    assert [(m.nome, m.ano_inicio, m.ano_fim) for m in s.municipios_anteriores] == [
        ("Alfa", 1883, 1889),
        ("Beta (atual Gama)", 1889, 1934),
    ]


def test_uf_divergente_gera_alerta():
    assert any("diverge" in a for a in parse(code="MG-0001").alertas)


def test_estacoes_homonimas_tem_identificadores_distintos():
    one, two = parse(url=BASE + "f/vila.htm"), parse(url=BASE + "mmg/vila.htm")
    assert one.nome.normalizado == two.nome.normalizado
    assert one.id_interno != two.id_interno
    assert parse().id_interno == one.id_interno


def test_metadados_factuais_nao_levam_textos_autorais():
    data = str(parse().factual())
    assert "Linha inventada" not in data and "Bar do Fim" not in data and "Beltrana" not in data


def test_indice_inclui_estacao_sem_pagina():
    soup = make_soup(INDEX_HTML)
    assert classify_page(soup) == "indice"
    entries = parse_index(soup, BASE + "v/est-v.htm")
    assert [(e.name, e.company, e.url) for e in entries] == [
        ("Vila Fictícia", "Exemplo", BASE + "v/vila.htm"),
        ("Sem Página", "Modelo", ""),
    ]


def test_pagina_vazia_ou_estranha_nao_quebra():
    assert parse_station(b"", URL).nome is None
    assert classify_page(make_soup("<p>nada</p>")) == "outra"


def test_comparacao_com_a_pagina_aponta_divergencia():
    station = parse()
    station.linha.original = "Linha que não está na página"
    _, wrong = compare_with_page(station, make_soup(station_html()).get_text(" "))
    assert wrong == ["linha: 'Linha que não está na página'"]


@pytest.mark.parametrize(
    ("caption", "expected"),
    [
        ("Vista. Autor desconhecido", ["Autor desconhecido"]),
        ("A estação em 1889. Acervo Fulano de Tal", ["Acervo Fulano de Tal"]),
        ("Pátio (Foto Eliana B. Souza, em 3/10/1987).", ["Eliana B. Souza"]),
        ("Foto publicada em jornal no dia da festa", []),
    ],
)
def test_creditos(caption, expected):
    assert extract_credits(caption) == expected


# --------------------------------------------------------- legendas e ampliações
def media_of(body: str) -> dict:
    page = (
        "<table><tr><td>X (1900-1901)</td></tr><tr><td><span class='estacao'>"
        "<a href='f/capa.jpg'><img src='f/peq/capa-peq.jpg'></a>TESTE</span><br>"
        "Munic\xedpio de Teste, SP</td></tr><tr><td>Linha - km 1</td><td>SP-1111</td></tr>"
        f"<tr><td>A ESTA\xc7\xc3O: Texto. {body}</td></tr></table>"
    )
    station = parse_station(page.encode("cp1252"), BASE + "f/t.htm")
    result = {m.url.rsplit("/", 1)[1]: m for m in station.midias}
    result["alertas"] = station.alertas
    return result


def test_legenda_abaixo_pertence_a_proxima_imagem():
    m = media_of(
        "<img src='a.jpg'><br><b>ACIMA:</b> Primeira (O Malho, 1923). <b>ABAIXO:</b> Segunda."
        "<br><img src='b.jpg'><br>(Fontes: X)"
    )
    assert m["a.jpg"].legenda == "ACIMA: Primeira (O Malho, 1923)."
    assert m["b.jpg"].legenda == "ABAIXO: Segunda."


def test_legenda_compartilhada_por_imagens_seguidas():
    m = media_of("<img src='a.jpg'> <img src='b.jpg'><br><i>ACIMA:</i> (esquerda) A; (direita) B.")
    assert m["a.jpg"].legenda == m["b.jpg"].legenda == "ACIMA: (esquerda) A; (direita) B."
    assert m["a.jpg"].legenda_compartilhada and m["b.jpg"].legenda_compartilhada


def test_legenda_depois_de_tabela_so_de_imagens():
    m = media_of(
        "<table><tr><td><img src='a.jpg'></td><td><img src='b.jpg'></td></tr></table>"
        "<i></i> <b>ACIMA:</b> P\xe1tio (Autor desconhecido).<br><img src='c.jpg'>"
    )
    assert m["a.jpg"].legenda == m["b.jpg"].legenda == "ACIMA: P\xe1tio (Autor desconhecido)."
    assert m["c.jpg"].legenda is None
    assert "1 imagem(ns) sem legenda associada" in m["alertas"]


def test_cada_imagem_fica_com_o_texto_da_celula_vizinha():
    m = media_of(
        "<table><tr><td><img src='a.jpg'></td><td>Legenda A</td>"
        "<td><img src='b.jpg'></td><td>Legenda B</td></tr></table>"
    )
    assert (m["a.jpg"].legenda, m["b.jpg"].legenda) == ("Legenda A", "Legenda B")


def test_legendas_na_linha_seguinte():
    m = media_of(
        "<table><tr><td><img src='a.jpg'></td><td><img src='b.jpg'></td></tr>"
        "<tr><td>Legenda A</td><td>Legenda B</td></tr></table>"
    )
    assert (m["a.jpg"].legenda, m["b.jpg"].legenda) == ("Legenda A", "Legenda B")


def test_legenda_nao_engole_o_texto_seguinte():
    m = media_of("<img src='a.jpg'><br>ACIMA: Vista.<br><br>Em 1950 a linha foi retificada.")
    assert m["a.jpg"].legenda == "ACIMA: Vista."


def test_texto_sem_rotulo_nao_vira_legenda():
    m = media_of("<img src='a.jpg'><br>Em 1950 a linha foi retificada.")
    assert m["a.jpg"].legenda is None


def test_ampliacao_que_aponta_para_outra_imagem():
    m = media_of(
        "<table><tr><td><a href='x8941b.jpg'><img src='x8831.jpg'></a></td><td>Geada</td></tr>"
        "</table><table><tr><td><a href='x8941b.jpg'><img src='x8941.jpg'></a></td>"
        "<td>Desastre</td></tr></table>"
    )
    assert m["x8831.jpg"].legenda == "Geada"
    assert m["x8831.jpg"].url_vinculada.endswith("x8941b.jpg")
    assert m["x8941b.jpg"].legenda == "Desastre"
    assert m["x8941b.jpg"].url_miniatura.endswith("x8941.jpg")


@pytest.mark.parametrize(
    ("thumb", "large", "same"),
    [
        ("peq/a05-peq.jpg", "a05.jpg", True),
        ("a8981.jpg", "a8981b.jpg", True),
        ("a8831.jpg", "a8941b.jpg", False),
        ("montesanto-peq.jpg", "passos.jpg", False),
    ],
)
def test_mesma_imagem(thumb, large, same):
    assert same_picture(BASE + thumb, BASE + large) is same


def test_capa_repetida_na_galeria_vira_um_registro():
    m = media_of("<table><tr><td><a href='f/capa.jpg'><img src='f/peq/capa-peq.jpg'></a><br>"
                 "Vista. Foto Fulano de Tal</td></tr></table>")  # fmt: skip
    assert m["capa.jpg"].capa and m["capa.jpg"].creditos == ["Fulano de Tal"]


def test_link_para_foto_sem_miniatura_e_registrado():
    m = media_of("<a href='fotos/oculta.jpg'> </a>")
    assert not m["oculta.jpg"].exibida


# ---------------------------------------------------------- campos ausentes na página
@pytest.mark.parametrize(
    "municipality",
    ["Município de , RO", "Município de, RO", "Municípios de ;, RO", "Município de (1900-), RO"],
)
def test_estado_sem_municipio(municipality):
    s = parse(municipality=municipality, code="RO-0001")
    assert s.municipio is None and s.municipios_anteriores == []
    assert s.uf == "RO" and s.nome.normalizado == "VILA FICTÍCIA"
    assert s.companhias and s.inauguracao and s.linha
    assert "município ausente na página" in s.alertas


def test_periodo_vazio_nao_esconde_o_municipio_valido():
    s = parse(municipality="Municípios de ; Cidade Nova (1934-), SP")
    assert s.municipio.normalizado == "Cidade Nova"
    assert "município ausente na página" not in s.alertas


def test_ficha_sem_companhia():
    html = station_html().replace("Cia. de Ferro Exemplo (1867-1946)<br>", "")
    s = parse_station(html.replace("Rede Modelo (1946-)", "").encode("cp1252"), URL)
    assert s.companhias == [] and s.nome and s.municipio


@pytest.mark.parametrize("opening", ["", ";", "n/d", "?", "1902 e", "00.00.0000", "13/1900", "c."])
def test_datas_incompletas_ficam_sem_valor(opening):
    s = parse(opening=f"<b>Inauguração:</b> {opening}")
    assert s.codigo and all(not d.inicio and d.normalizado is None for d in s.inauguracao)


@pytest.mark.parametrize(
    "html",
    [
        "",
        "<td>SP-0001</td>",
        "<table><td>SP-0001",
        "<div><td>Siga a linha:</td></div>",
        "<table><tr><td>Município de",
        station_html()[:900],
        station_html().replace("<tr", "<x").replace("</tr>", ""),
        station_html().replace("</td>", ""),
    ],
)
def test_html_malformado_nao_derruba_o_parser(html):
    assert parse_station(html.encode("cp1252"), URL).url_original == URL


def test_celulas_fora_de_linha_de_tabela():
    """O navegador aceita <td> solto; o parser não pode supor que exista um <tr>."""
    soup = make_soup("<html><body></body></html>")
    for text in ("SP-0001", "Siga a linha:"):
        cell = soup.new_tag("td")
        cell.string = text
        soup.body.append(cell)
    station = Station(id_interno="x", url_original=URL, versao_parser="t")
    _parse_facts(soup, station)
    _parse_neighbors(soup, URL, station)
    assert station.codigo == "SP-0001" and station.linha is None


# ------------------------------------------------- variações encontradas na auditoria
def test_municipio_sem_uf_nao_derruba_nome_nem_companhias():
    s = parse(
        municipality="Munic&iacute;pio de", code="PE-9001", line="<b>Linha Sul -</b> km 64 (1960)"
    )
    assert s.nome.normalizado == "VILA FICTÍCIA" and s.nomes_anteriores == ["PARADA VELHA"]
    assert s.municipio is None and s.uf == "PE"
    assert [c.nome for c in s.companhias] == ["Cia. de Ferro Exemplo", "Rede Modelo"]
    assert s.linha.normalizado == "Linha Sul" and s.quilometragem.normalizado == 64


@pytest.mark.parametrize("name", ["?", "-", "xx", "n/d"])
@pytest.mark.parametrize("ending", ["", ", SP"])
def test_marcador_no_lugar_do_municipio(name, ending):
    s = parse(municipality=f"Munic&iacute;pio de {name}{ending}")
    assert s.municipio is None and s.nome.normalizado == "VILA FICTÍCIA" and s.uf == "SP"
    assert s.companhias and "município ausente na página" in s.alertas


def test_municipios_com_periodo_e_sem_uf_nao_viram_companhias():
    s = parse(
        municipality="Munic&iacute;pio de Alfa (1884-1960)<br>Munic&iacute;pio de Beta (1960-)"
    )
    assert not any("Munic" in c.nome for c in s.companhias)


def test_municipio_com_nome_e_sem_uf():
    s = parse(municipality="Munic&iacute;pio de Cidade Exemplo")
    assert s.municipio.normalizado == "Cidade Exemplo" and s.uf == "SP"


@pytest.mark.parametrize("company", ["E. F. Exemplo", "E. F. Exemplo (n/d)"])
def test_companhia_sem_periodo(company):
    html = station_html().replace(
        "Cia. de Ferro Exemplo (1867-1946)<br>\nRede Modelo (1946-)", company
    )
    assert company in html
    (found,) = parse_station(html.encode("cp1252"), URL).companhias
    assert (found.nome, found.original) == ("E. F. Exemplo", company)
    assert found.ano_inicio is None and found.ano_fim is None


@pytest.mark.parametrize("period", ["(n/d)", "(-)", "(anos 1960-1975)", "(1975-anos 1980)"])
def test_periodo_vago_sai_do_nome_e_nao_vira_ano_exato(period):
    company = parse_company(f"E. F. Exemplo {period}")
    assert company.nome == "E. F. Exemplo" and company.original.endswith(period)
    assert company.ano_inicio is None and company.ano_fim is None


@pytest.mark.parametrize("label", ["Altirude:", "Altitude -", "Altitude:"])
def test_rotulo_de_altitude_com_erro(label):
    assert parse(altitude=f"<b>{label}</b> 771 m").altitude_m.normalizado == 771


def test_codigo_com_hifen_duplo():
    s = parse(code="SP--9001")
    assert s.quilometragem.normalizado == 117.45 and s.codigo == "SP-9001"


def test_estacao_atual_com_link_proprio_separa_as_vizinhas():
    html = station_html().replace(
        "Vila Fict&iacute;cia<br> <a", '<a href="errada.htm">Vila Fict&iacute;cia</a><br> <a'
    )
    s = parse_station(html.encode("cp1252"), URL)
    assert [n.nome for n in s.estacoes_anteriores] == ["Antes"]
    assert [n.nome for n in s.proximas_estacoes] == ["Depois"]


@pytest.mark.parametrize(
    "heading",
    [
        '<a href="../linha.htm">Esta&ccedil;&otilde;es da linha</a><br>...<br>',
        '<a href="indice.htm">Indice</a><br><a href="../uf.htm">Esta&ccedil;&otilde;es do '
        'Estado</a><br>...<br><a href="../r.htm">Rede - Linha Exemplo</a><br>...<br>',
    ],
)
def test_titulo_com_link_nao_e_a_sequencia_de_estacoes(heading):
    start = '<a href="indice.htm">Indice de esta&ccedil;&otilde;es</a><br>...<br>'
    assert start in station_html()
    s = parse_station(station_html().replace(start, heading).encode("cp1252"), URL)
    assert [n.nome for n in s.estacoes_anteriores] == ["Antes"]
    assert [n.nome for n in s.proximas_estacoes] == ["Depois"]
    assert not any("vizinhas" in a for a in s.alertas)


def test_sequencia_dividida_por_periodo_fica_pendente():
    html = station_html().replace(
        '<a href="../a/antes.htm">Antes</a><br>',
        '<a href="../a/antes.htm">Antes</a><br>(1910-70)<br>',
    )
    s = parse_station(html.encode("cp1252"), URL)
    assert s.estacoes_anteriores == [] and s.proximas_estacoes == []
    assert any("vizinhas não separadas" in a for a in s.alertas)
