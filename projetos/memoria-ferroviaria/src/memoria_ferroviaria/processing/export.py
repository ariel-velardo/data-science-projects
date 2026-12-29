"""Exporta uma pasta autossuficiente de uma estação, com as mídias junto."""

import json
import shutil

from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.errors import MemoriaError
from memoria_ferroviaria.processing.silver import load_stations
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import sha256_file, stamp


def export_station(storage: Storage, db: ControlDB, key: str) -> tuple[str, int, int]:
    """`key` é o código (SP-0839) ou o id interno. Devolve (pasta, mídias, mídias ausentes)."""
    matches = [
        s
        for s in load_stations(storage, db)
        if key.upper() == (s["codigo"] or "").upper() or key == s["id_interno"]
    ]
    if not matches:
        raise MemoriaError(f"Estação '{key}' não encontrada na camada Silver.")
    if len(matches) > 1:
        ids = ", ".join(s["id_interno"] for s in matches)
        raise MemoriaError(f"O código '{key}' aparece em mais de uma página. Use um id: {ids}")
    station = matches[0]
    source = storage.path(station["pasta"])
    relative = f"gold/exports/{source.name}-{stamp()}"
    target = storage.path(relative)
    copied = missing = 0
    with storage.guarded():
        (target / "midias").mkdir(parents=True)
        for file in source.iterdir():
            if file.is_file():
                shutil.copy2(file, target / file.name)
        for media in station["midias"]:
            if not media["caminho"]:
                missing += 1
                continue
            origin = storage.path(media["caminho"])
            storage.ensure_space(origin.stat().st_size)
            name = f"{media['sha256'][:12]}-{media['url'].rsplit('/', 1)[-1]}"
            shutil.copy2(origin, target / "midias" / name)
            if sha256_file(target / "midias" / name) != media["sha256"]:
                raise MemoriaError(f"A cópia de {media['url']} não confere com o SHA-256.")
            media["caminho"] = f"midias/{name}"
            copied += 1
    storage.write_text(
        f"{relative}/midias.json", json.dumps(station["midias"], ensure_ascii=False, indent=2)
    )
    return relative, copied, missing
