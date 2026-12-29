import pytest

from helpers import BASE, station_html
from memoria_ferroviaria.crawler.links import extract_links
from memoria_ferroviaria.crawler.urls import (
    classify,
    image_role,
    is_internal,
    is_trap,
    normalize,
)
from memoria_ferroviaria.parsers.text import block_text, decode_html, make_soup
from memoria_ferroviaria.utils.common import image_size
from memoria_ferroviaria.validation.content import content_problem

PAGE = BASE + "f/vila.htm"


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("../a/antes.htm", BASE + "a/antes.htm"),
        ("fotos/x.jpg", BASE + "f/fotos/x.jpg"),
        ("http://estacoesferroviarias.com.br/f/x.htm#topo", BASE + "f/x.htm"),
        ("HTTPS://WWW.EstacoesFerroviarias.com.br/F/X.htm", BASE + "F/X.htm"),
        ("..\\a\\b.htm", BASE + "a/b.htm"),
        ("mapa linha.jpg", BASE + "f/mapa%20linha.jpg"),
        ("mapa%20linha.jpg", BASE + "f/mapa%20linha.jpg"),
        ("estação.htm", BASE + "f/esta%C3%A7%C3%A3o.htm"),
        ("../../../acima.htm", BASE + "acima.htm"),
        ("http://exemplo.org:80/a", "http://exemplo.org/a"),
        ("#topo", None),
        ("mailto:x@y.z", None),
        ("javascript:abrir()", None),
        ("http://[invalido", None),
        ("", None),
    ],
)
def test_normalizacao(href, expected):
    assert normalize(href, PAGE) == expected


def test_link_da_raiz_que_sobe_alem_do_topo():
    assert normalize("../a/est-a.htm", BASE + "index_sp.htm") == BASE + "a/est-a.htm"


def test_escopo_e_tipos():
    assert is_internal(PAGE) and not is_internal("https://estacoesferroviarias.com.br.evil.org/")
    assert [classify(BASE + x) for x in ("a.htm", "", "b.JPG", "c.pdf", "d.xyz")] == [
        "pagina", "pagina", "imagem", "documento", "outro",
    ]  # fmt: skip


def test_ciclo_de_links_relativos_e_descartado():
    assert is_trap(BASE + "amapa/amapa/amapa/indice.htm")
    assert not is_trap(BASE + "f/fotos/fotospeq/x.jpg")


def test_links_da_pagina():
    links = extract_links(make_soup(station_html()), PAGE)
    by_url = {(link.url, link.relation): link for link in links}
    assert by_url[(BASE + "f/fotos/g1.jpg", "imagem_ampliada")].kind == "imagem"
    assert (BASE + "f/fotos/peq/g1-peq.jpg", "imagem_incorporada") in by_url
    assert by_url[("http://exemplo.org/x.htm", "link")].external
    assert not any("mailto" in link.url or "javascript" in link.url for link in links)


def test_codificacao_antiga_declarada_como_latin1():
    text, name = decode_html(b'<meta charset="iso-8859-1"> Jundia\xed \x93aspas\x94 \x96')
    assert "Jundiaí “aspas” –" in text
    assert name == "windows-1252"


def test_utf8_com_declaracao_errada():
    assert decode_html('<meta charset="iso-8859-1">Estação'.encode())[0].endswith("Estação")


def test_bytes_invalidos_nao_perdem_o_restante():
    text, name = decode_html(b"Jundia\xed \x81 fim")
    assert text.startswith("Jundiaí") and text.endswith("fim")
    assert "inválidos" in name


def test_charset_desconhecido():
    assert decode_html(b"<meta charset=x-nada>caf\xe9")[0].endswith("café")


def test_html_malformado():
    soup = make_soup("<table><tr><td>Um<br>Dois<td><b>Tr&ecirc;s</table><p>Quatro<!-- c -->")
    assert block_text(soup).split() == ["Um", "Dois", "Três", "Quatro"]


@pytest.mark.parametrize(
    ("kind", "url", "head", "size", "expected"),
    [
        ("imagem", "x.jpg", b"", 0, "vazio"),
        ("imagem", "x.jpg", b"\r\n<HTML><body>404", 50, "HTML recebido no lugar de imagem"),
        ("imagem", "x.jpg", b"texto", 5, "não corresponde"),
        ("documento", "x.pdf", b"<!DOCTYPE html>", 50, "HTML recebido no lugar de documento"),
        ("documento", "x.pdf", b"PK\x03\x04", 50, "PDF"),
        ("pagina", "x.htm", b"\xff\xd8\xff", 50, "binário"),
        ("imagem", "x.jpg", b"\xff\xd8\xff\xe0", 50, None),
        ("imagem", "x.jpg", b"GIF89a", 50, None),
        ("pagina", "x.htm", b"<html>", 50, None),
    ],
)
def test_conteudo_invalido(kind, url, head, size, expected):
    problem = content_problem(kind, url, head, size)
    assert (problem is None) if expected is None else expected in problem


def test_fotos_abertas_por_javascript_sao_descobertas():
    html = """<a href="javascript:abre('fotos/g.jpg')">x</a>
    <img src="p.jpg" onclick="window.open('grande.JPG','w')">
    <meta http-equiv="refresh" content="0; url=nova.htm"><embed src="mapa.pdf">"""
    found = {
        (link.url.removeprefix(BASE), link.relation)
        for link in extract_links(make_soup(html), BASE)
    }
    assert ("fotos/g.jpg", "javascript") in found and ("grande.JPG", "javascript") in found
    assert ("nova.htm", "redirecionamento_meta") in found and ("mapa.pdf", "incorporado") in found


def test_endereco_repetitivo_e_registrado_com_motivo():
    (link,) = extract_links(make_soup('<a href="a/a/a/x.htm">x</a>'), BASE)
    assert "repetitivo" in link.ignored


@pytest.mark.parametrize(
    ("path", "role"),
    [
        ("graphics/spacer.gif", "decorativa"),
        ("f/fotos/fotospeq/x-peq.jpg", "miniatura"),
        ("ramais/spr-peq.jpg", "miniatura"),
        ("f/fotos/x.jpg", "conteudo"),
    ],
)
def test_papel_da_imagem(path, role):
    assert image_role(BASE + path) == role


def test_dimensoes_de_imagem():
    jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x01\x2c\x01\xc2\x03"
    assert image_size(jpeg) == (450, 300)
    assert image_size(b"GIF89a\x0a\x00\x05\x00") == (10, 5)
    assert image_size(b"\xff\xd8\xff") is None and image_size(b"") is None
