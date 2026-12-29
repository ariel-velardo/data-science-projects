"""Auditoria do acervo: confere arquivos, banco de controle e camadas derivadas."""

import json
import sqlite3
from dataclasses import dataclass, field

from memoria_ferroviaria.crawler.warc import WarcRecorder
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.processing.gold import GOLD_DB
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import sha256_file


@dataclass
class IntegrityReport:
    files_checked: int = 0
    bytes_checked: int = 0
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _jpeg_complete(path) -> bool:
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - 4096))
        return b"\xff\xd9" in handle.read()


def validate_archive(storage: Storage, db: ControlDB) -> IntegrityReport:
    """Somente leitura: aponta problemas, mas não apaga nem corrige nada."""
    report = IntegrityReport()
    report.problems += [f"banco de controle: {p}" for p in db.integrity_problems()]

    known = set()
    for row in db.query("SELECT DISTINCT caminho, sha256, tamanho FROM versoes ORDER BY caminho"):
        known.add(row["caminho"])
        path = storage.path(row["caminho"])
        storage.ensure_alive()
        with storage.guarded():
            if not path.exists():
                report.problems.append(f"arquivo ausente: {row['caminho']}")
                continue
            size = path.stat().st_size
            if size != row["tamanho"] or sha256_file(path) != row["sha256"]:
                report.problems.append(f"SHA-256 não confere: {row['caminho']}")
            elif path.suffix in {".jpg", ".jpeg"} and not _jpeg_complete(path):
                report.notes.append(f"JPEG sem marca de fim, talvez truncado: {row['caminho']}")
        report.files_checked += 1
        report.bytes_checked += size

    for path in storage.path("bronze").rglob("*"):
        if "warc" in path.relative_to(storage.path("bronze")).parts[:1]:
            continue
        if path.is_file() and storage.relative(path) not in known:
            report.notes.append(f"arquivo sem registro no banco: {storage.relative(path)}")

    report.problems += WarcRecorder(storage.manager.settings, storage, db).problems()
    for row in db.query(
        "SELECT sha256, COUNT(*) AS n FROM versoes v JOIN recursos r ON r.id=v.recurso_id "
        "WHERE r.tipo='pagina' AND v.atual=1 GROUP BY sha256 HAVING n>3"
    ):
        report.notes.append(
            f"{row['n']} páginas com conteúdo idêntico ({row['sha256'][:12]}): pode ser um aviso "
            "do servidor no lugar das páginas"
        )

    for row in db.query("SELECT pasta FROM processados WHERE pasta IS NOT NULL"):
        names = ["metadados.json", "midias.json"]
        if row["pasta"].startswith("silver/stations/"):
            names.append("creditos.json")
        for name in names:
            try:
                json.loads(storage.path(f"{row['pasta']}/{name}").read_text("utf-8"))
            except FileNotFoundError:
                report.problems.append(f"arquivo ausente: {row['pasta']}/{name}")
            except ValueError:
                report.problems.append(f"JSON inválido: {row['pasta']}/{name}")

    gold = storage.path(GOLD_DB)
    if gold.exists():
        conn = sqlite3.connect(gold)
        try:
            conn.execute("PRAGMA temp_store=MEMORY")
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                report.problems.append("banco Gold corrompido: execute process --force")
            count = conn.execute("SELECT COUNT(*) FROM estacoes").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            report.problems.append(f"banco Gold ilegível: {exc}")
        else:
            silver = db.scalar(
                "SELECT COUNT(*) FROM processados WHERE categoria='estacao' AND pasta IS NOT NULL"
            )
            if count != silver:
                report.notes.append(
                    f"Gold desatualizado ({count} estações; Silver tem {silver}): execute process"
                )
        finally:
            conn.close()
    return report
