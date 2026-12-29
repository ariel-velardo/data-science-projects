"""Normalização, escopo e classificação de URLs."""

import re
from pathlib import PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from memoria_ferroviaria.config.settings import SITE_ALIASES, SITE_HOST

PAGE = "pagina"
IMAGE = "imagem"
DOCUMENT = "documento"
OTHER = "outro"

_EXTENSIONS = {
    PAGE: {"", ".htm", ".html", ".shtml", ".php", ".asp"},
    IMAGE: {".jpg", ".jpeg", ".jpe", ".jfif", ".gif", ".png", ".bmp", ".tif", ".tiff", ".webp"},
    DOCUMENT: {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".txt", ".rtf", ".zip", ".kml"},
}
_MAX_URL = 1000
_MAX_SEGMENTS = 12


def is_internal(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in SITE_ALIASES


def normalize(href: str, base: str) -> str | None:
    """Resolve o link e devolve a forma canônica, ou None se não for navegável.

    No domínio do projeto, http/https e com/sem www viram uma única URL. O caminho mantém
    maiúsculas e minúsculas, porque o servidor as diferencia.
    """
    href = re.sub(r"[\t\r\n]", "", href).strip()
    if not href or href.startswith("#"):
        return None
    scheme = re.match(r"([a-zA-Z][a-zA-Z0-9+.-]*):", href)
    if scheme and scheme.group(1).lower() not in {"http", "https"}:
        return None
    try:
        parts = urlsplit(urljoin(base, href.replace("\\", "/")))
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if not host or parts.scheme not in {"http", "https"}:
        return None
    path = (
        quote(
            unquote(parts.path, errors="surrogateescape"),
            safe="/~!$&'()*+,;=:@-._",
            errors="surrogateescape",
        )
        or "/"
    )
    if host in SITE_ALIASES:
        scheme_out, netloc = "https", SITE_HOST
    else:
        scheme_out = parts.scheme
        default = {"http": 80, "https": 443}[parts.scheme]
        netloc = host if port in (None, default) else f"{host}:{port}"
    return urlunsplit((scheme_out, netloc, path, parts.query, ""))


def is_trap(url: str) -> bool:
    """Caminhos que crescem sem fim por causa de links relativos quebrados."""
    segments = [s for s in urlsplit(url).path.split("/") if s]
    repeated = any(segments.count(s) > 2 for s in set(segments))
    return len(url) > _MAX_URL or len(segments) > _MAX_SEGMENTS or repeated


def classify(url: str) -> str:
    extension = PurePosixPath(unquote(urlsplit(url).path)).suffix.lower()
    return next((kind for kind, exts in _EXTENSIONS.items() if extension in exts), OTHER)


def image_role(url: str) -> str:
    """'decorativa', 'miniatura' ou 'conteudo', pelas pastas e sufixos usados no site."""
    path = urlsplit(url).path.lower()
    if "/graphics/" in path:
        return "decorativa"
    if "/fotospeq/" in path or re.search(r"[-_]peq\.\w+$", path):
        return "miniatura"
    return "conteudo"


def extension_of(url: str) -> str:
    suffix = PurePosixPath(unquote(urlsplit(url).path)).suffix.lower()
    return suffix if re.fullmatch(r"\.[a-z0-9]{1,5}", suffix) else ""
