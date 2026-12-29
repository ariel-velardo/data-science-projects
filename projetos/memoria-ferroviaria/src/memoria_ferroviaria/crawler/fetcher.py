"""Cliente HTTP educado: uma requisição por vez, intervalo mínimo e parada em bloqueios."""

import email.utils
import io
import math
import random
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from urllib.robotparser import RobotFileParser

import httpx

from memoria_ferroviaria.config.settings import START_URL, Settings
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.errors import (
    ConnectionLost,
    CrawlBlocked,
    ServerUnavailable,
    SessionExpired,
)
from memoria_ferroviaria.utils.logs import log

ROBOTS_URL = START_URL + "robots.txt"
MAX_REDIRECTS = 5
MAX_WAIT = 600  # espera máxima aceita dentro de uma execução, em segundos
BLOCK_LIMIT = 3
OFFLINE_LIMIT = 3
# Serviços públicos de DNS: a conexão é aberta e fechada, sem enviar nada.
_CONNECTIVITY = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))
_TRANSIENT = {408, 500, 502, 503, 504}
_KEPT_HEADERS = (
    "content-type",
    "content-length",
    "content-encoding",
    "last-modified",
    "etag",
    "date",
    "server",
)


class Budget:
    """Tempo de uma sessão, com pausas e esperas incluídas. Sem limite se `seconds` for None."""

    def __init__(
        self, seconds: float | None = None, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._clock = clock
        self._end = None if seconds is None else clock() + seconds

    def left(self) -> float:
        return math.inf if self._end is None else max(0.0, self._end - self._clock())


def internet_available(timeout: float = 4) -> bool:
    """A internet deste computador funciona? Não acessa o site do projeto."""
    for address in _CONNECTIVITY:
        try:
            socket.create_connection(address, timeout).close()
            return True
        except OSError:
            continue
    return False


class Sink(Protocol):
    """Destino do corpo da resposta. `begin` recomeça do zero a cada tentativa."""

    def begin(self) -> None: ...
    def write(self, chunk: bytes) -> object: ...


class MemorySink:
    def __init__(self) -> None:
        self.buffer = io.BytesIO()

    def begin(self) -> None:
        self.buffer = io.BytesIO()

    def write(self, chunk: bytes) -> None:
        self.buffer.write(chunk)

    @property
    def data(self) -> bytes:
        return self.buffer.getvalue()


@dataclass(frozen=True)
class Exchange:
    """Requisição e resposta como trafegaram, para o registro WARC."""

    url: str
    when: datetime
    request_line: str
    request_headers: tuple[tuple[str, str], ...]
    status: int
    status_line: str
    protocol: str
    response_headers: tuple[tuple[str, str], ...]
    ip: str | None = None


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int | None
    headers: dict[str, str] = field(default_factory=dict)
    size: int = 0
    error: str | None = None
    redirects: list[str] = field(default_factory=list)
    out_of_scope: str | None = None
    exchange: Exchange | None = None
    hops: list[Exchange] = field(default_factory=list)  # redirecionamentos seguidos

    @property
    def ok(self) -> bool:
        return self.status in (200, 203) and self.error is None

    @property
    def missing(self) -> bool:
        return self.status in (404, 410)

    @property
    def content_length(self) -> int | None:
        value = self.headers.get("content-length", "")
        return int(value) if value.isdigit() else None


class _TooLarge(Exception):
    pass


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    if value.strip().isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _exchange(url: str, response: httpx.Response) -> Exchange:
    def decode(raw: list[tuple[bytes, bytes]]) -> tuple[tuple[str, str], ...]:
        return tuple((k.decode("latin-1"), v.decode("latin-1")) for k, v in raw)

    stream = response.extensions.get("network_stream")
    address = stream.get_extra_info("server_addr") if stream else None
    request = response.request
    return Exchange(
        url=url,
        when=datetime.now(UTC),
        request_line=f"{request.method} {request.url.raw_path.decode('ascii')} HTTP/1.1",
        request_headers=decode(request.headers.raw),
        status=response.status_code,
        status_line=f"{response.status_code} {response.reason_phrase}".strip(),
        protocol=response.http_version,
        response_headers=decode(response.headers.raw),
        ip=address[0] if address else None,
    )


def tls_context() -> ssl.SSLContext:
    """Certificados do certifi (padrão do httpx) mais os do sistema, sempre com verificação.

    Antivírus que inspecionam o HTTPS, como o Kaspersky, reassinam a conexão com uma raiz própria,
    instalada no Windows e desconhecida do certifi.
    """
    context = httpx.create_ssl_context()
    context.load_default_certs()
    return context


class Fetcher:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        online: Callable[[], bool] | None = None,
    ) -> None:
        self.settings = settings
        # Separa queda local de site fora do ar. Com transporte de teste, só se for informado.
        self.online = online or (internet_available if transport is None else None)
        self.budget = Budget()
        self._sleep = sleep
        self._clock = clock
        self._last_end: float | None = None
        self.delay = settings.download_delay
        self._blocks = 0
        self._offline = 0
        self._robots: RobotFileParser | None = None
        self.requests = 0
        self.client = httpx.Client(
            transport=transport,
            verify=tls_context() if transport is None else True,
            timeout=settings.download_timeout,
            follow_redirects=False,
            # "identity" pede os bytes originais, sem compressão de transporte.
            headers={"User-Agent": settings.user_agent, "Accept-Encoding": "identity"},
        )

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------ ritmo
    def _turn_in(self) -> float:
        """Segundos que faltam para o próximo acesso."""
        if self._last_end is None:
            return 0.0
        return max(0.0, self.delay - (self._clock() - self._last_end))

    def _wait_turn(self) -> None:
        if (remaining := self._turn_in()) > 0:
            self._sleep(remaining)

    def _adapt(self, latency: float) -> None:
        """Equivalente ao AutoThrottle: se o servidor fica lento, o intervalo cresce."""
        target = max(self.settings.download_delay, latency * 2)
        self.delay = min(60.0, max(target, (self.delay + target) / 2))

    def _pause(self, attempt: int, retry_after: float | None, reason: str) -> None:
        wait = retry_after if retry_after is not None else 5 * 2**attempt + random.uniform(0, 2)
        if wait > MAX_WAIT:
            raise CrawlBlocked(
                f"O site pediu espera de {wait:.0f} s ({reason}). A execução foi encerrada para "
                "respeitar o pedido; retome mais tarde com: python -m memoria_ferroviaria resume"
            )
        if wait >= self.budget.left():
            raise SessionExpired("O tempo da sessão termina antes da próxima tentativa.")
        log("espera", segundos=round(wait, 1), motivo=reason)
        self._sleep(wait)

    # ----------------------------------------------------------------- robots
    def _load_robots(self) -> RobotFileParser:
        parser = RobotFileParser()
        sink = MemorySink()
        result = self._request("GET", ROBOTS_URL, sink, {})
        if result.missing:
            parser.parse([])  # sem robots.txt, não há restrição declarada
        elif result.ok:
            parser.parse(sink.data.decode("utf-8", errors="replace").splitlines())
            declared = parser.crawl_delay(self.settings.user_agent)
            if declared:
                self.settings = self.settings.model_copy(
                    update={"download_delay": max(self.settings.download_delay, float(declared))}
                )
                self.delay = max(self.delay, self.settings.download_delay)
        elif result.status is None:
            raise ServerUnavailable(f"O robots.txt não pôde ser lido: {result.error}.")
        else:
            raise CrawlBlocked(
                "Não foi possível ler o robots.txt "
                f"({result.status or result.error}). Por precaução, nada foi coletado."
            )
        log("robots", status=result.status)
        return parser

    def allowed(self, url: str) -> bool:
        if self._robots is None:
            self._robots = self._load_robots()
        return self._robots.can_fetch(self.settings.user_agent, url)

    # ------------------------------------------------------------- requisição
    def fetch(
        self,
        url: str,
        sink: Sink | None = None,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
    ) -> FetchResult:
        """Busca seguindo redirecionamentos, sem nunca sair do domínio do projeto."""
        current, chain = url, []
        hops: list[Exchange] = []
        while True:
            if not self.allowed(current):
                return FetchResult(
                    url, current, None, error="proibido pelo robots.txt", redirects=chain
                )
            result = self._request(
                method, current, sink or MemorySink(), headers or {}, started=bool(chain)
            )
            result.url, result.redirects, result.hops = url, chain, hops
            if result.status not in (301, 302, 303, 307, 308):
                return result
            target = urls.normalize(result.headers.get("location", ""), current)
            if target is None:
                result.error = "redirecionamento sem destino válido"
                return result
            if not urls.is_internal(target):
                result.out_of_scope = target
                return result
            if target == current or target in chain or len(chain) >= MAX_REDIRECTS:
                # http->https e www/sem www chegam aqui se o servidor discordar da forma canônica.
                result.error = f"redirecionamento em ciclo para {target}"
                return result
            chain.append(current)
            if result.exchange:
                hops.append(result.exchange)
            current = target

    def _request(
        self, method: str, url: str, sink: Sink, headers: dict, started: bool = False
    ) -> FetchResult:
        """`started`: segundo passo de um redirecionamento, que termina mesmo com o tempo no fim."""
        attempt = 0
        while True:
            if not started and self._turn_in() >= self.budget.left():
                raise SessionExpired("O tempo da sessão acaba antes do próximo acesso.")
            self._wait_turn()
            began = self._clock()
            self.requests += 1
            retry_after = None
            try:
                result = self._once(method, url, sink, headers)
                self._adapt(self._clock() - began)
                self._offline = 0
            except _TooLarge:
                return FetchResult(
                    url,
                    url,
                    200,
                    error=(f"arquivo maior que o limite de {self.settings.max_resource_mb} MB"),
                )
            except (httpx.TransportError, httpx.DecodingError) as exc:
                result = FetchResult(url, url, None, error=f"{type(exc).__name__}: {exc}")
            finally:
                self._last_end = self._clock()

            status = result.status
            if status is None and self.online and not self.online():
                raise ConnectionLost(
                    f"Este computador está sem internet ({result.error}). O que já foi registrado "
                    "está salvo, e nenhum recurso foi marcado como indisponível."
                )
            if status in (401, 403):
                self._blocks += 1
                result.error = f"acesso recusado (HTTP {status})"
                if self._blocks >= BLOCK_LIMIT:
                    raise CrawlBlocked(
                        f"O site recusou {self._blocks} acessos seguidos (HTTP {status}). "
                        "A coleta parou; não tente contornar o bloqueio."
                    )
                return result
            if status == 429 or (status == 503 and result.headers.get("retry-after")):
                retry_after = parse_retry_after(result.headers.get("retry-after"))
                self.delay = min(60.0, self.delay * 2)
            elif status not in _TRANSIENT and result.error is None:
                self._blocks = 0
                return result

            if attempt >= self.settings.retry_times:
                if status == 429:
                    raise CrawlBlocked(
                        "O site continua respondendo 'muitas requisições' (HTTP 429). "
                        "A coleta parou; tente em outro dia."
                    )
                if status is None:
                    self._offline += 1
                    if self._offline >= OFFLINE_LIMIT:
                        self._offline = 0
                        if self.online:
                            raise ServerUnavailable(
                                f"A internet funciona, mas o site não respondeu a {OFFLINE_LIMIT} "
                                f"acessos seguidos ({result.error}). O progresso está salvo."
                            )
                        raise ConnectionLost(
                            f"{OFFLINE_LIMIT} acessos seguidos falharam por rede ({result.error}). "
                            "Confira a internet. O que já foi registrado está salvo."
                        )
                result.error = result.error or f"erro temporário persistente (HTTP {status})"
                return result
            self._pause(attempt, retry_after, result.error or f"HTTP {status}")
            attempt += 1

    def _once(self, method: str, url: str, sink: Sink, headers: dict) -> FetchResult:
        limit = self.settings.max_resource_mb * 1024**2
        with self.client.stream(method, url, headers=headers) as response:
            kept = {k: response.headers[k] for k in _KEPT_HEADERS if k in response.headers}
            for extra in ("location", "retry-after"):
                if extra in response.headers:
                    kept[extra] = response.headers[extra]
            result = FetchResult(url, url, response.status_code, kept)
            result.exchange = _exchange(url, response)
            if method == "HEAD" or response.status_code not in (200, 203):
                return result
            if (result.content_length or 0) > limit:
                raise _TooLarge
            sink.begin()
            for chunk in response.iter_bytes(64 * 1024):
                result.size += len(chunk)
                if result.size > limit:
                    raise _TooLarge
                sink.write(chunk)
            expected = result.content_length
            encoded = kept.get("content-encoding", "identity") != "identity"
            if expected is not None and not encoded and result.size != expected:
                raise httpx.RemoteProtocolError(
                    f"download interrompido: {result.size} de {expected} bytes"
                )
            return result
