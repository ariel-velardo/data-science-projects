"""Processo auxiliar: acessa um site falso e morre sem aviso no meio de um download."""

import os
import sys
from pathlib import Path

import httpx

from helpers import LABEL, FakeProbe, station_html
from memoria_ferroviaria.config.settings import Settings
from memoria_ferroviaria.crawler.engine import Engine
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.storage.manager import StorageManager
from memoria_ferroviaria.utils.common import now_iso

TOTAL = 12


def respond(request: httpx.Request, log: Path, die_at: int, mode: str) -> httpx.Response:
    name = request.url.path.lstrip("/")
    if name == "robots.txt":
        return httpx.Response(404)
    with log.open("a") as handle:
        handle.write(name + "\n")
    if name == "":
        links = "".join(f'<a href="p{i}.htm">{i}</a>' for i in range(TOTAL))
        return httpx.Response(200, headers={"content-type": "text/html"}, content=links.encode())

    def station():
        page = station_html(code=f"SP-{int(name[1:-4]):04d}").encode("cp1252")
        yield page[:2000]
        if name == f"p{die_at}.htm":
            os._exit(9)
        yield page[2000:]

    def body():
        yield b"<html>" + name.encode() * 5000
        if name == f"p{die_at}.htm":
            os._exit(9)  # equivale a encerrar o processo à força: nada é finalizado
        yield b"</html>"

    if mode == "releitura":
        body = station if name.startswith("p") else body
    return httpx.Response(200, headers={"content-type": "text/html"}, content=body())


def main(base: str, die_at: int, mode: str = "coleta") -> None:
    root = Path(base)
    settings = Settings(
        _env_file=None,
        data_root=root / "hd" / "Memoria",
        expected_volume_label=LABEL,
        bulk_download_enabled=mode == "coleta",
        authorization_scope="full" if mode == "coleta" else "none",
        authorization_reference="teste" if mode == "coleta" else "",
    )
    manager = StorageManager(settings, FakeProbe(), root / "identidade.json")
    storage = manager.open() if manager.marker_path.exists() else manager.initialize()
    db = ControlDB(storage)
    transport = httpx.MockTransport(lambda r: respond(r, root / "acessos.txt", die_at, mode))
    fetcher = Fetcher(settings, transport=transport, sleep=lambda s: None)
    engine = Engine(settings, storage, db, fetcher)
    if mode == "coleta":
        engine.collect()
    elif die_at == -2:  # prepara: inventário e todas as fichas anotadas para releitura
        engine.inventory(50)
        with db.tx() as c:
            c.execute("UPDATE recursos SET verificado_em='2026-01-01T00:00:00+00:00'")
        db.mark_revisits(
            [(r[0], "teste") for r in db.query("SELECT recurso_id FROM fatos_estacao")]
        )
    else:
        engine.revisit(50, now_iso())
    db.close()


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), *sys.argv[3:])
