"""Verifica se o conteúdo recebido é o que a URL prometia."""

from memoria_ferroviaria.crawler.urls import DOCUMENT, IMAGE, PAGE

_IMAGE_SIGNATURES = (
    b"\xff\xd8\xff",
    b"\x89PNG\r\n\x1a\n",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"II*\x00",
    b"MM\x00*",
)


def looks_like_html(head: bytes) -> bool:
    start = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return start.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<!--", b"<title"))


def is_image(head: bytes) -> bool:
    return head.startswith(_IMAGE_SIGNATURES) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")


def content_problem(kind: str, url: str, head: bytes, size: int) -> str | None:
    """Motivo para quarentena, ou None se o conteúdo é plausível."""
    if size == 0:
        return "arquivo vazio"
    if kind == IMAGE and not is_image(head):
        return (
            "HTML recebido no lugar de imagem"
            if looks_like_html(head)
            else ("conteúdo não corresponde a uma imagem conhecida")
        )
    if kind == DOCUMENT:
        if looks_like_html(head):
            return "HTML recebido no lugar de documento"
        if url.lower().endswith(".pdf") and b"%PDF" not in head[:1024]:
            return "conteúdo não corresponde a um PDF"
    if kind == PAGE and (is_image(head) or b"\x00" in head[:512]):
        return "conteúdo binário recebido no lugar de página"
    return None
