"""Panorama para o menu e para o acompanhamento de uma coleta longa. Só valores medidos."""

import json

from memoria_ferroviaria import __version__
from memoria_ferroviaria.config.settings import Settings
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.inventory.estimate import MIN_SAMPLE
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso

PROGRESS = "control/reports/progresso_preservacao.json"


def pace(db: ControlDB, settings: Settings) -> tuple[float | None, str]:
    """Segundos por recurso e de onde veio a medida."""
    sessions = db.query(
        "SELECT SUM(recursos) AS n, SUM(segundos - segundos_offline) AS s FROM sessoes"
    )[0]
    if (sessions["n"] or 0) >= MIN_SAMPLE:
        return sessions["s"] / sessions["n"], "ritmo medido nas sessões de coleta"
    blocks = db.query(
        "SELECT SUM(recursos) AS n, SUM(segundos) AS s FROM execucoes "
        "WHERE comando='inventory' AND recursos>=100"
    )[0]
    if not blocks["n"]:
        return None, "sem medida de ritmo"
    pause = settings.inventory_pause_seconds / settings.inventory_limit_max
    return blocks["s"] / blocks["n"] + pause, "ritmo do inventário: ainda não há coleta medida"


def overview(storage: Storage, db: ControlDB, settings: Settings) -> dict:
    states = dict(db.query("SELECT estado, COUNT(*) FROM recursos GROUP BY estado"))
    pages = db.query(
        "SELECT COUNT(*) AS n, COUNT(categoria) AS lidas FROM recursos WHERE tipo=? "
        "AND estado NOT IN (?,?,?,?,?)",
        (urls.PAGE, State.EXTERNAL, State.IGNORED, State.MISSING, State.REDIRECTED, State.BLOCKED),
    )[0]
    collected = states.get(State.COLLECTED, 0)
    waiting = sum(
        states.get(s, 0) for s in (State.DISCOVERED, State.INVENTORIED, State.IN_PROGRESS)
    )
    errors, quarantined = states.get(State.ERROR, 0), states.get(State.QUARANTINED, 0)
    total = collected + waiting + errors + quarantined
    files = db.query(
        "SELECT COUNT(*) AS n, COALESCE(SUM(tamanho), 0) AS b FROM "
        "(SELECT DISTINCT caminho, tamanho FROM versoes)"
    )[0]
    sessions = db.query("SELECT COUNT(*) AS n, COALESCE(SUM(segundos), 0) AS s FROM sessoes")[0]
    last = db.query(
        "SELECT comando, inicio, fim, situacao, recursos, detalhe FROM sessoes "
        "ORDER BY id DESC LIMIT 1"
    ) or db.query(
        "SELECT comando, inicio, fim, situacao, recursos, detalhe FROM execucoes "
        "ORDER BY id DESC LIMIT 1"
    )
    seconds, basis = pace(db, settings)
    blockers = settings.bulk_blockers()
    return {
        "gerado_em": now_iso(),
        "versao": __version__,
        "hd_conectado": True,
        "em_execucao": False,
        "mensagem": "",
        "pasta": str(storage.root),
        "bytes_livres": storage.free_bytes(),
        "bytes_total": storage.manager.probe.total_bytes(storage.root),
        "coleta_liberada": not blockers,
        "bloqueios": blockers,
        "paginas_lidas": pages["lidas"],
        "paginas_total": pages["n"],
        "preservados": collected,
        "preservaveis": total,
        "arquivos": files["n"],
        "bytes_arquivos": files["b"],
        "pendentes": waiting,
        "erros": errors,
        "quarentena": quarantined,
        "inexistentes": states.get(State.MISSING, 0),
        "paginas_a_processar": db.scalar(
            "SELECT COUNT(*) FROM versoes v JOIN recursos r ON r.id=v.recurso_id "
            "LEFT JOIN processados p ON p.recurso_id=r.id WHERE v.atual=1 AND r.tipo='pagina' "
            "AND (p.sha256 IS NULL OR p.sha256<>v.sha256)"
        ),
        "sessoes": sessions["n"],
        "segundos_acumulados": sessions["s"],
        "segundos_restantes": waiting * seconds if seconds is not None else None,
        "base_do_restante": basis,
        "ultima_sessao": dict(last[0]) if last else None,
    }


def write_progress(storage: Storage, db: ControlDB, settings: Settings, running: bool) -> dict:
    """Último andamento conhecido: é o que o menu mostra enquanto uma coleta está rodando."""
    data = {**overview(storage, db, settings), "em_execucao": running}
    storage.write_json(PROGRESS, data)
    return data


def read_progress(root_path) -> dict | None:
    """Lê o último andamento sem usar o banco, que está ocupado por outra execução."""
    try:
        return json.loads(root_path.joinpath(*PROGRESS.split("/")).read_text("utf-8"))
    except (OSError, ValueError):
        return None
