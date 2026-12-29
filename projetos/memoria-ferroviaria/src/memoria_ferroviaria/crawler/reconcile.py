"""Depois de uma interrupção, confere se arquivos, banco e WARC contam a mesma história.

Ordem de gravação de um recurso: arquivo na Bronze, manifesto, WARC e, por último, banco. O banco
nunca cita o que não foi gravado; uma queda deixa no máximo uma captura sem registro, que é refeita.
"""

import json
from dataclasses import dataclass, field

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.engine import Engine, RunStats
from memoria_ferroviaria.crawler.preserve import MANIFEST
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.errors import DatabaseOutdated
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import sha256_file, stamp
from memoria_ferroviaria.utils.logs import log

RECENT = 300  # arquivos conferidos no início de cada sessão; `reconciliar` confere todos
_TAIL = 256 * 1024


@dataclass
class Reconciliation:
    parciais: int = 0
    devolvidos: int = 0
    sobra_warc: int = 0
    conferidos: int = 0
    corrompidos: list[str] = field(default_factory=list)
    restaurados: list[str] = field(default_factory=list)
    a_baixar_de_novo: list[str] = field(default_factory=list)
    paginas_relidas: int = 0

    def rows(self) -> list[tuple[str, object]]:
        return [
            ("Arquivos parciais descartados", self.parciais),
            ("Recursos devolvidos à fila", self.devolvidos),
            ("Bytes de captura incompleta retirados do WARC", self.sobra_warc),
            ("Arquivos conferidos por SHA-256", self.conferidos),
            ("Corrompidos, movidos para a quarentena", len(self.corrompidos)),
            ("Restaurados a partir do WARC", len(self.restaurados)),
            ("Devolvidos à fila por falta do arquivo", len(self.a_baixar_de_novo)),
            ("Páginas relidas da Bronze, sem o site", self.paginas_relidas),
        ]


def reconcile(engine: Engine, *, full: bool = False) -> Reconciliation:
    """Corrige o que uma queda deixou pela metade. Não acessa o site e não apaga originais."""
    ensure_current(engine)
    result = Reconciliation()
    result.parciais, result.devolvidos = engine.recover()
    result.sobra_warc = engine.recorder.repair()
    _check_files(engine, -1 if full else RECENT, result)
    result.paginas_relidas = _read_missed_pages(engine)
    log("reconciliacao", **{k: v for k, v in vars(result).items() if v})
    return result


def ensure_current(engine: Engine) -> None:
    """Recusa um banco mais antigo que os arquivos, como um backup restaurado.

    Sem isso, a sobra do WARC, que nesse caso são capturas válidas, seria cortada.
    """
    captures = engine.recorder.unknown_captures()
    tail = _unregistered_tail(engine.storage, engine.db)
    if captures > 1 or tail > 1:
        raise DatabaseOutdated(
            f"O banco de controle é mais antigo que o acervo: {captures} capturas do WARC e {tail} "
            "arquivos do manifesto não estão nele. Nada foi alterado. Recupere os registros com "
            "rebuild-db --base <backup> e ative o resultado com restore-db. Veja docs/RECOVERY.md."
        )


def _unregistered_tail(storage: Storage, db: ControlDB) -> int:
    """Quantas URLs seguidas, no fim do manifesto, o banco não conhece."""
    path = storage.path(MANIFEST)
    if not path.exists():
        return 0
    with storage.guarded(), path.open("rb") as handle:
        size = path.stat().st_size
        handle.seek(max(0, size - _TAIL))
        lines = handle.read().splitlines()[1 if size > _TAIL else 0 :]
    missing: set[str] = set()
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue  # linha cortada por uma queda
        if db.scalar(
            "SELECT 1 FROM versoes v JOIN recursos r ON r.id=v.recurso_id "
            "WHERE r.url=? AND v.sha256=?",
            (record["url"], record["sha256"]),
        ):
            break
        missing.add(record["url"])
    return len(missing)


def _check_files(engine: Engine, limit: int, result: Reconciliation) -> None:
    storage, db = engine.storage, engine.db
    for row in db.query(
        "SELECT caminho, sha256, MAX(id) AS ultimo FROM versoes WHERE atual=1 "
        "GROUP BY caminho, sha256 ORDER BY ultimo DESC LIMIT ?",
        (limit,),
    ):
        path = storage.path(row["caminho"])
        storage.ensure_alive()
        with storage.guarded():
            exists = path.exists()
            result.conferidos += 1
            if exists and sha256_file(path) == row["sha256"]:
                continue
            if exists:
                path.replace(storage.path(f"quarantine/{path.name}-{stamp()}.corrompido"))
                result.corrompidos.append(row["caminho"])
        part = engine.recorder.body_part(row["sha256"])
        if part is not None:
            with storage.guarded():
                path.parent.mkdir(parents=True, exist_ok=True)
                part.replace(path)
            result.restaurados.append(row["caminho"])
            continue
        with db.tx() as c:
            c.execute(
                "UPDATE recursos SET estado=?, tentativas=0, etag=NULL, modificado_em=NULL, "
                "ultimo_erro='arquivo perdido ou corrompido' WHERE id IN "
                "(SELECT recurso_id FROM versoes WHERE atual=1 AND caminho=?)",
                (State.DISCOVERED, row["caminho"]),
            )
            c.execute("UPDATE versoes SET atual=0 WHERE caminho=?", (row["caminho"],))
        result.a_baixar_de_novo.append(row["caminho"])


def _read_missed_pages(engine: Engine) -> int:
    """A queda pode ter vindo depois de preservar a página e antes de registrar os links dela."""
    pages = engine.db.query(
        "SELECT v.recurso_id, v.caminho, r.url, r.profundidade, r.content_type FROM versoes v "
        "JOIN recursos r ON r.id=v.recurso_id WHERE v.atual=1 AND r.tipo=? AND r.estado=? "
        "AND COALESCE(r.sha256_lido, '')<>v.sha256 ORDER BY v.id",
        (urls.PAGE, State.COLLECTED),
    )
    stats = RunStats()
    for page in pages:
        engine.discover_from_bronze(page, stats)
    return len(pages)
