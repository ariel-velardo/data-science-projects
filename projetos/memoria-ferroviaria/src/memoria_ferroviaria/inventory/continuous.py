"""Inventário progressivo, em blocos com pausa. Pode parar e continuar a qualquer momento.

Ordem: índices, amostra sorteada de páginas, amostra de tamanhos de mídia, demais páginas e reforço
da amostra de mídias com o conjunto completo. As amostras vêm cedo para que a estimativa apareça
nos primeiros minutos; o restante a transforma em medida.
"""

import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.engine import INDEX_FILTER, REVISIT_WHERE, Engine, RunStats
from memoria_ferroviaria.crawler.fetcher import Budget
from memoria_ferroviaria.database.control import State
from memoria_ferroviaria.errors import ConnectionLost, ServerUnavailable
from memoria_ferroviaria.utils.common import now_iso
from memoria_ferroviaria.utils.logs import log

PAGE_SAMPLE = 120
# Papel da mídia: (amostra inicial, amostra final)
MEDIA_SAMPLE = {
    "conteudo": (60, 200),
    "miniatura": (40, 80),
    urls.DOCUMENT: (40, 80),
    urls.OTHER: (40, 40),
    "decorativa": (40, 40),
}
OFFLINE_WAITS = (120, 300, 600, 900, 1800)  # segundos entre novas tentativas sem internet
# Com a sonda de conectividade, conferir não custa nada ao site: dá para voltar mais cedo.
PROBE_WAITS = (15, 30, 60, 120, 300)
STABLE_WAIT = 10  # a internet só vale como restabelecida se responder duas vezes seguidas


@dataclass(frozen=True)
class Phase:
    title: str
    pending: Callable[[], int]
    run: Callable[[int], RunStats]
    # A fila cresce durante a etapa: o bloco não se limita ao que era conhecido no início dele.
    grows: bool = False


class ContinuousInventory:
    def __init__(
        self,
        engine: Engine,
        *,
        on_block: Callable[[str], None] = lambda title: None,
        on_wait: Callable[[float, str], None] = lambda seconds, reason: None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        phases: Callable[[], list[Phase]] | None = None,
    ) -> None:
        self.engine, self.db = engine, engine.db
        self.on_block, self.on_wait = on_block, on_wait
        self._sleep, self._clock = sleep, clock
        self.offline_seconds = 0.0
        self.stopped = ""  # por que parou antes do fim: tempo, quantidade ou usuario
        if phases:
            self.phases = phases

    # ------------------------------------------------------------------ contagens
    def _count(self, where: str, params: tuple = ()) -> int:
        return self.db.scalar(f"SELECT COUNT(*) FROM recursos WHERE {where}", params)

    def _waiting(self, extra: str = "", params: tuple = ()) -> int:
        """Pendentes, incluindo erros que ainda têm tentativas."""
        retries = self.engine.settings.retry_times
        return self._count(
            f"(estado=? OR (estado=? AND tentativas<?)) {extra}",
            (State.DISCOVERED, State.ERROR, retries, *params),
        )

    def _pages_to_sample(self) -> int:
        drawn = self._count("tipo='pagina' AND sorteado=1 AND categoria IS NOT NULL")
        return min(PAGE_SAMPLE - drawn, self._waiting("AND tipo='pagina'"))

    def _media_to_sample(self, role: str, final: bool) -> int:
        goal = MEDIA_SAMPLE[role][final]
        drawn = self._count("COALESCE(papel, tipo)=? AND sorteado=1 AND status_http>0", (role,))
        waiting = self._waiting("AND tipo<>'pagina' AND COALESCE(papel, tipo)=?", (role,))
        return min(goal - drawn, waiting)

    def phases(self) -> list[Phase]:
        def media(role: str, final: bool) -> Phase:
            names = {
                "conteudo": "fotografias",
                "miniatura": "miniaturas",
                "decorativa": "imagens de decoração",
                urls.DOCUMENT: "documentos",
                urls.OTHER: "outros arquivos",
            }
            return Phase(
                f"Tamanho de {names[role]} (amostra{' final' if final else ''})",
                lambda: self._media_to_sample(role, final),
                lambda n: self.engine.inventory(n, measure_media=True, sample=True, role=role),
            )

        return [
            Phase(
                "Índices do site",
                lambda: self._waiting(f"AND tipo='pagina' {INDEX_FILTER}"),
                lambda n: self.engine.inventory(n, only_indexes=True),
            ),
            Phase(
                "Páginas sorteadas",
                self._pages_to_sample,
                lambda n: self.engine.inventory(n, sample=True),
            ),
            *(media(role, False) for role in MEDIA_SAMPLE),
            Phase(
                "Demais páginas",
                lambda: self._waiting("AND tipo='pagina'"),
                self.engine.inventory,
            ),
            *(media(role, True) for role in MEDIA_SAMPLE),
        ]

    # ------------------------------------------------------------------- execução
    def run(
        self,
        max_seconds: float | None = None,
        *,
        budget: Budget | None = None,
        max_items: int | None = None,
    ) -> bool:
        """Devolve True se terminou; False se parou por um limite ou por Ctrl+C (`stopped`).

        Com `budget`, o prazo vale também dentro dos blocos, das pausas e das esperas.
        """
        settings = self.engine.settings
        strict = budget is not None
        if strict:
            self.engine.limit_time(budget)
        else:
            budget = Budget(max_seconds, self._clock)
        before = self.engine.total.processed
        self.engine.seed()
        offline = 0
        first = True
        with _keep_awake():
            for phase in self.phases():
                while (left := phase.pending()) > 0:
                    block = settings.inventory_limit_max
                    if not phase.grows:
                        block = min(left, block)
                    remaining = budget.left()
                    if remaining <= 0:
                        return self._stop("tempo", phase)
                    if remaining < math.inf:
                        block = min(block, math.ceil(remaining / settings.download_delay))
                    if max_items is not None:
                        block = min(block, max_items - (self.engine.total.processed - before))
                        if block <= 0:
                            return self._stop("quantidade", phase)
                    if not first:
                        pause = settings.inventory_pause_seconds
                        self._wait(min(pause, budget.left()) if strict else pause,
                                   "pausa entre blocos")  # fmt: skip
                    first = False
                    try:
                        stats = phase.run(block)
                    except ConnectionLost as exc:
                        if self.engine.fetcher.online:
                            offline += isinstance(exc, ServerUnavailable)
                            self._wait_for_network(exc, budget, offline)
                            continue
                        if offline >= len(OFFLINE_WAITS):
                            raise
                        self._wait(OFFLINE_WAITS[offline], "sem internet, nova tentativa em breve")
                        offline += 1
                        log("sem_internet", tentativa=offline, erro=str(exc))
                        continue
                    offline = 0
                    self.on_block(phase.title)
                    if stats.interrupted:
                        return self._stop("usuario", phase)
                    if stats.timed_out:
                        return self._stop("tempo", phase)
                    if stats.processed == 0:
                        break  # o que resta só pode ser repetido em outra execução
        return True

    def _stop(self, reason: str, phase: Phase) -> bool:
        self.stopped = reason
        log("etapa_pausada", motivo=reason, etapa=phase.title)
        return False

    def _wait_for_network(self, error: ConnectionLost, budget: Budget, failures: int) -> None:
        """Sem internet: espera progressiva com sonda. Site fora do ar: esperas longas.

        A espera nunca passa do prazo da sessão. Sem prazo, a queda local cansa em cerca de 1 hora.
        """
        log("sem_internet", erro=str(error), tipo=type(error).__name__)
        if isinstance(error, ServerUnavailable):
            if failures > len(OFFLINE_WAITS):
                raise error
            self._offline_wait(OFFLINE_WAITS[failures - 1], "o site não responde", budget)
            return
        waited, confirmed, attempt = 0.0, 0, 0
        while confirmed < 2 and budget.left() > 0:
            if budget.left() == math.inf and waited > sum(OFFLINE_WAITS):
                raise error
            seconds = STABLE_WAIT if confirmed else PROBE_WAITS[min(attempt, len(PROBE_WAITS) - 1)]
            waited += self._offline_wait(seconds, "sem internet neste computador", budget)
            attempt += 1
            confirmed = confirmed + 1 if self.engine.fetcher.online() else 0
        log("fim_da_espera", segundos=round(waited), internet=confirmed == 2)

    def _offline_wait(self, seconds: float, reason: str, budget: Budget) -> float:
        seconds = min(seconds, budget.left())
        self._wait(seconds, reason)
        self.offline_seconds += seconds
        return seconds

    def _wait(self, seconds: float, reason: str) -> None:
        self.on_wait(seconds, reason)
        self._sleep(seconds)


def _dated(
    title: str,
    pending: Callable[[str], int],
    run: Callable[[int, str], RunStats],
    grows: bool = False,
) -> Phase:
    """Etapa que trata cada item uma vez: o instante em que ela começa separa os já vistos."""
    started: list[str] = []  # o relógio só começa quando a etapa é usada

    def moment() -> str:
        if not started:
            started.append(now_iso())
        return started[0]

    return Phase(title, lambda: pending(moment()), lambda n: run(n, moment()), grows)


def revisit_phases(engine: Engine) -> list[Phase]:
    """Releitura das páginas anotadas e, no fim, nova tentativa para as que falharam."""

    def pending(moment: str) -> int:
        return engine.db.scalar(
            f"SELECT COUNT(*) FROM recursos WHERE {REVISIT_WHERE}",
            (moment, engine.settings.retry_times),
        )

    return [_dated(title, pending, engine.revisit) for title in ("Releitura", "Novas tentativas")]


def collect_phases(engine: Engine, update: bool = False) -> list[Phase]:
    """Coleta autorizada e, no fim, nova tentativa para o que falhou."""

    def phase(title: str, recheck: bool) -> Phase:
        return _dated(
            title,
            lambda moment: engine.collectable(moment, recheck),
            lambda n, moment: engine.collect(n, update=recheck, started_at=moment),
            grows=True,
        )

    return [phase("Coleta", update), phase("Novas tentativas", False)]


class _keep_awake:
    """Impede a suspensão automática do Windows só enquanto o inventário roda."""

    _CONTINUOUS, _SYSTEM = 0x80000000, 0x00000001

    def _set(self, flags: int) -> None:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))

    def __enter__(self) -> None:
        self._set(self._CONTINUOUS | self._SYSTEM)

    def __exit__(self, *error: object) -> None:
        self._set(self._CONTINUOUS)
