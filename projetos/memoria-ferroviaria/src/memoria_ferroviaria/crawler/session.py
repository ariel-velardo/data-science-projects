"""Sessão de coleta: começa conferindo o acervo, respeita os limites e termina em estado limpo."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from memoria_ferroviaria.crawler.engine import Engine, RunStats
from memoria_ferroviaria.crawler.fetcher import Budget
from memoria_ferroviaria.crawler.reconcile import Reconciliation, reconcile
from memoria_ferroviaria.database.control import State
from memoria_ferroviaria.errors import MemoriaError
from memoria_ferroviaria.inventory.continuous import ContinuousInventory, collect_phases
from memoria_ferroviaria.inventory.progress import write_progress
from memoria_ferroviaria.utils.common import now_iso
from memoria_ferroviaria.utils.logs import log

SAVE_EVERY = 10  # recursos entre as gravações do andamento
_REASONS = {
    "tempo": ("pausada", "limite de tempo"),
    "quantidade": ("pausada", "limite de quantidade"),
    "usuario": ("interrompida", "interrompida pelo usuário"),
}


@dataclass
class SessionResult:
    situacao: str
    detalhe: str
    stats: RunStats
    reconciliacao: Reconciliation
    volume_fechado: str | None = None

    @property
    def finished(self) -> bool:
        return self.situacao == "concluida"


def collect_session(
    engine: Engine,
    *,
    command: str = "collect",
    seconds: float | None = None,
    limit: int | None = None,
    update: bool = False,
    on_block: Callable[[str], None] = lambda title: None,
    on_wait: Callable[[float, str], None] = lambda seconds, reason: None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> SessionResult:
    """Coleta até acabar a fila, o tempo ou a quantidade: o que vier primeiro.

    O tempo inclui a conferência inicial, as pausas e os períodos sem internet. Quem já começou
    a ser baixado termina; nada novo começa.
    """
    engine.settings.require_bulk()
    db, started = engine.db, clock()
    budget = Budget(seconds, clock)
    engine.limit_time(budget)
    checked = reconcile(engine)
    session_id = db.start_session(command, seconds, limit)
    write_progress(engine.storage, db, engine.settings, running=True)
    log("sessao_iniciada", sessao=session_id, segundos=seconds, limite=limit)
    show = engine.on_progress

    def save(stats: RunStats | None = None, **fields: object) -> None:
        def total(name: str) -> int:
            return getattr(engine.total, name) + (getattr(stats, name) if stats else 0)

        db.update_session(
            session_id,
            recursos=total("processed"),
            preservados=total("collected"),
            erros=total("errors"),
            bytes=total("bytes"),
            segundos=round(clock() - started, 1),
            segundos_offline=round(runner.offline_seconds, 1),
            **fields,
        )

    def progress(url: str, stats: RunStats) -> None:
        if stats.processed % SAVE_EVERY == 0:
            save(stats)
        show(url, stats)

    def block(title: str) -> None:
        save()
        write_progress(engine.storage, db, engine.settings, running=True)
        on_block(title)

    def wait(wait_seconds: float, reason: str) -> None:
        save()
        on_wait(wait_seconds, reason)

    runner = ContinuousInventory(
        engine,
        on_block=block,
        on_wait=wait,
        sleep=sleep,
        clock=clock,
        phases=lambda: collect_phases(engine, update),
    )
    engine.on_progress = progress
    situation, detail, volume = "falhou", "", None
    try:
        finished = runner.run(budget=budget, max_items=limit)
        situation, detail = _REASONS[runner.stopped] if runner.stopped else ("concluida", "")
        left = engine.db.scalar("SELECT COUNT(*) FROM recursos WHERE estado=?", (State.ERROR,))
        if finished and left:
            detail = f"{left} recursos com erro: veja pendencias"
    except KeyboardInterrupt:  # durante uma pausa ou espera
        situation, detail = _REASONS["usuario"]
    except Exception as exc:
        detail = str(exc) or type(exc).__name__
        raise
    finally:
        engine.on_progress = show
        try:
            save(situacao=situation, detalhe=detail, fim=now_iso())
            volume = _seal(engine)
            write_progress(engine.storage, db, engine.settings, running=False)
        except MemoriaError as exc:
            if situation != "falhou":
                raise
            # Com o HD fora do ar, a próxima sessão fecha este registro.
            log("encerramento_incompleto", erro=str(exc))
        log("sessao_encerrada", sessao=session_id, situacao=situation, detalhe=detail)
    return SessionResult(situation, detail, engine.total, checked, volume)


def _seal(engine: Engine) -> str | None:
    """Fecha o volume WARC da sessão, com SHA-256, e refaz o índice de navegação."""
    engine.recorder.repair()
    volume = engine.recorder.close_volume() if engine.recorder.has_captures() else None
    engine.recorder.write_index()
    return volume
