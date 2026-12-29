"""Navegação offline: percorre o acervo só com o índice CDXJ e os volumes WARC, sem o banco."""

import hashlib
import json
from dataclasses import dataclass, field

from warcio.archiveiterator import ArchiveIterator

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.links import extract_links
from memoria_ferroviaria.crawler.warc import FOLDER, INDEX, warc_digest
from memoria_ferroviaria.parsers.text import decode_html, make_soup
from memoria_ferroviaria.storage.manager import Storage


@dataclass
class Replay:
    capturas: int = 0
    paginas: int = 0
    vinculos: int = 0
    fora_do_acervo: list[str] = field(default_factory=list)  # links sem captura: "não arquivado"
    problemas: list[str] = field(default_factory=list)


def _record(storage: Storage, entry: dict) -> tuple[bytes, str]:
    with storage.path(f"{FOLDER}/{entry['filename']}").open("rb") as source:
        source.seek(int(entry["offset"]))
        record = next(iter(ArchiveIterator(source)))
        mime = record.http_headers.get_header("Content-Type") or ""
        return record.raw_stream.read(), mime


def check_replay(storage: Storage) -> Replay:
    """Abre cada captura como faria um navegador de acervos e segue os links das páginas."""
    result = Replay()
    path = storage.path(INDEX)
    lines = path.read_text("utf-8").splitlines() if path.exists() else []
    entries = [json.loads(line.split(" ", 2)[2]) for line in lines]
    captured = {e["url"] for e in entries}
    originals = {e["digest"]: e for e in entries if e["mime"] != "warc/revisit"}
    pages: list[tuple[str, bytes, str]] = []
    for entry in entries:
        result.capturas += 1
        if entry["digest"] == "-":
            continue  # redirecionamento ou página inexistente: não tem conteúdo
        source = originals.get(entry["digest"])
        if source is None:
            result.problemas.append(f"sem a captura original: {entry['url']}")
            continue
        try:
            data, mime = _record(storage, source)
        except Exception as exc:  # um registro ilegível é um achado, não um motivo para parar
            result.problemas.append(f"ilegível: {entry['url']} ({exc})")
            continue
        if warc_digest(hashlib.sha256(data).hexdigest()) != entry["digest"]:
            result.problemas.append(f"conteúdo divergente: {entry['url']}")
        elif urls.classify(entry["url"]) == urls.PAGE:
            pages.append((entry["url"], data, mime))
    missing = set()
    for url, data, mime in pages:
        result.paginas += 1
        for link in extract_links(make_soup(decode_html(data, mime)[0]), url):
            if link.external or link.ignored:
                continue
            result.vinculos += 1
            if link.url not in captured:
                missing.add(link.url)
    result.fora_do_acervo = sorted(missing)
    return result
