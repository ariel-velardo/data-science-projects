"""Condições para começar a coleta autorizada. Só constata: não muda configuração nenhuma."""

import json
from datetime import UTC, datetime

from memoria_ferroviaria import __version__
from memoria_ferroviaria.config.settings import Settings, WarcMode
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import human_size

REPORT = "control/reports/prontidao_preservacao.md"
SIMULATIONS = "control/reports"
OK, WARN, MISSING = "ok", "aviso", "falta"


def _last_simulation(storage: Storage) -> tuple[str, str]:
    found = sorted(storage.path(SIMULATIONS).glob("simulacao-*.json"))
    if not found:
        return MISSING, "nenhuma: execute simular"
    try:
        data = json.loads(found[-1].read_text("utf-8"))
    except ValueError:
        return WARN, f"{found[-1].name} está ilegível"
    if not data["aprovada"]:
        return MISSING, f"reprovada em {data['gerado_em']}"
    if data["versao"] != __version__:
        return WARN, f"aprovada na versão {data['versao']}; repita na {__version__}"
    return OK, f"aprovada em {data['gerado_em']}, {data['verificacoes']} verificações"


def _last_backup(storage: Storage) -> tuple[str, str]:
    found = [
        p
        for p in storage.path("control/backups").glob("*.sqlite3")
        if p.with_name(p.name + ".sha256").exists()
    ]
    if not found:
        return MISSING, "nenhum backup conferido: execute backup-db"
    newest = max(found, key=lambda p: p.stat().st_mtime)
    age = datetime.now(UTC) - datetime.fromtimestamp(newest.stat().st_mtime, UTC)
    return (OK if age.days < 7 else WARN), f"{newest.name}, há {age.days} dias"


def readiness(storage: Storage, db: ControlDB, settings: Settings) -> list[tuple[str, str, str]]:
    """(condição, situação, detalhe). A última linha é sempre a autorização."""
    waiting = db.scalar(
        "SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND estado=?", (State.DISCOVERED,)
    )
    read = db.scalar("SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND categoria NOT NULL")
    problems = db.integrity_problems()
    warc = settings.warc_mode
    blockers = settings.bulk_blockers()
    return [
        ("HD externo", OK, f"{storage.root}, {human_size(storage.free_bytes())} livres"),
        ("Banco de controle", MISSING if problems else OK, problems[0] if problems else "íntegro"),
        ("Inventário", OK if read and not waiting else MISSING,
         f"{read} páginas lidas, {waiting} por ler"),
        ("WARC", OK if warc is WarcMode.FULL else WARN, f"modo {warc}"),
        ("Backup do banco", *_last_backup(storage)),
        ("Simulação de ponta a ponta", *_last_simulation(storage)),
        ("Autorização do responsável pelo site", MISSING if blockers else OK,
         "; ".join(blockers) or settings.authorization_reference),
    ]  # fmt: skip
