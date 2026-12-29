"""Mídias de uma página: qual arquivo é o maior, qual legenda pertence a qual imagem.

Regras, na ordem em que são tentadas:
1. Imagem em célula com texto próprio (galeria): o texto da célula é a legenda.
2. Imagem em célula sem texto: vale a célula de texto vizinha na linha ou, se não houver,
   a célula de mesma posição na linha seguinte.
3. Imagem no corpo do texto: só vale texto rotulado. "ACIMA:" e "AO LADO:" descrevem as imagens
   anteriores; "ABAIXO:" descreve a próxima. Imagens seguidas com uma só legenda a compartilham.
O que ficar sem legenda é contado nos alertas, nunca adivinhado.
"""

import re

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.models.station import Media, MediaKind, Station
from memoria_ferroviaria.parsers.text import squash

_LABEL = r"(?:ACIMA|ABAIXO|AO LADO|[AÀ] (?:ESQUERDA|DIREITA))"
CAPTION = re.compile(rf"^\W*{_LABEL}[^:]{{0,40}}:", re.I)
_LABEL_START = re.compile(r"\b(?=(?:ACIMA|ABAIXO|AO LADO)\b[^:\n]{0,40}:)")
_BELOW = re.compile(r"^\W*ABAIXO\b", re.I)
_SOURCES_START = re.compile(r"\(?\s*Fontes?\s*:", re.I)
PRESS = re.compile(
    r"\b(?:O Estado de S|Folha d[ea]|Correio|Jornal|Gazeta|Di[aá]rio|Revista|A Prov[ií]ncia|"
    r"O Globo|Estad[aã]o|Tribuna|Not[ií]cias|G1)\b",
    re.I,
)
_CREDITS = (
    re.compile(
        r"\bFotos?(?:grafias?)?\s*:?\s+(?:cedidas?\s+por|(?:de|do|da|por)\s)?\s*"
        r"((?:[A-ZÀ-Ý]|(?:livro|revista)\b)[^,;()]*)"
    ),
    re.compile(r"\b(Acervo\s+[^,;()]+)", re.I),
    re.compile(r"\b(Aut(?:or|oria)(?: e data)? desconhecid[oa]s?)\b", re.I),
    re.compile(r"\b(Cr[eé]ditos? na foto)\b", re.I),
    re.compile(r"\b(Cole[cç][aã]o\s+[^,;()]+)"),
    re.compile(r"\bCess[aã]o\s*:?\s+([A-ZÀ-Ý][^,;()]*)", re.I),
)
# Fim do crédito: "em 1987", " - " ou fim de frase (ignora "Prof.", "Eng." e iniciais).
_CREDIT_END = re.compile(
    r"\s+em\s+(?=\d|(?:janeiro|fevereiro|março|abril|maio|junho|julho|agosto|setembro|outubro"
    r"|novembro|dezembro)\b)|\s+-\s+|(?<!Prof)(?<!Eng)(?<!Dra)(?<=[a-zà-ÿ]{3})\.\s+(?=[A-ZÀ-Ý])"
)


def extract_credits(caption: str) -> list[str]:
    credits = []
    for pattern in _CREDITS:
        for match in pattern.findall(caption):
            credit = _CREDIT_END.split(match)[0].strip(" .-")
            if credit and credit not in credits:
                credits.append(credit)
    return credits


# ------------------------------------------------------------------------ legendas
def _tokens(node: Tag, skip: set[int]) -> list[Tag | str]:
    """Imagens e trechos de texto, na ordem da página. Linha em branco vira '\\n\\n'."""
    out: list[Tag | str] = []

    def visit(element: Tag) -> None:
        for child in element.children:
            if isinstance(child, NavigableString):
                if not isinstance(child, PreformattedString):
                    out.append(re.sub(r"\s+", " ", child))
            elif child.name == "img":
                out.append(child)
            elif child.name == "br":
                out.append("\n")
            elif child.name in {"script", "style"} or id(child) in skip:
                continue
            else:
                visit(child)
                if child.name in {"p", "div", "table"}:
                    out.append("\n")

    visit(node)
    merged: list[Tag | str] = []
    for item in out:
        if isinstance(item, str) and merged and isinstance(merged[-1], str):
            merged[-1] += item
        else:
            merged.append(item)
    return merged


def _flow(node: Tag, skip: set[int], captions: dict[int, tuple[str, bool]], labelled: bool) -> None:
    """Associa legendas em texto corrido. `labelled` exige rótulo (ACIMA:, ABAIXO:...)."""
    group: list[Tag] = []  # imagens ainda sem legenda
    below: str | None = None  # legenda "ABAIXO:" à espera da próxima imagem

    def assign(images: list[Tag], text: str) -> None:
        for image in images:
            captions.setdefault(id(image), (text, len(images) > 1))

    for item in _tokens(node, skip):
        if isinstance(item, Tag):
            if below is not None:
                assign([item], below)
                below = None
            else:
                group.append(item)
            continue
        text = _SOURCES_START.split(item)[0]
        if not squash(text):
            continue
        pieces = [p for p in _LABEL_START.split(text) if squash(p)]
        # Sobra só pontuação antes do rótulo, como "(" ou "- ": não conta como texto.
        pieces = [p for p in pieces if re.search(r"\w", p)]
        for piece in pieces:
            # A legenda termina na linha em branco; o resto é texto da página.
            caption = squash(re.split(r"\n[ \t]*\n", piece.strip())[0])
            if CAPTION.match(caption):
                if _BELOW.match(caption):
                    below = caption
                else:
                    assign(group, caption)
            elif not labelled:
                assign(group, caption)
        group = []


def _direct_cells(row: Tag) -> list[Tag]:
    return [c for c in row.find_all(["td", "th"], recursive=False)]


def _text(node: Tag) -> str:
    return squash(node.get_text(" "))


def _table(table: Tag, captions: dict[int, tuple[str, bool]], history_cell: Tag | None) -> None:
    rows = [r for r in table.find_all("tr") if r.find_parent("table") is table]
    for number, row in enumerate(rows):
        cells = _direct_cells(row)
        for position, cell in enumerate(cells):
            images = cell.find_all("img")
            if not images or cell is history_cell or cell.find("table"):
                continue
            if _text(cell):
                _flow(cell, set(), captions, labelled=False)
                continue
            text = _neighbor_text(cells, position)
            if text is None and number + 1 < len(rows):
                below = _direct_cells(rows[number + 1])
                if len(below) == len(cells) and not below[position].find("img"):
                    text = _text(below[position]) or None
            if text:
                for image in images:
                    captions.setdefault(id(image), (text, len(images) > 1))


def _neighbor_text(cells: list[Tag], position: int) -> str | None:
    """Texto ao lado, à direita ou à esquerda, sem pular outra célula com imagem."""
    for step in (1, -1):
        index = position + step
        while 0 <= index < len(cells) and not cells[index].find("img"):
            if text := _text(cells[index]):
                return text
            index += step
    return None


def _map_captions(soup: BeautifulSoup, history_cell: Tag | None) -> dict[int, tuple[str, bool]]:
    captions: dict[int, tuple[str, bool]] = {}
    with_text: set[int] = set()
    for table in soup.find_all("table"):
        inside_history = history_cell is not None and any(p is history_cell for p in table.parents)
        if not table.find("table") and table.find("img"):
            if _text(table):
                _table(table, captions, history_cell)
                with_text.add(id(table))
        elif inside_history and _text(table):
            with_text.add(id(table))
    if history_cell is not None:
        # Tabelas só de imagens entram no fluxo: a legenda pode vir logo depois delas.
        _flow(history_cell, with_text, captions, labelled=True)
    return captions


# ------------------------------------------------------------------------- mídias
def _stem(url: str) -> str:
    name = url.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return re.sub(r"[-_]?peq$", "", name)


def same_picture(thumb: str, large: str) -> bool:
    """'x8981.jpg' -> 'x8981b.jpg' é ampliação; 'x8831.jpg' -> 'x8941b.jpg' é outra imagem."""
    a, b = _stem(thumb), _stem(large)
    return re.fullmatch(rf"{re.escape(a)}[-_]?[a-z]?", b) is not None or (
        re.fullmatch(rf"{re.escape(b)}[-_]?[a-z]?", a) is not None
    )


def is_map_url(url: str) -> bool:
    """Mapas têm pastas próprias ("ramais", "mapas", "efl_mapas") ou "mapa" no nome do arquivo."""
    return "/ramais/" in url or "mapas/" in url or "mapa" in url.rsplit("/", 1)[-1].lower()


def inventory_kind(media: Media) -> MediaKind:
    """Classe registrada no inventário. Sem indício na página, fica desconhecida.

    `Media.tipo` supõe fotografia quando nada indica o contrário; aqui a suposição não vale.
    """
    if media.tipo != MediaKind.PHOTO:
        return media.tipo
    return media.tipo if media.exibida and (media.legenda or media.capa) else MediaKind.UNKNOWN


def _kind(url: str, caption: str | None) -> MediaKind:
    if is_map_url(url):
        return MediaKind.MAP
    if urls.classify(url) == urls.DOCUMENT:
        return MediaKind.DOCUMENT
    if caption and CAPTION.match(caption) and re.match(r"\W*[\w ]+\W*Mapa", caption):
        return MediaKind.MAP
    if caption and PRESS.search(caption) and re.search(r"\d{4}\s*\)", caption):
        return MediaKind.NEWSPAPER
    return MediaKind.PHOTO


def _add(media: list[Media], new: Media) -> None:
    """A foto da capa costuma reaparecer na galeria, com legenda: vira um registro só."""
    for old in media:
        if old.url == new.url and (old.legenda is None or new.legenda in (None, old.legenda)):
            old.capa = old.capa or new.capa
            old.exibida = old.exibida or new.exibida
            old.url_miniatura = old.url_miniatura or new.url_miniatura
            old.texto_alternativo = old.texto_alternativo or new.texto_alternativo
            if old.legenda is None and new.legenda:
                old.legenda, old.creditos = new.legenda, new.creditos
                old.legenda_compartilhada, old.tipo = new.legenda_compartilhada, new.tipo
            return
    media.append(new)


def parse_media(
    soup: BeautifulSoup,
    page_url: str,
    station: Station,
    history_cell: Tag | None,
    sidebar: Tag | None,
) -> None:
    captions = _map_captions(soup, history_cell)
    media: list[Media] = []
    for image in soup.find_all("img", src=True):
        thumb = urls.normalize(image["src"], page_url)
        if thumb is None or not urls.is_internal(thumb) or "/graphics/" in thumb:
            continue
        anchor = image.find_parent("a", href=True)
        large = urls.normalize(anchor["href"], page_url) if anchor else None
        if large and urls.classify(large) not in {urls.IMAGE, urls.DOCUMENT}:
            large = None  # miniatura que leva a outra página
        suspicious = bool(large) and large != thumb and not same_picture(thumb, large)
        url = thumb if suspicious or not large else large
        cover = image.find_parent("span", class_="estacao") is not None
        aside = sidebar is not None and any(parent is sidebar for parent in image.parents)
        found = None if cover or aside else captions.get(id(image))
        caption, shared = found or (None, False)
        _add(
            media,
            Media(
                tipo=_kind(url, caption),
                url=url,
                url_miniatura=thumb if thumb != url else None,
                url_vinculada=large if suspicious else None,
                capa=cover,
                legenda=caption,
                legenda_compartilhada=shared,
                texto_alternativo=squash(image.get("alt") or image.get("title") or "") or None,
                creditos=extract_credits(caption) if caption else [],
            ),
        )
    _add_unshown_links(soup, page_url, media)
    station.midias = media

    missing = [
        m for m in media if m.exibida and not m.legenda and not m.capa and m.tipo != MediaKind.MAP
    ]
    if missing:
        station.alertas.append(f"{len(missing)} imagem(ns) sem legenda associada")
    if wrong := [m for m in media if m.url_vinculada]:
        station.alertas.append(
            f"{len(wrong)} imagem(ns) com ampliação que aponta para outro arquivo"
        )


def _add_unshown_links(soup: BeautifulSoup, page_url: str, media: list[Media]) -> None:
    """Links para imagens ou documentos sem miniatura visível: registrados, sem suposições."""
    known = {u for m in media for u in (m.url, m.url_miniatura, m.url_vinculada) if u}
    for anchor in soup.find_all("a", href=True):
        url = urls.normalize(anchor["href"], page_url)
        if url is None or url in known or not urls.is_internal(url) or anchor.find("img"):
            continue
        if urls.classify(url) in {urls.IMAGE, urls.DOCUMENT}:
            known.add(url)
            text = _text(anchor) or None
            media.append(Media(tipo=_kind(url, text), url=url, legenda=text, exibida=False))
