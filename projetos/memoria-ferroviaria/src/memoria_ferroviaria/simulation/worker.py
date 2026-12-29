"""Uma sessão de coleta simulada, em processo próprio: assim pode ser morta de verdade.

O transporte só fala com o servidor local. Não há como esta sessão alcançar o site real.
"""

import json
import os
import sys
from pathlib import Path

import httpx

from memoria_ferroviaria.config.settings import SITE_HOST, AuthorizationScope, Settings
from memoria_ferroviaria.crawler.engine import Engine
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.crawler.session import collect_session
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.errors import MemoriaError
from memoria_ferroviaria.storage.manager import StorageManager
from memoria_ferroviaria.storage.volumes import VolumeProbe
from memoria_ferroviaria.utils.lock import single_instance

KILLED = 9


class VirtualClock:
    """As esperas de 3 s passam sem demora, mas contam no relógio da sessão."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Interrupted(httpx.SyncByteStream):
    """Entrega o começo do corpo e encerra o processo, como uma queda de energia."""

    def __init__(self, stream: httpx.SyncByteStream) -> None:
        self._stream = stream

    def __iter__(self):
        for chunk in self._stream:
            yield chunk[: len(chunk) // 2]
            os._exit(KILLED)


class LocalTransport(httpx.BaseTransport):
    def __init__(self, port: int, clock: VirtualClock, plan: dict) -> None:
        self._inner = httpx.HTTPTransport()
        self._port, self._clock = port, clock
        self._offline = plan.get("sem_internet") or (0, 0)
        self._die_at = plan.get("morrer_no_acesso")
        self.moments: list[float] = []

    def online(self) -> bool:
        return not self._offline[0] <= self._clock.now < self._offline[1]

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != SITE_HOST:
            raise RuntimeError(f"acesso fora da simulação: {request.url}")
        self._clock.sleep(0.4)  # tempo de resposta
        if not self.online():
            raise httpx.ConnectError("queda de internet simulada", request=request)
        self.moments.append(round(self._clock.now, 1))
        local = httpx.Request(
            request.method,
            request.url.copy_with(scheme="http", host="127.0.0.1", port=self._port),
            headers=request.headers,
            stream=request.stream,
            extensions=request.extensions,
        )
        response = self._inner.handle_request(local)
        stream = response.stream
        if self._die_at == len(self.moments):
            stream = _Interrupted(stream)
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            stream=stream,
            extensions=response.extensions,
        )

    def close(self) -> None:
        self._inner.close()


def simulation_settings(base: Path, label: str, min_free_gb: float) -> Settings:
    """Configuração só desta simulação. O .env não é lido nem alterado."""
    return Settings(
        _env_file=None,
        data_root=base / "acervo",
        expected_volume_label=label,
        expected_capacity_tb=None,
        min_free_space_gb=min_free_gb,
        contact="",
        warc_volume_mb=1,  # volumes pequenos, para exercitar a troca de volume
        bulk_download_enabled=True,
        authorization_scope=AuthorizationScope.FULL,
        authorization_reference="SIMULACAO com site sintetico local. Nao e uma autorizacao.",
    )


def run(plan: dict, probe: VolumeProbe | None = None) -> dict:
    base = Path(plan["base"])
    settings = simulation_settings(base, plan["volume"], plan["livre_minimo_gb"])
    storage = StorageManager(settings, probe, base / "identidade.json").open()
    clock = VirtualClock()
    transport = LocalTransport(plan["porta"], clock, plan)
    with single_instance(storage.path("control/execucao.lock")):
        db = ControlDB(storage)
        fetcher = Fetcher(
            settings, transport=transport, sleep=clock.sleep, clock=clock, online=transport.online
        )
        engine = Engine(settings, storage, db, fetcher)
        read = engine.inventory(plan["inventario"]).processed if plan.get("inventario") else 0
        started = clock.now
        try:
            result = collect_session(
                engine,
                seconds=plan.get("segundos"),
                limit=plan.get("quantidade"),
                clock=clock,
                sleep=clock.sleep,
            )
        except MemoriaError as exc:
            return {"erro": type(exc).__name__, "mensagem": str(exc),
                    "acessos": len(transport.moments)}  # fmt: skip
        finally:
            fetcher.close()
            db.close()
    return {
        "situacao": result.situacao,
        "detalhe": result.detalhe,
        "inventariados": read,
        "recursos": result.stats.processed,
        "preservados": result.stats.collected,
        "erros": result.stats.errors,
        "bytes": result.stats.bytes,
        "segundos_da_sessao": round(clock.now - started, 1),
        "ultimo_acesso": round(transport.moments[-1] - started, 1) if transport.moments else None,
        "acessos": len(transport.moments),
        "volume_fechado": result.volume_fechado,
        "conferencia": dict(result.reconciliacao.rows()),
    }


def main(plan: str, probe: VolumeProbe | None = None) -> None:
    """Recebe o plano e devolve o resultado em JSON, sem arquivos fora do armazenamento."""
    print(json.dumps(run(json.loads(plan), probe)))


if __name__ == "__main__":
    main(sys.argv[1])
