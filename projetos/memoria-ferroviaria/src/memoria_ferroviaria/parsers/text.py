"""Decodificação de páginas antigas e extração de texto preservando quebras."""

import re

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

_SKIP = {"script", "style", "noscript", "title"}
_BLOCKS = {"p", "div", "tr", "table", "li", "h1", "h2", "h3", "h4", "center", "blockquote"}


def decode_html(data: bytes, http_content_type: str = "") -> tuple[str, str]:
    """Devolve (texto, codificação usada).

    Páginas marcadas como iso-8859-1 são lidas como windows-1252, como fazem os navegadores.
    UTF-8 válido com caracteres acentuados tem prioridade sobre uma declaração errada.
    """
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", errors="replace"), "utf-8"
    try:
        text = data.decode("utf-8")
        if not text.isascii():
            return text, "utf-8"
    except UnicodeDecodeError:
        pass
    declared = re.search(r"charset=[\"']?([\w-]+)", http_content_type, re.I) or re.search(
        r"charset=[\"']?([\w-]+)", data[:4096].decode("ascii", errors="ignore"), re.I
    )
    name = declared.group(1).lower() if declared else "windows-1252"
    if name in {"iso-8859-1", "latin1", "latin-1", "us-ascii", "ascii", "utf-8", "utf8"}:
        name = "windows-1252"
    try:
        return data.decode(name), name
    except LookupError:
        name = "windows-1252"
    except UnicodeDecodeError:
        pass
    # Bytes sem definição em windows-1252 são mantidos como caracteres de controle do latin-1.
    chars = []
    for i in range(len(data)):
        byte = data[i : i + 1]
        try:
            chars.append(byte.decode("windows-1252"))
        except UnicodeDecodeError:
            chars.append(byte.decode("latin-1"))
    return "".join(chars), "windows-1252 (com bytes inválidos)"


def make_soup(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "lxml")


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def block_text(node: Tag, skip: tuple[str, ...] = ()) -> str:
    """Texto com quebras de linha onde a página as exibe (br, parágrafos, linhas de tabela)."""
    out: list[str] = []

    def visit(element: Tag) -> None:
        for child in element.children:
            if isinstance(child, NavigableString):
                if not isinstance(child, PreformattedString):
                    out.append(re.sub(r"\s+", " ", child))
            elif child.name == "br":
                out.append("\n")
            elif child.name in _SKIP or child.name in skip:
                continue
            else:
                block = child.name in _BLOCKS
                out.append("\n" if block else "")
                visit(child)
                out.append("\n" if block else " " if child.name == "td" else "")

    visit(node)
    lines = [squash(line) for line in "".join(out).split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def block_lines(node: Tag, skip: tuple[str, ...] = ()) -> list[str]:
    return [line for line in block_text(node, skip).split("\n") if line]
