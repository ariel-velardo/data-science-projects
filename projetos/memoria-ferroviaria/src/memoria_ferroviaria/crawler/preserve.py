"""Preservação na camada Bronze: .part, SHA-256, validação e finalização atômica."""

import hashlib
import os
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.errors import StorageWriteError
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso, sha256_file
from memoria_ferroviaria.validation.content import content_problem

MANIFEST = "control/manifests/bronze.jsonl"
CHECKSUMS = "control/checksums/bronze.sha256.jsonl"
_FOLDERS = {urls.PAGE: "html", urls.IMAGE: "images", urls.DOCUMENT: "documents"}
_HEAD_SIZE = 2048


class PartSink:
    """Recebe o corpo em streaming em um arquivo .part no mesmo volume do destino."""

    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self.path: Path = storage.new_part()
        self._handle: BinaryIO | None = None
        self._reset()

    def _reset(self) -> None:
        self.sha = hashlib.sha256()
        self.size = 0
        self.head = b""

    def begin(self) -> None:
        self.close()
        self._reset()
        with self.storage.guarded():
            self.storage.ensure_space()
            self._handle = self.path.open("wb")

    def write(self, chunk: bytes) -> None:
        with self.storage.guarded():
            self._handle.write(chunk)
        self.sha.update(chunk)
        self.size += len(chunk)
        if len(self.head) < _HEAD_SIZE:
            self.head = (self.head + chunk)[:_HEAD_SIZE]

    def finish(self) -> None:
        if self._handle is None:
            self.begin()
        with self.storage.guarded():
            self._handle.flush()
            os.fsync(self._handle.fileno())
        self.close()

    def close(self) -> None:
        if self._handle is not None:
            # Se o HD caiu, a gravação seguinte (ou a retomada) trata o problema.
            with suppress(OSError):
                self._handle.close()
            self._handle = None

    def discard(self) -> None:
        self.close()
        with suppress(OSError):
            self.path.unlink(missing_ok=True)


@dataclass
class Preserved:
    sha256: str
    size: int
    relative: str
    duplicate: bool
    problem: str | None = None
    when: str = ""  # o mesmo instante no manifesto e no banco


def finalize(
    storage: Storage,
    sink: PartSink,
    url: str,
    kind: str,
    origin: str,
    *,
    http: dict | None = None,
    depth: int = 0,
    requested: str | None = None,
) -> Preserved:
    """Valida o .part e o move para o destino definitivo.

    O nome é o próprio SHA-256: conteúdo igual ocupa um arquivo só e nada é sobrescrito. O manifesto
    leva o necessário para reconstruir o banco: `http`, `depth` e a URL pedida, se redirecionou.
    """
    sink.finish()
    sha, when = sink.sha.hexdigest(), now_iso()
    with storage.guarded():
        if sha256_file(sink.path) != sha:
            raise StorageWriteError(
                f"O arquivo gravado difere do recebido ({url}). Nada foi registrado."
            )
    problem = content_problem(kind, url, sink.head, sink.size)
    extension = urls.extension_of(url) or (".htm" if kind == urls.PAGE else ".bin")
    if problem:
        relative = f"quarantine/{sha[:16]}-{sink.path.stem[:8]}{extension}.invalido"
        with storage.guarded():
            sink.path.replace(storage.path(relative))
        storage.write_json(
            f"{relative}.json",
            {
                "url": url,
                "motivo": problem,
                "sha256": sha,
                "tamanho": sink.size,
                "origem": origin,
                "em": when,
                "tipo": kind,
                "profundidade": depth,
                "http": http or {},
            },
        )
        return Preserved(sha, sink.size, relative, False, problem, when)

    folder = _FOLDERS.get(kind, "documents")
    relative = f"bronze/{folder}/{sha[:2]}/{sha}{extension}"
    target = storage.path(relative)
    with storage.guarded():
        # O mesmo conteúdo pode já existir com outra extensão (.jpg e .jpeg).
        existing = next(iter(sorted(target.parent.glob(f"{sha}.*"))), None)
        duplicate = existing is not None and sha256_file(existing) == sha
        if duplicate:
            sink.path.unlink()
            relative = storage.relative(existing)
        else:
            if existing is not None:  # corrompido: vai para a quarentena, não é apagado
                corrupted = f"quarantine/{existing.name}-{sink.path.stem[:8]}.corrompido"
                existing.replace(storage.path(corrupted))
            target.parent.mkdir(parents=True, exist_ok=True)
            sink.path.replace(target)
    record = {
        "url": url,
        "sha256": sha,
        "tamanho": sink.size,
        "caminho": relative,
        "origem": origin,
        "em": when,
        "tipo": kind,
        "profundidade": depth,
        "http": http or {},
    }
    if requested and requested != url:
        record["pedida"] = requested
    storage.append_line(MANIFEST, record)
    if not duplicate:
        storage.append_line(CHECKSUMS, {"sha256": sha, "caminho": relative})
    return Preserved(sha, sink.size, relative, duplicate, when=when)
