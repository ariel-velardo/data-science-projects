"""Processamento da fila: inventário (só metadados) e coleta (preservação dos arquivos)."""

import gzip
import hashlib
import json
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, fields

from memoria_ferroviaria.config.settings import START_URL, AuthorizationScope, Settings, WarcMode
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.fetcher import Budget, Fetcher, FetchResult, MemorySink
from memoria_ferroviaria.crawler.links import extract_links
from memoria_ferroviaria.crawler.preserve import PartSink, finalize
from memoria_ferroviaria.crawler.warc import WarcRecorder
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.errors import (
    ConnectionLost,
    ExtractionBlocked,
    MemoriaError,
    SessionExpired,
    is_infrastructure,
)
from memoria_ferroviaria.inventory.revision import merge_facts
from memoria_ferroviaria.parsers.media import inventory_kind
from memoria_ferroviaria.parsers.station import (
    PARSER_VERSION,
    classify_page,
    parse_index,
    parse_station,
)
from memoria_ferroviaria.parsers.text import decode_html, make_soup
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso
from memoria_ferroviaria.utils.logs import log

CHECKPOINT_EVERY = 200
UNDETERMINED = "indeterminada"  # página lida, mas cujo tipo não pôde ser reconhecido
# Parada preventiva: tantas falhas seguidas, ou tantas entre as últimas FAILURE_WINDOW páginas.
MAX_CONSECUTIVE_FAILURES = 5
MAX_RECENT_FAILURES = 10
FAILURE_WINDOW = 50
# Páginas citadas na página inicial e nos índices de estado: trazem as listas de estações.
INDEX_FILTER = (
    "AND (profundidade=0 OR origem_id IN (SELECT id FROM recursos WHERE profundidade=0 "
    "OR url LIKE '%/index.html' OR url LIKE '%/index\\_%' ESCAPE '\\'))"
)
# Páginas anotadas em `revisitas` que esta execução ainda não acessou.
REVISIT_WHERE = (
    "tipo='pagina' AND estado IN ('inventariado', 'descoberto', 'erro', 'coletado') "
    "AND id IN (SELECT recurso_id FROM revisitas WHERE situacao='pendente') "
    "AND COALESCE(verificado_em, '')<? AND tentativas<?"
)
# Redirecionamentos vistos só no inventário: sem a captura, o link antigo se perderia offline.
_UNCAPTURED = (
    "estado='redirecionado' AND COALESCE(verificado_em, '')<? "
    "AND id NOT IN (SELECT recurso_id FROM warc_registros WHERE recurso_id IS NOT NULL)"
)
_SCOPE_KINDS = {
    AuthorizationScope.NONE: (),
    AuthorizationScope.HTML: (urls.PAGE,),
    AuthorizationScope.FULL: (urls.PAGE, urls.IMAGE, urls.DOCUMENT, urls.OTHER),
}

# --update volta a todos os desfechos: um erro ou uma página de aviso podem ter sido passageiros.
_RECHECKED = (
    State.COLLECTED,
    State.MISSING,
    State.REDIRECTED,
    State.QUARANTINED,
    State.ERROR,
)


@dataclass
class RunStats:
    processed: int = 0
    collected: int = 0
    unchanged: int = 0
    duplicates: int = 0
    errors: int = 0
    missing: int = 0
    quarantined: int = 0
    discovered: int = 0
    bytes: int = 0
    seconds: float = 0.0
    interrupted: bool = False
    timed_out: bool = False
    extraction_failures: int = 0


_SUMMED = tuple(f.name for f in fields(RunStats) if f.type is not bool)


class Engine:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        db: ControlDB,
        fetcher: Fetcher | None,
        on_progress: Callable[[str, RunStats], None] = lambda url, stats: None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.db = db
        self.fetcher = fetcher
        self.on_progress = on_progress
        self.recorder = WarcRecorder(settings, storage, db)
        self._recent: deque[tuple[str, list[str]]] = deque(maxlen=FAILURE_WINDOW)
        self.budget = Budget()
        self.total = RunStats()  # soma de todos os blocos, inclusive os que terminaram em erro

    def limit_time(self, budget: Budget) -> None:
        """Depois do prazo, nenhum acesso novo começa; o que estiver em curso termina."""
        self.budget = self.fetcher.budget = budget

    def seed(self) -> None:
        self.db.add_resource(START_URL, urls.PAGE)

    def recover(self) -> tuple[int, int]:
        """Descarta parciais e devolve à fila o que uma interrupção deixou pendente."""
        parts = self.storage.clean_parts()
        released = self.db.release_in_progress()
        if parts or released:
            log("recuperacao", parciais_descartados=parts, devolvidos_a_fila=released)
        return parts, released

    # ------------------------------------------------------------- inventário
    def inventory(
        self,
        limit: int,
        *,
        measure_media: bool = False,
        sample: bool = False,
        role: str | None = None,
        only_indexes: bool = False,
    ) -> RunStats:
        """Lê páginas em memória e registra links e dados factuais. Não grava o conteúdo.

        Com `measure_media`, mede com HEAD as mídias já descobertas, em vez de ler páginas; `role`
        restringe a um papel de imagem ("conteudo", "miniatura", "decorativa") ou a um tipo.
        Com `sample`, sorteia os recursos: é o que permite estimar sem o viés da ordem de visita.
        Com `only_indexes`, lê só o que foi descoberto na página inicial e nos índices de estado.
        """
        limit = min(limit, self.settings.inventory_limit_max)
        self.seed()
        media = (urls.IMAGE, urls.DOCUMENT, urls.OTHER)
        kinds = media if measure_media else (urls.PAGE,)
        extra, params = "", ()
        if role:
            extra, params = "AND COALESCE(papel, tipo)=?", (role,)
        elif only_indexes:
            extra = INDEX_FILTER
        started_at = now_iso()

        def next_items() -> list:
            fresh = self._pending(kinds, (State.DISCOVERED,), 1, extra, params, sample=sample)
            return fresh or self._retryable(kinds, started_at, extra, params)

        def handle(row, stats: RunStats) -> None:
            if sample:
                self.db.update_resource(row["id"], sorteado=1)
            self._inventory_one(row, stats)

        return self._run("inventory", next_items, handle, limit)

    def measure_sample(self, seed: int, limit: int) -> RunStats:
        """Mede com HEAD os itens da amostra registrada que ainda não têm resposta."""
        limit = min(limit, self.settings.inventory_limit_max)
        started_at = now_iso()

        def next_items() -> list:
            return self.db.query(
                "SELECT r.* FROM amostras a JOIN recursos r ON r.id=a.recurso_id "
                "WHERE a.semente=? AND r.tipo<>'pagina' AND (r.estado=? OR (r.estado=? "
                "AND r.tentativas<? AND r.verificado_em<?)) ORDER BY a.ordem, a.estrato LIMIT 1",
                (seed, State.DISCOVERED, State.ERROR, self.settings.retry_times, started_at),
            )

        return self._run("inventory", next_items, self._inventory_one, limit)

    def revisit(self, limit: int, started_at: str) -> RunStats:
        """Lê de novo só as páginas anotadas em `revisitas`, em memória, como no inventário.

        A página continua anotada até ser lida por inteiro: interromper não perde nada, e quem já
        foi lido não é acessado de novo.
        """
        limit = min(limit, self.settings.inventory_limit_max)

        def next_items() -> list:
            # A ordem pelo resumo embaralha as páginas: um defeito do parser aparece cedo.
            return self.db.query(
                f"SELECT * FROM recursos WHERE {REVISIT_WHERE} ORDER BY sha256_lido, id LIMIT 1",
                (started_at, self.settings.retry_times),
            )

        return self._run("releitura", next_items, self._revisit_one, limit)

    def _revisit_one(self, row, stats: RunStats) -> None:
        # O estado não muda durante o acesso: a leitura anterior continua valendo.
        self.db.update_resource(row["id"], tentativas=row["tentativas"] + 1)
        try:
            self._read_page(row, stats)
        except (ConnectionLost, SessionExpired):
            self.db.update_resource(row["id"], tentativas=row["tentativas"])
            raise
        if self.db.scalar("SELECT estado FROM recursos WHERE id=?", (row["id"],)) == State.ERROR:
            self.db.update_resource(row["id"], estado=row["estado"])
        self._check_extraction()

    def _read_page(self, row, stats: RunStats) -> None:
        sink = MemorySink()
        result = self.fetcher.fetch(row["url"], sink)
        target = self._handle_status(row, result, stats)
        if target is None:
            return
        self._discover(
            target,
            result.final_url,
            row["profundidade"],
            sink.data,
            result.headers.get("content-type", ""),
            stats,
        )
        size = result.content_length if result.content_length is not None else result.size
        self._inventoried(target, result, size)

    def _inventoried(self, target: int, result: FetchResult, size: int | None) -> None:
        # Uma página já preservada não volta para trás na fila.
        state = State.COLLECTED if self.db.current_version(target) else State.INVENTORIED
        self.db.update_resource(
            target, estado=state, ultimo_erro=None, tentativas=0, **self._http_fields(result, size)
        )

    def _inventory_one(self, row, stats: RunStats) -> None:
        self.db.start_attempt(row["id"])
        if row["tipo"] == urls.PAGE:
            self._read_page(row, stats)
        else:
            result = self.fetcher.fetch(row["url"], method="HEAD")
            target = self._handle_status(row, result, stats)
            if target is None:
                return
            self._inventoried(target, result, result.content_length)
        self._check_extraction()

    # ----------------------------------------------------------------- coleta
    def collection_plan(self) -> list[dict]:
        """Resumo do que a coleta faria, por tipo, sem acessar o site."""
        kinds = _SCOPE_KINDS[self.settings.authorization_scope]
        rows = self.db.query(
            "SELECT tipo, COUNT(*) AS n, SUM(tamanho_informado) AS medido, "
            "COUNT(tamanho_informado) AS com_tamanho FROM recursos "
            "WHERE estado IN (?,?,?) GROUP BY tipo ORDER BY tipo",
            (State.DISCOVERED, State.INVENTORIED, State.ERROR),
        )
        return [{**dict(r), "autorizado": r["tipo"] in kinds} for r in rows]

    def collectable(self, started_at: str, update: bool = False) -> int:
        """Quantos recursos o `collect` com os mesmos argumentos ainda acessaria."""
        kinds = _SCOPE_KINDS[self.settings.authorization_scope]
        if not kinds:
            return 0
        marks = ",".join("?" * len(kinds))
        where = "estado IN (?,?) OR (estado=? AND tentativas<? AND verificado_em<?)"
        params = [State.DISCOVERED, State.INVENTORIED, State.ERROR, self.settings.retry_times,
                  started_at]  # fmt: skip
        if update:
            where += (
                f" OR (estado IN ({','.join('?' * len(_RECHECKED))}) "
                "AND COALESCE(verificado_em, '')<?)"
            )
            params += [*_RECHECKED, started_at]
        where += f" OR ({self._uncaptured()})"
        params.append(started_at)
        return self.db.scalar(
            f"SELECT COUNT(*) FROM recursos WHERE tipo IN ({marks}) AND ({where})",
            (*kinds, *params),
        )

    def _uncaptured(self) -> str:
        """Só o que o modo do WARC de fato guardaria: senão, seria acessado a cada sessão."""
        only = {WarcMode.FULL: "", WarcMode.HTML: " AND tipo='pagina'", WarcMode.OFF: " AND 0"}
        return _UNCAPTURED + only[self.settings.warc_mode]

    def collect(
        self, limit: int | None = None, *, update: bool = False, started_at: str | None = None
    ) -> RunStats:
        """Coleta integral dentro do escopo autorizado. Exige a liberação explícita.

        `started_at`: início da etapa, quando ela é feita em vários blocos. Erros e reverificações
        posteriores a ele não se repetem.
        """
        self.settings.require_bulk()
        kinds = _SCOPE_KINDS[self.settings.authorization_scope]
        self.seed()
        started_at = started_at or now_iso()

        def next_items() -> list:
            fresh = self._pending(kinds, (State.DISCOVERED, State.INVENTORIED), 1)
            if fresh:
                return fresh
            retry = self._retryable(kinds, started_at)
            retry = retry or self._pending(
                kinds, (State.REDIRECTED,), 1, f"AND {self._uncaptured()}", (started_at,)
            )
            if retry or not update:
                return retry
            return self._pending(
                kinds,
                _RECHECKED,
                1,
                "AND COALESCE(verificado_em, '') < ?",
                (started_at,),
            )

        return self._run("collect", next_items, self._collect_one, limit)

    def _collect_one(self, row, stats: RunStats) -> None:
        self.storage.ensure_space(row["tamanho_informado"] or 0)
        self.recorder.ensure_budget(row["tamanho_informado"] or 0)
        current = self.db.current_version(row["id"])
        headers = {}
        if current:
            if row["etag"]:
                headers["If-None-Match"] = row["etag"]
            if row["modificado_em"]:
                headers["If-Modified-Since"] = row["modificado_em"]
        self.db.start_attempt(row["id"])
        sink = PartSink(self.storage)
        try:
            result = self.fetcher.fetch(row["url"], sink, headers=headers)
            kind = urls.classify(result.final_url)
            self._archive_without_body(row["id"], kind, result)
            if result.status == 304 and current:
                confirm = self._capture(row["id"], kind, result, not_modified_sha=current["sha256"])
                self.db.update_resource(
                    row["id"],
                    also=confirm,
                    estado=State.COLLECTED,
                    ultimo_erro=None,
                    tentativas=0,
                    verificado_em=now_iso(),
                )
                stats.unchanged += 1
                return
            target = self._handle_status(row, result, stats)
            if target is None:
                return
            saved = finalize(
                self.storage,
                sink,
                result.final_url,
                kind,
                "site",
                http=result.headers,
                depth=row["profundidade"],
                requested=row["url"],
            )
        finally:
            sink.discard()

        confirm = self._capture(
            target, kind, result, body=self.storage.path(saved.relative), sha256=saved.sha256
        )
        fields = self._http_fields(result, saved.size)
        if saved.problem:
            self.db.update_resource(
                target,
                also=confirm,
                estado=State.QUARANTINED,
                ultimo_erro=saved.problem,
                **fields,
            )
            stats.quarantined += 1
            return
        self._register(
            target, saved, "site", result.headers, {**fields, "tentativas": 0}, stats, confirm
        )
        if kind == urls.PAGE:
            self._discover(
                target,
                result.final_url,
                row["profundidade"],
                self.storage.path(saved.relative).read_bytes(),
                result.headers.get("content-type", ""),
                stats,
            )
            self._check_extraction()

    def _capture(self, resource_id: int, kind: str, result: FetchResult, **options):
        """Grava no WARC, se o modo pedir, e devolve a confirmação para a transação."""
        if not self.recorder.wants(kind) or result.exchange is None:
            return lambda connection: None
        return self.recorder.capture(resource_id, result.exchange, **options)

    def _archive_without_body(self, resource_id: int, kind: str, result: FetchResult) -> None:
        """Redirecionamentos e páginas inexistentes também fazem parte da história do site."""
        exchanges = list(result.hops)
        if result.missing or result.out_of_scope:
            exchanges.append(result.exchange)
        if not self.recorder.wants(kind):
            return
        for exchange in filter(None, exchanges):
            confirm = self.recorder.capture(resource_id, exchange)
            with self.db.tx() as c:
                confirm(c)

    def _register(
        self, target, saved, origin, http, fields, stats: RunStats, also=lambda connection: None
    ) -> None:
        is_new = self.db.add_version(
            target,
            sha256=saved.sha256,
            size=saved.size,
            path=saved.relative,
            origin=origin,
            http=http,
            fields=fields,
            also=also,
            when=saved.when,
        )
        stats.collected += is_new
        stats.unchanged += not is_new
        stats.duplicates += saved.duplicate and is_new
        stats.bytes += saved.size

    # ------------------------------------------------------- partes em comum
    def _pending(
        self, kinds, states, limit: int, extra: str = "", params: tuple = (), sample: bool = False
    ) -> list:
        if not kinds:
            return []
        order = "RANDOM()" if sample else "tipo='pagina' DESC, profundidade, id"
        marks = ",".join("?" * len(kinds)), ",".join("?" * len(states))
        return self.db.query(
            f"SELECT * FROM recursos WHERE tipo IN ({marks[0]}) AND estado IN ({marks[1]}) "
            f"{extra} ORDER BY {order} LIMIT ?",
            (*kinds, *states, *params, limit),
        )

    def _retryable(self, kinds, started_at: str, extra: str = "", params: tuple = ()) -> list:
        """Um erro de execuções anteriores, enquanto restarem tentativas."""
        return self._pending(
            kinds,
            (State.ERROR,),
            1,
            f"{extra} AND tentativas < ? AND verificado_em < ?",
            (*params, self.settings.retry_times, started_at),
        )

    @staticmethod
    def _http_fields(result: FetchResult, size: int | None) -> dict:
        return {
            "status_http": result.status,
            "content_type": result.headers.get("content-type"),
            "tamanho_informado": size,
            "modificado_em": result.headers.get("last-modified"),
            "etag": result.headers.get("etag"),
            "verificado_em": now_iso(),
        }

    def _handle_status(self, row, result: FetchResult, stats: RunStats) -> int | None:
        """Registra falhas e redirecionamentos. Devolve o recurso que recebe o conteúdo."""
        base = {"status_http": result.status, "verificado_em": now_iso()}
        if result.out_of_scope:
            external = self.db.add_resource(result.out_of_scope, urls.OTHER, external=True)
            self._link(row["id"], external, "redireciona_para")
            self.db.update_resource(
                row["id"], estado=State.REDIRECTED, url_final=result.out_of_scope, **base
            )
            return None
        if result.missing:
            # O que já foi preservado permanece; só se registra o desaparecimento.
            since = row["ausente_desde"] or now_iso()
            self.db.update_resource(
                row["id"],
                estado=State.MISSING,
                ausente_desde=since,
                ultimo_erro=f"HTTP {result.status}",
                **base,
            )
            stats.missing += 1
            return None
        if result.error == "proibido pelo robots.txt":
            self.db.update_resource(
                row["id"], estado=State.BLOCKED, ultimo_erro=result.error, **base
            )
            return None
        if not result.ok:
            error = result.error or f"HTTP {result.status}"
            self.db.update_resource(row["id"], estado=State.ERROR, ultimo_erro=error, **base)
            log("erro_recurso", url=row["url"], erro=error)
            stats.errors += 1
            return None
        if result.final_url == row["url"]:
            return row["id"]
        target = self.db.add_resource(
            result.final_url, urls.classify(result.final_url), depth=row["profundidade"]
        )
        self._link(row["id"], target, "redireciona_para")
        self.db.update_resource(
            row["id"], estado=State.REDIRECTED, url_final=result.final_url, ultimo_erro=None, **base
        )
        return target

    def _link(self, source: int, target: int, relation: str) -> None:
        with self.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO vinculos VALUES (?,?,?)", (source, target, relation))

    def discover_from_bronze(self, version, stats: RunStats) -> None:
        """Lê links e ficha de uma página já preservada, sem acessar o site."""
        self._discover(
            version["recurso_id"],
            version["url"],
            version["profundidade"],
            self.storage.read_bytes(version["caminho"]),
            version["content_type"] or "",
            stats,
        )

    def _discover(
        self,
        resource_id: int,
        url: str,
        depth: int,
        data: bytes,
        content_type: str,
        stats: RunStats,
    ) -> None:
        """Lê uma página já em memória. Links e recursos são gravados antes de tudo.

        Cada etapa é isolada: uma falha de extração fica registrada e as outras etapas seguem.
        """
        sha256 = hashlib.sha256(data).hexdigest()
        failures: list[str] = []

        def failed(stage: str, exc: Exception) -> None:
            failures.append(f"{stage}: {type(exc).__name__}: {exc}")
            trace = "".join(traceback.format_exception(exc))
            self.db.record_failure(
                resource_id,
                url=url,
                stage=stage,
                exception=type(exc).__name__,
                message=str(exc),
                trace=trace,
                parser=PARSER_VERSION,
                sha256=sha256,
            )
            log("falha_extracao", 30, url=url, recurso=resource_id, etapa=stage, traceback=trace)

        def step(stage: str, extract: Callable[[], object], default: object) -> object:
            # `extract` só interpreta dados em memória; gravações ficam fora deste bloco.
            try:
                return extract()
            except Exception as exc:
                if is_infrastructure(exc):
                    raise
                failed(stage, exc)
                return default

        soup = step("html", lambda: make_soup(decode_html(data, content_type)[0]), None)
        category = UNDETERMINED
        media: list[dict] = []
        if soup is not None:
            links = step("links", lambda: extract_links(soup, url), [])
            stats.discovered += self.db.add_links(resource_id, links, depth + 1)
            self.db.add_index_entries(
                resource_id, step("indice", lambda: parse_index(soup, url), [])
            )
            category = step("tipo", lambda: classify_page(soup), UNDETERMINED)
        before = self.db.scalar("SELECT categoria FROM recursos WHERE id=?", (resource_id,))
        if before == "estacao" and category != before:
            # Aviso temporário ou página refeita: a ficha guardada continua valendo.
            if not failures:
                failed("tipo", ValueError(f"a ficha passou a ser lida como '{category}'"))
            category = before
        elif category == "estacao":
            media = self._record_facts(resource_id, url, data, content_type, step, failed, failures)
        # Com falha, uma lista incompleta não substitui a anterior.
        known = self.db.scalar("SELECT 1 FROM midias_pagina WHERE pagina_id=?", (resource_id,))
        if not (failures and known):
            self.db.save_media(resource_id, media, depth + 1)
        # A categoria marca a página como lida: é a última gravação.
        self.db.update_resource(
            resource_id,
            categoria=category,
            tamanho_gzip=len(gzip.compress(data, 6)),
            sha256_lido=sha256,
        )
        if not failures:
            self.db.resolve_page(resource_id)
        stats.extraction_failures += bool(failures)
        self._recent.append((url, failures))

    def _record_facts(
        self, resource_id: int, url: str, data: bytes, content_type: str, step, failed, failures
    ) -> list[dict]:
        """Guarda só os dados factuais e devolve as mídias. Textos autorais são descartados."""
        started = time.monotonic()
        station = step(
            "ficha", lambda: parse_station(data, url, content_type, on_error=failed), None
        )
        if station is not None:
            station.sha256_origem = hashlib.sha256(data).hexdigest()
            station.coletado_em = now_iso()
        facts, changes = station.factual() if station else None, []
        previous = self.db.scalar(
            "SELECT dados FROM fatos_estacao WHERE recurso_id=?", (resource_id,)
        )
        if facts and previous:
            facts, changes = merge_facts(json.loads(previous), facts)
        self.db.save_facts(
            resource_id,
            parser=PARSER_VERSION,
            data=facts,
            changes=changes,
            origin="site",
            layout=", ".join(sorted(station.caracteristicas_layout)) if station else None,
            seconds=time.monotonic() - started,
            error="; ".join(failures) or None,
        )
        return [
            {
                "url": m.url,
                "url_miniatura": m.url_miniatura,
                "url_vinculada": m.url_vinculada,
                "classe": inventory_kind(m).value,
                "capa": m.capa,
                "exibida": m.exibida,
                "tem_legenda": bool(m.legenda),
                "legenda_compartilhada": m.legenda_compartilhada,
                "creditos": len(m.creditos),
            }
            for m in (station.midias if station else [])
        ]

    def _check_extraction(self) -> None:
        """Para antes de ler milhares de páginas de forma errada."""
        failed = [(url, notes) for url, notes in self._recent if notes]
        tail = list(self._recent)[-MAX_CONSECUTIVE_FAILURES:]
        in_a_row = len(tail) == MAX_CONSECUTIVE_FAILURES and all(notes for _, notes in tail)
        if not in_a_row and len(failed) < MAX_RECENT_FAILURES:
            return
        examples = " | ".join(f"{url} ({notes[0]})" for url, notes in failed[-5:])
        total = len(self._recent)
        self._recent.clear()
        raise ExtractionBlocked(
            f"Falhas de extração demais: {len(failed)} nas últimas {total} páginas. O site ou o "
            "parser pode ter mudado. A leitura parou por precaução; tudo o que foi lido está salvo "
            f"e as falhas estão na tabela falhas_extracao. Exemplos: {examples}"
        )

    def _run(self, command: str, next_items, handle, limit: int | None) -> RunStats:
        """Laço único de execução: um recurso por vez, sempre em estado recuperável."""
        stats = RunStats()
        started = time.monotonic()
        self.recover()
        run_id = self.db.start_run(command)
        log("execucao_iniciada", comando=command, limite=limit)
        status, detail = "concluida", ""
        try:
            while limit is None or stats.processed < limit:
                if self.budget.left() <= 0:
                    raise SessionExpired("O tempo da sessão acabou.")
                items = next_items()
                if not items:
                    break
                row = items[0]
                handle(row, stats)
                stats.processed += 1
                stats.seconds = time.monotonic() - started
                self.on_progress(row["url"], stats)
                # No fim do bloco já há uma cópia: não gasta as poucas guardadas com duas iguais.
                if stats.processed % CHECKPOINT_EVERY == 0 and stats.processed != limit:
                    self.db.checkpoint()
        except KeyboardInterrupt:
            status, detail = "interrompida", "interrompida pelo usuário"
            stats.interrupted = True
            self.db.undo_attempt()
        except SessionExpired:
            status, detail = "pausada", "limite de tempo da sessão"
            stats.timed_out = True
            self.db.undo_attempt()
        except ConnectionLost as exc:
            status, detail = "falhou", str(exc)
            self.db.undo_attempt()
            raise
        except MemoriaError as exc:
            status, detail = "falhou", str(exc)
            raise
        except Exception as exc:
            status, detail = "falhou", f"{type(exc).__name__}: {exc}"
            raise
        finally:
            stats.seconds = time.monotonic() - started
            for name in _SUMMED:
                setattr(self.total, name, getattr(self.total, name) + getattr(stats, name))
            try:
                self.db.release_in_progress()
                self.db.finish_run(
                    run_id, status, stats.processed, stats.bytes, stats.seconds, detail
                )
                self.db.checkpoint()
                log("execucao_encerrada", comando=command, situacao=status, detalhe=detail)
            except MemoriaError as exc:
                # Com o HD fora do ar, a próxima execução fecha este registro.
                log("encerramento_incompleto", erro=str(exc))
        return stats
