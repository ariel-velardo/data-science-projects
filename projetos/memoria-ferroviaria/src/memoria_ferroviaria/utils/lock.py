"""Trava de execução única. O sistema operacional a libera se o processo morrer."""

import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from memoria_ferroviaria.errors import AlreadyRunning


@contextmanager
def single_instance(lock_path: Path) -> Iterator[None]:
    handle = lock_path.open("a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AlreadyRunning(
                "Já existe uma execução usando este armazenamento. Aguarde ou encerre a outra."
            ) from exc
        yield
    finally:
        # Fechar o arquivo libera a trava; se o HD caiu, o erro real já está a caminho.
        with suppress(OSError):
            handle.close()
