"""Descoberta de links em uma página."""

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from memoria_ferroviaria.crawler import urls


@dataclass(frozen=True)
class Link:
    url: str
    kind: str
    relation: str
    external: bool
    ignored: str | None = None  # motivo, quando o endereço é registrado mas não visitado


_SOURCES = (
    ("a", "href", "link"),
    ("area", "href", "link"),
    ("frame", "src", "quadro"),
    ("iframe", "src", "quadro"),
    ("img", "src", "imagem_incorporada"),
    ("input", "src", "imagem_incorporada"),
    ("body", "background", "imagem_de_fundo"),
    ("table", "background", "imagem_de_fundo"),
    ("td", "background", "imagem_de_fundo"),
    ("embed", "src", "incorporado"),
    ("object", "data", "incorporado"),
)
# Páginas antigas abrem fotos com window.open('foto.jpg').
_JS_TARGET = re.compile(
    r"""['"]([^'"\s<>]+\.(?:html?|jpe?g|gif|png|bmp|tiff?|pdf|docx?|txt))['"]""", re.I
)
_REFRESH = re.compile(r"url\s*=\s*['\"]?([^'\";]+)", re.I)


def _hidden_targets(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """Endereços em JavaScript e em redirecionamentos por <meta>."""
    found = []
    for tag in soup.find_all(True):
        for attribute, value in tag.attrs.items():
            is_script = attribute.lower().startswith("on") or (
                attribute == "href" and str(value).lower().lstrip().startswith("javascript:")
            )
            if is_script:
                found += [(target, "javascript") for target in _JS_TARGET.findall(str(value))]
    for tag in soup.find_all("meta", attrs={"content": True}):
        if (tag.get("http-equiv") or "").lower() == "refresh":
            found += [
                (t.strip(), "redirecionamento_meta") for t in _REFRESH.findall(tag["content"])
            ]
    return found


def extract_links(soup: BeautifulSoup, page_url: str) -> list[Link]:
    """Links únicos da página. Scripts externos e anúncios não são considerados."""
    base_tag = soup.find("base", href=True)
    base = (urls.normalize(base_tag["href"], page_url) if base_tag else None) or page_url
    targets = [
        (tag[attribute], relation)
        for tag_name, attribute, relation in _SOURCES
        for tag in soup.find_all(tag_name, attrs={attribute: True})
    ]
    found: dict[tuple[str, str], Link] = {}
    for href, relation in targets + _hidden_targets(soup):
        url = urls.normalize(href, base)
        if url is None:
            continue
        kind = urls.classify(url)
        if relation == "link" and kind == urls.IMAGE:
            relation = "imagem_ampliada"
        reason = "endereço repetitivo ou longo demais" if urls.is_trap(url) else None
        link = Link(url, kind, relation, not urls.is_internal(url), reason)
        found.setdefault((url, relation), link)
    return list(found.values())
