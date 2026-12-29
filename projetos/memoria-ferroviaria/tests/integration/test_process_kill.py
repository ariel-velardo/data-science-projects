"""Retomada depois de um encerramento forçado, com processos de verdade."""

import os
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(base: Path, die_at: int, *mode: str) -> int:
    paths = [str(HERE.parent), str(HERE.parents[1] / "src"), os.environ.get("PYTHONPATH", "")]
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in paths if p)}
    command = [sys.executable, str(HERE / "kill_driver.py"), str(base), str(die_at), *mode]
    return subprocess.run(
        command, env=environment, check=False, stdin=subprocess.DEVNULL
    ).returncode


def test_retomada_apos_matar_o_processo(tmp_path):
    (tmp_path / "hd").mkdir()
    root = tmp_path / "hd" / "Memoria"
    assert run(tmp_path, 4) == 9
    assert list((root / "temp").glob("*.part"))  # o download ficou pela metade
    assert run(tmp_path, 8) == 9  # morre de novo, mais adiante
    assert run(tmp_path, -1) == 0

    hits = Counter((tmp_path / "acessos.txt").read_text().split("\n")[:-1])
    assert hits["p4.htm"] == hits["p8.htm"] == 2  # só os interrompidos se repetem
    assert all(n == 1 for name, n in hits.items() if name not in {"p4.htm", "p8.htm"})
    assert not list((root / "temp").iterdir())

    conn = sqlite3.connect(root / "control/inventory/controle.sqlite3")
    states = dict(conn.execute("SELECT estado, COUNT(*) FROM recursos GROUP BY estado"))
    runs = [r[0] for r in conn.execute("SELECT situacao FROM execucoes ORDER BY id")]
    conn.close()
    assert states == {"coletado": 13}
    assert runs == ["interrompida", "interrompida", "concluida"]

    from warcio.archiveiterator import ArchiveIterator

    volume = next((root / "bronze/warc").glob("*.warc.gz"))
    with volume.open("rb") as handle:
        kinds = Counter(r.rec_type for r in ArchiveIterator(handle))
    assert kinds == {"warcinfo": 1, "response": 13, "request": 13}


def test_releitura_continua_apos_matar_o_processo(tmp_path):
    """Queda de energia: o que foi confirmado fica; só a página em leitura volta."""
    (tmp_path / "hd").mkdir()
    accesses = tmp_path / "acessos.txt"
    assert run(tmp_path, -2, "releitura") == 0
    accesses.write_text("")
    assert run(tmp_path, 4, "releitura") == 9

    def query(sql):
        conn = sqlite3.connect(tmp_path / "hd/Memoria/control/inventory/controle.sqlite3")
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    pending = "SELECT COUNT(*) FROM revisitas WHERE situacao='pendente'"
    # A página em que o processo morreu foi a última acessada; as anteriores estão confirmadas.
    done = len(set(accesses.read_text().split()) - {"p4.htm"})
    assert query(pending) == [(12 - done,)] and query("PRAGMA integrity_check") == [("ok",)]
    assert run(tmp_path, -1, "releitura") == 0
    hits = Counter(accesses.read_text().split())
    assert hits.pop("p4.htm") == 2 and set(hits.values()) == {1} and len(hits) >= 11
    assert query(pending) == [(0,)]
    assert query("SELECT COUNT(*) FROM fatos_estacao WHERE dados IS NOT NULL") == [(12,)]
    assert query("SELECT COUNT(*) FROM versoes") == [(0,)]
