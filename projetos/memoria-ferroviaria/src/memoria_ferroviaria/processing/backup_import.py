"""Importa uma cópia do site entregue pelo responsável, sem acessar a internet."""

import os
from pathlib import Path
from urllib.parse import quote

from memoria_ferroviaria.config.settings import START_URL
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.engine import Engine, RunStats
from memoria_ferroviaria.crawler.preserve import PartSink, finalize
from memoria_ferroviaria.database.control import State
from memoria_ferroviaria.errors import MemoriaError
from memoria_ferroviaria.utils.common import now_iso
from memoria_ferroviaria.utils.logs import log


def import_backup(engine: Engine, folder: Path, reference: str, base_url: str = START_URL):
    """A pasta de origem é apenas lida. `reference` documenta quem autorizou e quando."""
    if not folder.is_dir():
        raise MemoriaError(f"Pasta de backup não encontrada: {folder}")
    if not reference.strip():
        raise MemoriaError("Informe a referência da autorização em --autorizacao.")
    if not urls.is_internal(base_url):
        raise MemoriaError(f"A URL-base precisa pertencer ao site do projeto: {base_url}")
    source_root = Path(os.path.realpath(folder))
    if Path(os.path.realpath(engine.storage.root)).is_relative_to(source_root):
        raise MemoriaError("A pasta de backup não pode conter o próprio armazenamento.")

    files = sorted(p for p in source_root.rglob("*") if p.is_file() and not p.is_symlink())
    queue = iter(files)
    total = len(files)

    def next_items() -> list:
        path = next(queue, None)
        return [{"path": path, "url": str(path)}] if path else []

    def handle(item, stats: RunStats) -> None:
        path: Path = item["path"]
        relative = path.relative_to(source_root).as_posix()
        url = urls.normalize(quote(relative), base_url)
        sink = PartSink(engine.storage)
        try:
            sink.begin()
            with path.open("rb") as handle_in:
                while chunk := handle_in.read(1024 * 1024):
                    sink.write(chunk)
            kind = urls.classify(url)
            http = {"autorizacao": reference, "arquivo": relative}
            saved = finalize(engine.storage, sink, url, kind, "backup", http=http)
        finally:
            sink.discard()
        resource_id = engine.db.add_resource(url, kind)
        fields = {"verificado_em": now_iso(), "tamanho_informado": saved.size}
        if saved.problem:
            engine.db.update_resource(
                resource_id, estado=State.QUARANTINED, ultimo_erro=saved.problem, **fields
            )
            stats.quarantined += 1
            return
        engine._register(
            resource_id,
            saved,
            "backup",
            http,
            fields,
            stats,
        )
        if kind == urls.PAGE:
            data = engine.storage.path(saved.relative).read_bytes()
            engine._discover(resource_id, url, 0, data, "", stats)

    log("importacao_de_backup", arquivos=total, autorizacao=reference)
    return engine._run("import-backup", next_items, handle, None)
