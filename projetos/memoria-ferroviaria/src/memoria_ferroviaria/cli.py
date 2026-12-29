"""Interface de linha de comando."""

import json
import platform
import shutil
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
from rich.table import Table
from rich.text import Text

from memoria_ferroviaria import __version__
from memoria_ferroviaria.config.settings import Settings, load_settings, project_root
from memoria_ferroviaria.crawler.engine import Engine, RunStats
from memoria_ferroviaria.crawler.fetcher import Budget, Fetcher
from memoria_ferroviaria.crawler.reconcile import reconcile
from memoria_ferroviaria.crawler.session import collect_session
from memoria_ferroviaria.crawler.warc import WarcRecorder
from memoria_ferroviaria.database import recovery
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.errors import AlreadyRunning, MemoriaError, StorageNotInitialized
from memoria_ferroviaria.inventory import readiness
from memoria_ferroviaria.inventory.census import summary_rows, take_census
from memoria_ferroviaria.inventory.continuous import ContinuousInventory, revisit_phases
from memoria_ferroviaria.inventory.dashboard import write_dashboard
from memoria_ferroviaria.inventory.diagnosis import diagnose, indicators
from memoria_ferroviaria.inventory.diagnosis_text import write_diagnosis
from memoria_ferroviaria.inventory.estimate import ESTIMATED, MEASURED, estimate
from memoria_ferroviaria.inventory.images import classify_images
from memoria_ferroviaria.inventory.pilot import PilotItem, run_pilot, save_pilot
from memoria_ferroviaria.inventory.progress import overview, read_progress
from memoria_ferroviaria.inventory.quality import reclassify, refresh_facts, write_quality
from memoria_ferroviaria.inventory.sizing import SEED, draw
from memoria_ferroviaria.inventory.summary import summarize, write_report
from memoria_ferroviaria.processing.backup_import import import_backup
from memoria_ferroviaria.processing.export import export_station
from memoria_ferroviaria.processing.gold import build_gold
from memoria_ferroviaria.processing.silver import process_pages
from memoria_ferroviaria.simulation.run import Rehearsal, as_markdown
from memoria_ferroviaria.storage.manager import LAYOUT, Check, Storage, StorageManager
from memoria_ferroviaria.utils.common import human_size, now_iso, stamp
from memoria_ferroviaria.utils.lock import single_instance
from memoria_ferroviaria.utils.logs import close_logging, configure_file_logging, log
from memoria_ferroviaria.validation.integrity import validate_archive
from memoria_ferroviaria.validation.replay import check_replay

app = typer.Typer(
    help="Memória Ferroviária: preservação e organização de um acervo histórico.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
console = Console()
EXIT_NEEDS_INIT = 3  # usado pelos scripts PowerShell
EXIT_PAUSED = 4  # parado por um limite ou por Ctrl+C, sem erro
warc_app = typer.Typer(help="Volumes WARC: fechar, indexar e recuperar conteúdo.")
app.add_typer(warc_app, name="warc")
DEPENDENCIES = (
    "beautifulsoup4",
    "httpx",
    "lxml",
    "plotly",
    "polars",
    "pydantic",
    "pydantic-settings",
    "rich",
    "typer",
    "warcio",
    "xlsxwriter",
)
_STATUS_STYLE = {"ok": "green", "aviso": "yellow", "falha": "red"}


@dataclass
class Context:
    settings: Settings
    storage: Storage
    db: ControlDB


@contextmanager
def storage_session() -> Iterator[tuple[Settings, Storage]]:
    """Valida o HD, trava a execução e abre o log. Não toca no banco: serve para recuperá-lo."""
    settings = load_settings()
    storage = StorageManager(settings).open()
    with single_instance(storage.path("control/execucao.lock")):
        configure_file_logging(storage.path("logs"), settings.log_level)
        try:
            yield settings, storage
        except MemoriaError as exc:
            log("erro", 40, mensagem=str(exc), tipo=type(exc).__name__)
            raise
        finally:
            close_logging()


@contextmanager
def session() -> Iterator[Context]:
    """`storage_session` com o banco de controle. Falha antes de gravar algo."""
    with storage_session() as (settings, storage):
        db = ControlDB(storage)
        try:
            yield Context(settings, storage, db)
        finally:
            db.close()


@contextmanager
def crawling(
    ctx: Context, on_progress: Callable[[str, RunStats], None] | None = None
) -> Iterator[Engine]:
    fetcher = Fetcher(ctx.settings)

    def progress(url: str, stats: RunStats) -> None:
        console.print(f"[dim]{stats.processed:>5}[/dim] {escape(url)}", soft_wrap=True)

    try:
        yield Engine(ctx.settings, ctx.storage, ctx.db, fetcher, on_progress or progress)
    finally:
        fetcher.close()


def _table(title: str, rows: list[tuple[str, object]]) -> None:
    table = Table(title=title, show_header=False, title_justify="left")
    table.add_column(style="bold", no_wrap=True)
    table.add_column(overflow="fold")
    for name, value in rows:
        table.add_row(name, Text(str(value)))  # Text não interpreta '[' nem '\\'
    console.print(table)


def _show_run(title: str, stats: RunStats) -> None:
    _table(
        title,
        [
            ("Recursos processados", stats.processed),
            ("Novos ou alterados preservados", stats.collected),
            ("Sem alteração", stats.unchanged),
            ("Conteúdo duplicado", stats.duplicates),
            ("URLs novas descobertas", stats.discovered),
            (
                "Erros / inexistentes / quarentena",
                f"{stats.errors} / {stats.missing} / {stats.quarantined}",
            ),
            ("Páginas com falha de extração", stats.extraction_failures),
            ("Bytes gravados na Bronze", human_size(stats.bytes)),
            ("Duração", f"{stats.seconds:.0f} s"),
        ],
    )
    if stats.interrupted:
        console.print(
            "[yellow]Interrompido com segurança.[/yellow] Para continuar: "
            "python -m memoria_ferroviaria resume"
        )


def _show_checks(checks: list[Check]) -> bool:
    table = Table(title="Validações do armazenamento", title_justify="left")
    for column in ("Verificação", "Resultado", "Detalhe"):
        table.add_column(column, overflow="fold")
    for check in checks:
        style = _STATUS_STYLE[check.status]
        table.add_row(check.name, f"[{style}]{check.status}[/{style}]", Text(check.detail))
    console.print(table)
    return all(c.status != "falha" for c in checks)


def _only_needs_init(error: Exception | None, settings: Settings) -> bool:
    """HD certo e sem o marcador do projeto: situação normal antes do init-storage."""
    marker = StorageManager(settings).marker_path
    return isinstance(error, StorageNotInitialized) and not marker.exists()


# ------------------------------------------------------------------------ comandos
@app.command()
def doctor() -> None:
    """Verifica Python, ambiente, dependências, configuração e HD externo."""
    in_venv = sys.prefix != sys.base_prefix
    problems = []
    rows = [
        ("Versão do projeto", __version__),
        ("Python", f"{platform.python_version()} ({sys.executable})"),
        ("Ambiente virtual", sys.prefix if in_venv else "NÃO ATIVADO"),
        ("Diretório do projeto", project_root()),
    ]
    if not in_venv:
        problems.append("ambiente virtual não ativado")
    _table("Ambiente", rows)
    versions = []
    for name in DEPENDENCIES:
        try:
            versions.append((name, metadata.version(name)))
        except metadata.PackageNotFoundError:
            versions.append((name, "AUSENTE"))
            problems.append(f"dependência ausente: {name}")
    _table("Dependências", versions)

    settings = load_settings()
    blockers = settings.bulk_blockers()
    _table(
        "Configuração",
        [
            ("Diretório dos dados", settings.data_root),
            ("Volume esperado", settings.expected_volume_label),
            (
                "Capacidade esperada",
                f"{settings.expected_capacity_tb:g} TB"
                if settings.expected_capacity_tb
                else "não conferida",
            ),
            ("Espaço livre mínimo", f"{settings.min_free_space_gb:g} GB"),
            (
                "Intervalo / simultâneas",
                f"{settings.download_delay:g} s / {settings.concurrent_requests}",
            ),
            (
                "Tempo limite / tentativas",
                f"{settings.download_timeout:g} s / {settings.retry_times}",
            ),
            ("User-Agent", settings.user_agent),
            ("Contato no User-Agent", settings.contact or "vazio: preencha CONTACT no .env"),
            (
                "Coleta em massa",
                "BLOQUEADA: " + "; ".join(blockers)
                if blockers
                else f"liberada, escopo {settings.authorization_scope}",
            ),
            (
                "WARC",
                f"modo {settings.warc_mode}, volumes de {settings.warc_volume_mb} MB, "
                f"teto de {settings.warc_max_gb:g} GB",
            ),
            ("Retomada", "ativada" if settings.resume_enabled else "desativada"),
        ],
    )
    checks = StorageManager(settings).diagnose()
    storage_ok = _show_checks(checks)
    if problems:
        console.print(f"[red]Problemas no ambiente:[/red] {escape('; '.join(problems))}")
    failures = [c.error for c in checks if c.status == "falha"]
    if not problems and failures and all(_only_needs_init(e, settings) for e in failures):
        console.print(
            "[yellow]Ambiente e HD corretos. Falta só inicializar:[/yellow] "
            "python -m memoria_ferroviaria init-storage"
        )
        raise typer.Exit(EXIT_NEEDS_INIT)
    if problems or not storage_ok:
        raise typer.Exit(1)
    console.print("[green]Tudo certo.[/green]")


@app.command("init-storage")
def init_storage(
    yes: Annotated[bool, typer.Option("--yes", help="Dispensa a pergunta de confirmação.")] = False,
) -> None:
    """Registra a identidade do HD externo e cria a estrutura de pastas."""
    manager = StorageManager(load_settings())
    info = manager.probe.info_for(manager.root)
    if info:
        _table(
            "Volume encontrado",
            [
                ("Unidade", info.mount),
                ("Nome", info.label),
                ("Serial", info.serial),
                ("GUID", info.guid),
                ("Sistema de arquivos", info.filesystem),
                ("Espaço livre", human_size(manager.probe.free_bytes(manager.root))),
                ("Pasta do projeto", manager.root),
            ],
        )
        if not yes and typer.prompt("Este é o HD correto? Digite SIM").strip().upper() != "SIM":
            console.print("Nada foi alterado.")
            raise typer.Exit(1)
    storage = manager.initialize()
    console.print(
        f"[green]Armazenamento pronto[/green] em {escape(str(storage.root))}, "
        f"com {len(LAYOUT)} pastas."
    )


@app.command()
def inventory(
    limit: Annotated[int, typer.Option(min=1, help="Máximo de recursos nesta execução.")] = 20,
    medir_midias: Annotated[
        bool,
        typer.Option("--medir-midias", help="Mede as mídias já descobertas."),
    ] = False,
    sortear: Annotated[
        bool, typer.Option("--sortear", help="Sorteia os itens, para alimentar o 'estimate'.")
    ] = False,
    continuo: Annotated[
        bool, typer.Option("--continuo", help="Segue até o fim, em blocos com pausas.")
    ] = False,
    max_horas: Annotated[
        float | None,
        typer.Option("--max-horas", min=0.01, help="Com --continuo, para depois deste tempo."),
    ] = None,
) -> None:
    """Descobre URLs e metadados. Não grava o conteúdo das páginas."""
    if continuo:
        _continuous(max_horas)
        return
    with session() as ctx, crawling(ctx) as engine:
        if limit > ctx.settings.inventory_limit_max:
            console.print(
                f"[yellow]Limite reduzido para {ctx.settings.inventory_limit_max} "
                "(INVENTORY_LIMIT_MAX).[/yellow]"
            )
        _show_run("Inventário", engine.inventory(limit, measure_media=medir_midias, sample=sortear))


def _budget(hours: float | None) -> Budget:
    return Budget(hours * 3600 if hours else None)


def _continuous(max_hours: float | None) -> None:
    """Inventário até o fim, com barra de progresso e painel atualizado a cada bloco."""
    with (
        session() as ctx,
        Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            TextColumn("{task.completed:.0f}/{task.total:.0f} páginas"),
            TimeElapsedColumn(),
            console=console,
            refresh_per_second=2,
        ) as bar,
    ):
        task = bar.add_task("Inventário", total=1)

        def refresh(title: str | None = None) -> None:
            census = take_census(ctx.db)
            options = {"description": title} if title else {}
            bar.update(
                task,
                completed=census.paginas_lidas,
                total=max(1, census.paginas_descobertas),
                **options,
            )

        def on_progress(url: str, stats: RunStats) -> None:
            if stats.processed % 10 == 0:
                refresh()

        def on_block(title: str) -> None:
            refresh(title)
            write_dashboard(ctx.storage, ctx.db, ctx.settings)

        def on_wait(seconds: float, reason: str) -> None:
            bar.update(task, description=f"{reason} ({seconds:.0f} s)")

        with crawling(ctx, on_progress) as engine:
            console.print(
                "Um acesso por vez, com intervalo mínimo de "
                f"{ctx.settings.download_delay:g} s. Pode levar várias horas. Para parar com "
                "segurança, tecle Ctrl+C: a próxima execução continua do mesmo ponto."
            )
            refresh("Inventário")
            try:
                finished = ContinuousInventory(engine, on_block=on_block, on_wait=on_wait).run(
                    budget=_budget(max_hours)
                )
            except KeyboardInterrupt:  # durante uma pausa
                finished = False
            refresh("Concluído" if finished else "Pausado")
        path = ctx.storage.path(write_dashboard(ctx.storage, ctx.db, ctx.settings))
        relative = write_report(ctx.storage, ctx.db, ctx.settings)
        rows = summary_rows(take_census(ctx.db), estimate(ctx.db, ctx.settings, ctx.storage))
    _table("Inventário", rows)
    console.print(f"Painel: {path}\nRelatório: {ctx.storage.root / relative}", soft_wrap=True)
    if not finished:
        console.print("[yellow]Inventário pausado.[/yellow] Execute de novo para continuar.")
        raise typer.Exit(EXIT_PAUSED)


@app.command()
def reler(
    limite: Annotated[
        int | None, typer.Option(min=1, help="Lê só este número de páginas e para.")
    ] = None,
    max_horas: Annotated[
        float | None, typer.Option("--max-horas", min=0.01, help="Para depois deste tempo.")
    ] = None,
) -> None:
    """Lê de novo só as páginas anotadas em `revisitas`. Não grava o conteúdo das páginas."""

    def pending(db: ControlDB) -> int:
        return db.scalar(
            "SELECT COUNT(DISTINCT recurso_id) FROM revisitas WHERE situacao='pendente'"
        )

    with (
        session() as ctx,
        Progress(
            TextColumn("{task.description}"),
            BarColumn(),
            TextColumn("{task.completed:.0f}/{task.total:.0f} páginas"),
            TimeElapsedColumn(),
            console=console,
            refresh_per_second=2,
        ) as bar,
    ):
        total = pending(ctx.db)
        goal = min(total, limite or total)
        task = bar.add_task("Releitura", total=max(1, goal))
        read = 0

        def on_progress(url: str, stats: RunStats) -> None:
            nonlocal read
            read += 1
            bar.update(task, completed=read)

        def on_wait(seconds: float, reason: str) -> None:
            bar.update(task, description=f"{reason} ({seconds:.0f} s)")

        def on_block(title: str) -> None:
            bar.update(task, description=title)
            log("releitura_andamento", lidas=read, pendentes=pending(ctx.db), inicio=total)

        with crawling(ctx, on_progress) as engine:
            console.print(
                f"{total} páginas para reler, uma por vez, com intervalo mínimo de "
                f"{ctx.settings.download_delay:g} s. Cada página lida já fica salva no HD. Para "
                "parar com segurança, tecle Ctrl+C: a próxima execução segue das que faltam."
            )
            if limite:
                stats = engine.revisit(limite, now_iso())
                finished = not stats.interrupted
            else:
                try:
                    finished = ContinuousInventory(
                        engine,
                        on_block=on_block,
                        on_wait=on_wait,
                        phases=lambda: revisit_phases(engine),
                    ).run(budget=_budget(max_horas))
                except KeyboardInterrupt:  # durante uma pausa
                    finished = False
        left = pending(ctx.db)
        reviews = ctx.db.scalar("SELECT COUNT(*) FROM divergencias WHERE situacao='revisar'")
    _table(
        "Releitura",
        [("Páginas lidas agora", read), ("Ainda pendentes", left), ("Divergências", reviews)],
    )
    if not finished:
        console.print("[yellow]Releitura pausada.[/yellow] Execute de novo para continuar.")
        raise typer.Exit(EXIT_PAUSED)


@app.command()
def dashboard() -> None:
    """Gera o painel visual em control/reports/dashboard.html. Abre sem internet."""
    with session() as ctx:
        relative = write_dashboard(ctx.storage, ctx.db, ctx.settings)
        console.print(f"Painel: {ctx.storage.path(relative)}", soft_wrap=True)


@app.command()
def pilot(
    sem_gravar: Annotated[
        bool, typer.Option("--sem-gravar", help="Mostra na tela, sem HD e sem relatório.")
    ] = False,
) -> None:
    """Extrai metadados factuais das estações do piloto e compara com as páginas."""

    def show(item: PilotItem) -> None:
        s = item.station
        if s is None:
            console.print(f"[red]falha[/red] {escape(item.url)}: {escape(item.error or '')}")
            return
        mark = "[green]ok[/green]" if not item.mismatches else "[red]divergente[/red]"
        name = s.nome.normalizado if s.nome else "?"
        opening = "; ".join(d.original for d in s.inauguracao) or "-"
        console.print(
            f"{mark} {s.codigo or 'sem código'} {escape(str(name))} ({s.uf}), "
            f"inauguração {escape(opening)}, {item.checked} valores conferidos"
        )
        for text in (*item.mismatches, *s.campos_nao_reconhecidos, *s.alertas):
            console.print(f"   [yellow]{escape(text)}[/yellow]")

    def execute(settings: Settings) -> list[PilotItem]:
        fetcher = Fetcher(settings)
        try:
            return run_pilot(fetcher, on_item=show)
        finally:
            fetcher.close()

    if sem_gravar:
        items = execute(load_settings())
    else:
        with session() as ctx:
            items = execute(ctx.settings)
            console.print(f"Relatório: {ctx.storage.path(save_pilot(ctx.storage, items))}")
    if any(i.error or i.mismatches for i in items):
        raise typer.Exit(1)


MaxHours = Annotated[
    float | None,
    typer.Option(
        "--max-horas",
        min=0.01,
        help="Encerra a sessão depois deste tempo, com pausas e quedas de internet incluídas.",
    ),
]


def _collect(
    ctx: Context, command: str, hours: float | None, limit: int | None, update: bool = False
) -> None:
    """Uma sessão de coleta, com andamento na tela e relatórios no fim."""
    limits = [f"{hours:g} h"] if hours else []
    limits += [f"{limit} recursos"] if limit else []
    console.print(
        f"Sessão de coleta, limite: {' ou '.join(limits) or 'até o fim da fila'}. Para parar "
        "com segurança, tecle Ctrl+C uma vez: a próxima sessão continua do mesmo ponto."
    )

    def on_wait(seconds: float, reason: str) -> None:
        console.print(f"[yellow]{escape(reason)}: {seconds:.0f} s[/yellow]")

    with crawling(ctx) as engine:
        result = collect_session(
            engine,
            command=command,
            seconds=hours * 3600 if hours else None,
            limit=limit,
            update=update,
            on_wait=on_wait,
        )
    _table("Conferência inicial", result.reconciliacao.rows())
    result.stats.interrupted = result.situacao == "interrompida"
    _show_run("Sessão de coleta", result.stats)
    if result.volume_fechado:
        console.print(f"Volume WARC fechado: {result.volume_fechado}")
    console.print("Atualizando os relatórios...")
    relative = write_report(ctx.storage, ctx.db, ctx.settings)
    board = write_dashboard(ctx.storage, ctx.db, ctx.settings)
    console.print(
        f"Relatório: {ctx.storage.path(relative)}\nPainel: {ctx.storage.path(board)}",
        soft_wrap=True,
    )
    if not result.finished:
        console.print(
            f"[yellow]Sessão encerrada: {result.detalhe}.[/yellow] Nada se perdeu. Para "
            "continuar: python -m memoria_ferroviaria resume"
        )
        raise typer.Exit(EXIT_PAUSED)
    if result.detalhe:
        console.print(f"[yellow]Fila concluída, com {result.detalhe}.[/yellow]")
    else:
        console.print("[green]Não há mais nada pendente dentro do escopo autorizado.[/green]")


@app.command()
def collect(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Só mostra o plano.")] = False,
    limit: Annotated[int | None, typer.Option(min=1, help="Máximo de recursos.")] = None,
    update: Annotated[
        bool, typer.Option("--update", help="Reverifica o que já foi coletado.")
    ] = False,
    max_horas: MaxHours = None,
) -> None:
    """Preserva os originais, em sessões. Exige coleta em massa habilitada e autorização."""
    if not dry_run:
        load_settings().require_bulk()  # recusa antes mesmo de tocar no HD ou no site
        with session() as ctx:
            _collect(ctx, "collect", max_horas, limit, update)
        return
    with session() as ctx, crawling(ctx) as engine:
        table = Table(title="Plano da coleta (nenhum acesso ao site)", title_justify="left")
        for column in ("Tipo", "Pendentes", "Com tamanho medido", "Soma medida", "Autorizado"):
            table.add_column(column)
        for row in engine.collection_plan():
            table.add_row(
                row["tipo"],
                str(row["n"]),
                str(row["com_tamanho"]),
                human_size(row["medido"]),
                "sim" if row["autorizado"] else "não",
            )
        console.print(table)
        blockers = ctx.settings.bulk_blockers()
        console.print(
            "Situação: "
            + (
                f"[yellow]bloqueada[/yellow] ({'; '.join(blockers)})"
                if blockers
                else "[green]liberada[/green]"
            )
        )


@app.command()
def resume(
    limit: Annotated[int | None, typer.Option(min=1, help="Máximo de recursos.")] = None,
    max_horas: MaxHours = None,
) -> None:
    """Retoma a última coleta ou inventário sem baixar de novo o que está íntegro."""
    with session() as ctx:
        if not ctx.settings.resume_enabled:
            raise MemoriaError("A retomada está desativada (RESUME_ENABLED=false).")
        last = ctx.db.scalar(
            "SELECT comando FROM execucoes WHERE comando IN "
            "('collect','inventory') ORDER BY id DESC LIMIT 1"
        )
        if last is None:
            console.print("Nenhuma execução anterior para retomar.")
        elif last == "collect":
            ctx.settings.require_bulk()
            _collect(ctx, "resume", max_horas, limit)
        else:
            _resume_inventory(ctx, max_horas, limit)


def _resume_inventory(ctx: Context, hours: float | None, limit: int | None) -> None:
    with crawling(ctx) as engine:
        parts, released = engine.recover()
        console.print(f"Parciais descartados: {parts}. Recursos devolvidos à fila: {released}.")
        waiting = ctx.db.scalar(
            "SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND (estado=? OR (estado=? "
            "AND tentativas<?))",
            (State.DISCOVERED, State.ERROR, ctx.settings.retry_times),
        )
        if not waiting:
            console.print(
                "O inventário já terminou: não há o que retomar, e o site não foi acessado. "
                "A coleta tem comando próprio: collect."
            )
            return
        engine.limit_time(_budget(hours))
        _show_run("Inventário retomado", engine.inventory(limit or 20))


@app.command()
def process(
    force: Annotated[bool, typer.Option("--force", help="Reprocessa tudo.")] = False,
) -> None:
    """Gera as camadas Silver e Gold a partir da Bronze."""
    with session() as ctx:
        stats = process_pages(ctx.storage, ctx.db, force=force)
        tables = build_gold(ctx.storage, ctx.db)
        _table(
            "Processamento",
            [
                ("Estações processadas", stats.stations),
                ("Outras páginas", stats.other_pages),
                ("Já em dia", stats.skipped),
                ("Falhas", len(stats.failures)),
                *((f"Gold: {name}", rows) for name, rows in tables.items()),
            ],
        )
        for failure in stats.failures:
            console.print(f"[red]{escape(failure)}[/red]")
        if stats.failures:
            raise typer.Exit(1)


@app.command()
def validate() -> None:
    """Confere SHA-256, banco de controle, Silver e Gold. Não altera nada."""
    with session() as ctx:
        report = validate_archive(ctx.storage, ctx.db)
    _table(
        "Validação do acervo",
        [
            ("Arquivos conferidos", report.files_checked),
            ("Volume conferido", human_size(report.bytes_checked)),
            ("Problemas", len(report.problems)),
            ("Observações", len(report.notes)),
        ],
    )
    for text in report.problems:
        console.print(f"[red]{escape(text)}[/red]")
    for text in report.notes:
        console.print(f"[yellow]{escape(text)}[/yellow]")
    if not report.ok:
        raise typer.Exit(1)


@app.command()
def reconciliar() -> None:
    """Confere todo o acervo depois de uma queda e corrige o que ficou pela metade, sem o site."""
    with session() as ctx:
        engine = Engine(ctx.settings, ctx.storage, ctx.db, None)
        result = reconcile(engine, full=True)
    _table("Reconciliação", result.rows())
    for path in result.a_baixar_de_novo:
        console.print(f"[yellow]Será baixado de novo: {escape(path)}[/yellow]")


@app.command("backup-db")
def backup_db() -> None:
    """Copia o banco de controle para control/backups, com conferência e SHA-256."""
    with session() as ctx:
        relative = recovery.backup(ctx.storage, ctx.db)
        console.print(f"[green]Backup conferido:[/green] {ctx.storage.path(relative)}")


@app.command("restore-db")
def restore_db(
    arquivo: Annotated[str, typer.Argument(help="Cópia em control/backups ou checkpoints.")],
    confirmar: Annotated[bool, typer.Option("--confirmar", help="Dispensa a pergunta.")] = False,
) -> None:
    """Ativa uma cópia do banco. O banco atual é guardado em control/backups, nunca apagado."""
    with storage_session() as (_, storage):
        relative = recovery.locate(storage, arquivo)
        copy = recovery.check_copy(storage, relative)
        _table(f"Cópia íntegra: {relative}", list(recovery.counts(copy).items()))
        copy.close()
        if not confirmar and typer.prompt("Usar esta cópia? Digite SIM").strip().upper() != "SIM":
            console.print("Nada foi alterado.")
            raise typer.Exit(1)
        replaced = recovery.restore(storage, relative)
        console.print("[green]Cópia ativada.[/green]")
        if replaced:
            console.print(f"O banco anterior foi guardado em {storage.path(replaced)}")


@app.command("rebuild-db")
def rebuild_db(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Só simula e compara.")] = False,
    output: Annotated[
        str, typer.Option("--output", help="Nome do novo banco, gravado em control/backups.")
    ] = "",
    base: Annotated[
        str, typer.Option("--base", help="Backup de onde vêm o inventário e as decisões.")
    ] = "",
) -> None:
    """Refaz o banco pelos arquivos preservados. Nunca altera o banco em uso."""
    if dry_run == bool(output):
        raise MemoriaError("Use --dry-run para simular ou --output <novo_banco> para gravar.")
    with storage_session() as (settings, storage):
        source = recovery.locate(storage, base) if base else None
        result = recovery.rebuild(storage, settings, output or None, source, console.print)
        saved = storage.path(result.saida) if result.saida else None
    table = Table(title="Reconstrução do banco", title_justify="left")
    for column in ("Item", "Banco em uso", "Reconstruído"):
        table.add_column(column)
    for name, value in result.contagens.items():
        table.add_row(name, str(result.atuais.get(name, "-")), str(value))
    console.print(table)
    missing = len(result.faltam_no_reconstruido)
    console.print(f"Versões do banco em uso que os arquivos não recuperam: {missing}")
    for text in result.avisos[:50]:
        console.print(f"[yellow]{escape(text)}[/yellow]")
    for text in result.problemas:
        console.print(f"[red]{escape(text)}[/red]")
    if source is None:
        console.print(
            "Sem --base, o inventário do que ainda não foi coletado, as decisões e o histórico "
            "não voltam. Veja docs/RECOVERY.md."
        )
    if saved:
        console.print(
            f"Novo banco: {saved}\nO banco em uso não foi alterado. Para ativar o novo: "
            f"python -m memoria_ferroviaria restore-db {saved.name}",
            soft_wrap=True,
        )
    else:
        console.print("Simulação: nada foi gravado.")
    if not result.ok:
        raise typer.Exit(1)


def _overview() -> dict:
    """Panorama que nunca falha: sem HD ou com outra execução em curso, diz o que se sabe."""
    settings = load_settings()
    known = {"versao": __version__, "coleta_liberada": not settings.bulk_blockers()}
    try:
        with session() as ctx:
            return overview(ctx.storage, ctx.db, ctx.settings)
    except AlreadyRunning as exc:
        saved = read_progress(settings.data_root) or {}
        return {**saved, **known, "hd_conectado": True, "em_execucao": True, "mensagem": str(exc)}
    except MemoriaError as exc:
        connected = StorageManager(settings).marker_path.exists()
        return {**known, "hd_conectado": connected, "em_execucao": False, "mensagem": str(exc)}


@app.command()
def panorama(
    como_json: Annotated[bool, typer.Option("--json", help="Para o menu do Windows.")] = False,
) -> None:
    """Resumo do inventário, da preservação e das sessões."""
    data = _overview()
    if como_json:
        print(json.dumps(data))  # só ASCII: o PowerShell 5.1 lê sem depender da codificação
        return
    if data["mensagem"]:
        console.print(f"[yellow]{escape(data['mensagem'])}[/yellow]")
    if "preservaveis" not in data:
        raise typer.Exit(1)
    last, left = data["ultima_sessao"], data["segundos_restantes"]
    _table(
        "Panorama",
        [
            ("Inventário", f"{data['paginas_lidas']} de {data['paginas_total']} páginas lidas"),
            ("Preservação", f"{data['preservados']} de {data['preservaveis']} recursos"),
            ("Arquivos no HD", f"{data['arquivos']} ({human_size(data['bytes_arquivos'])})"),
            ("Pendentes", data["pendentes"]),
            ("Erros / quarentena", f"{data['erros']} / {data['quarentena']}"),
            ("Já não existem no site", data["inexistentes"]),
            ("Páginas à espera da Silver", data["paginas_a_processar"]),
            ("Sessões de coleta", data["sessoes"]),
            ("Tempo acumulado", f"{data['segundos_acumulados'] / 3600:.1f} h"),
            (
                "Tempo restante (estimativa)",
                f"{left / 3600:.0f} h, pelo {data['base_do_restante']}" if left else "-",
            ),
            (
                "Última atividade",
                f"{last['comando']}, {last['inicio']}, {last['situacao']}" if last else "nenhuma",
            ),
            ("Espaço livre", human_size(data["bytes_livres"])),
            ("Coleta", "liberada" if data["coleta_liberada"] else "BLOQUEADA"),
        ],
    )


@app.command()
def espaco() -> None:
    """Espaço do HD e o que o projeto ocupa, por pasta."""
    with session() as ctx:
        total = ctx.storage.manager.probe.total_bytes(ctx.storage.root)
        free = ctx.storage.free_bytes()
        used = []
        for folder in sorted(p for p in ctx.storage.root.iterdir() if p.is_dir()):
            size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
            used.append((folder.name, human_size(size)))
    _table(
        "Espaço no HD",
        [
            ("Capacidade", human_size(total)),
            ("Livre", f"{human_size(free)} ({free / total:.0%})"),
            ("Mínimo para gravar", f"{ctx.settings.min_free_space_gb:g} GB"),
            *used,
        ],
    )


@app.command()
def pendencias(
    limite: Annotated[int, typer.Option(min=1, help="Endereços mostrados por grupo.")] = 20,
) -> None:
    """Erros, quarentena, tentativas esgotadas e o que ainda falta. Não acessa o site."""
    with session() as ctx:
        waiting = ctx.db.query(
            "SELECT tipo, COUNT(*) AS n FROM recursos WHERE estado IN (?,?) GROUP BY tipo",
            (State.DISCOVERED, State.INVENTORIED),
        )
        problems = ctx.db.query(
            "SELECT url, estado, ultimo_erro, tentativas FROM recursos WHERE estado IN (?,?) "
            "ORDER BY estado, url",
            (State.ERROR, State.QUARANTINED),
        )
        failures = ctx.db.scalar("SELECT COUNT(*) FROM falhas_extracao WHERE situacao='pendente'")
        reviews = ctx.db.scalar("SELECT COUNT(*) FROM divergencias WHERE situacao='revisar'")
        tries = ctx.settings.retry_times
    _table(
        "Pendências",
        [
            *((f"À espera da coleta: {r['tipo']}", r["n"]) for r in waiting),
            ("Com erro ou em quarentena", len(problems)),
            ("Falhas de extração pendentes", failures),
            ("Divergências para revisar", reviews),
        ],
    )
    for row in problems[:limite]:
        spent = "; tentativas esgotadas" if row["tentativas"] >= tries else ""
        reason = " ".join((row["ultimo_erro"] or "").split())
        console.print(
            f"[{row['estado']}] {row['url']}: {reason}{spent}",
            markup=False,
            soft_wrap=True,
        )
    if len(problems) > limite:
        console.print(f"... e mais {len(problems) - limite}. Use --limite para ver todos.")


@app.command()
def prontidao() -> None:
    """Condições para começar a coleta autorizada."""
    with session() as ctx:
        rows = readiness.readiness(ctx.storage, ctx.db, ctx.settings)
        full = ctx.storage.path(readiness.REPORT)
    table = Table(title="Prontidão para a preservação", title_justify="left")
    for column in ("Condição", "Situação", "Detalhe"):
        table.add_column(column, overflow="fold")
    styles = {readiness.OK: "green", readiness.WARN: "yellow", readiness.MISSING: "red"}
    for name, state, detail in rows:
        table.add_row(name, f"[{styles[state]}]{state}[/{styles[state]}]", Text(detail))
    console.print(table)
    technical = all(state != readiness.MISSING for _, state, _ in rows[:-1])
    authorized = rows[-1][1] == readiness.OK
    if technical and authorized:
        console.print("[green]Pronto para coletar.[/green]")
    elif technical:
        console.print("[yellow]Pronto do lado técnico. Falta a autorização registrada.[/yellow]")
    else:
        console.print("[red]Ainda há pendência técnica: veja a tabela.[/red]")
    if full.exists():
        console.print(f"Relatório completo: {full}", soft_wrap=True)


@app.command()
def simular(
    manter: Annotated[
        bool, typer.Option("--manter", help="Não apaga a pasta da simulação no fim.")
    ] = False,
) -> None:
    """Ensaia a coleta inteira com um site inventado, só neste computador, sem o site real."""
    with storage_session() as (settings, storage):
        name = f"simulacao-{stamp()}"
        base = storage.path(f"temp/{name}")
        with storage.guarded():
            storage.ensure_space(1024**3)
            base.mkdir()
        # Os eventos entre estes dois registros são do acervo inventado, não do verdadeiro.
        log("simulacao_iniciada", pasta=storage.relative(base))
        outcome = Rehearsal(
            base, settings, storage.manager.probe, on_step=lambda text: console.print(f"- {text}")
        ).run()
        log("simulacao_encerrada", aprovada=outcome.ok)
        relative = f"control/reports/{name}.md"
        storage.write_text(relative, as_markdown(outcome))
        passed = sum(c.ok for c in outcome.checks)
        storage.write_json(
            relative.replace(".md", ".json"),
            {
                "versao": __version__,
                "gerado_em": now_iso(),
                "aprovada": outcome.ok,
                "verificacoes": len(outcome.checks),
                "sessoes": outcome.sessoes,
                "numeros": outcome.numeros,
                "detalhes": [vars(c) for c in outcome.checks],
            },
        )
        if outcome.ok and not manter:
            with storage.guarded():
                shutil.rmtree(base)
        report_path = storage.path(relative)
    _table("Simulação", [*outcome.numeros.items(), ("Duração", f"{outcome.segundos:.0f} s")])
    for check in outcome.checks:
        if not check.ok:
            console.print(f"[red]{escape(check.etapa)}: {escape(check.nome)}[/red]")
    console.print(f"{passed} de {len(outcome.checks)} verificações aprovadas.")
    console.print(f"Relatório: {report_path}", soft_wrap=True)
    if not outcome.ok or manter:
        console.print(f"Pasta da simulação: {base}", soft_wrap=True)
    if not outcome.ok:
        raise typer.Exit(1)


@app.command()
def status() -> None:
    """Mostra o andamento e o espaço em disco."""
    with session() as ctx:
        data = summarize(ctx.storage, ctx.db, ctx.settings)
    speed, eta = data["recursos_por_minuto"], data["estimativa_segundos"]
    _table(
        "Situação do acervo",
        [
            ("URLs descobertas", data["urls_descobertas"]),
            ("Referências externas", data["referencias_externas"]),
            ("Recursos coletados", data["recursos_coletados"]),
            ("Recursos pendentes", data["recursos_pendentes"]),
            ("Downloads com erro", data["com_erro"]),
            ("Inexistentes no site", data["inexistentes"]),
            ("Em quarentena", data["em_quarentena"]),
            (
                "Páginas processadas / estações",
                f"{data['paginas_processadas']} / {data['estacoes']}",
            ),
            ("Volume armazenado", human_size(data["bytes_armazenados"])),
            ("Espaço restante", human_size(data["bytes_livres"])),
            ("Velocidade média da coleta", f"{speed:.1f} recursos/min" if speed else "sem dados"),
            (
                "Estimativa de conclusão",
                f"cerca de {eta / 3600:.1f} h para o que já foi descoberto (estimativa)"
                if eta
                else "dados insuficientes",
            ),
        ],
    )


@app.command()
def report() -> None:
    """Grava um relatório em control/reports."""
    with session() as ctx:
        relative = write_report(ctx.storage, ctx.db, ctx.settings)
        console.print(f"Relatório: {ctx.storage.path(relative)}")


@app.command()
def reclassificar() -> None:
    """Classifica o que for possível sem o site e anota as páginas a reler no futuro."""
    with session() as ctx:
        ctx.db.checkpoint()
        refreshed = refresh_facts(ctx.db)
        result = {"fichas_reinterpretadas": refreshed, **reclassify(ctx.db)}
        images = classify_images(ctx.db)
    _table("Reclassificação local", [(k.replace("_", " "), v) for k, v in result.items()])
    _table(
        "Imagens por evidência",
        [
            (f"{r['situacao']}: {r['classe']} {r['confianca']}".strip(), r["n"])
            for r in images["linhas"]
        ],
    )


@app.command()
def amostrar(
    semente: Annotated[int, typer.Option(help="Semente do sorteio.")] = SEED,
    so_sortear: Annotated[
        bool, typer.Option("--so-sortear", help="Registra a amostra, sem acessar o site.")
    ] = False,
) -> None:
    """Sorteia a amostra estratificada e mede os tamanhos com HEAD, em blocos com pausas."""
    with session() as ctx:
        ctx.db.checkpoint()
        sizes = draw(ctx.db, semente)
        _table(f"Amostra da semente {semente}", list(sizes.items()))
        if so_sortear:
            return
        with crawling(ctx) as engine:
            while (stats := engine.measure_sample(semente, ctx.settings.inventory_limit_max)) and (
                stats.processed and not stats.interrupted
            ):
                time.sleep(ctx.settings.inventory_pause_seconds)
    console.print("Amostra medida." if not stats.interrupted else "Interrompido: repita o comando.")


@app.command()
def qualidade() -> None:
    """Grava o relatório de qualidade dos dados em JSON e CSV. Não acessa o site."""
    with session() as ctx:
        summary, as_json, as_csv = write_quality(ctx.storage, ctx.db)
        paths = [ctx.storage.path(as_json), ctx.storage.path(as_csv)]
    _table("Qualidade dos dados", [(k.replace("_", " "), v) for k, v in summary.items()])
    console.print(f"Resumo: {paths[0]}\nOcorrências: {paths[1]}", soft_wrap=True)


@app.command()
def diagnostico(
    comparar: Annotated[
        str, typer.Option(help="Backup em control/backups, para a tabela de antes e depois.")
    ] = "",
) -> None:
    """Audita o inventário e grava relatórios, CSV, planilha e painel. Não acessa o site."""
    with session() as ctx:
        baseline = (
            ControlDB.snapshot(ctx.storage, f"control/backups/{comparar}") if comparar else None
        )
        result = diagnose(ctx.storage, ctx.db, ctx.settings, baseline)
        paths = write_diagnosis(ctx.storage, result)
        paths.append(
            str(ctx.storage.path(write_dashboard(ctx.storage, ctx.db, ctx.settings, result)))
        )
    _table(
        "Diagnóstico do inventário",
        [(f"{r['grupo']}: {r['indicador']}", r["valor"]) for r in indicators(result)],
    )
    console.print("Arquivos gerados:\n" + "\n".join(paths), soft_wrap=True)


@app.command("estimate")
def estimate_command() -> None:
    """Estima o tamanho do acervo. Usa só o que já foi inventariado; não acessa o site."""
    with session() as ctx:
        items = estimate(ctx.db, ctx.settings, ctx.storage)
        free = ctx.storage.free_bytes()
    styles = {MEASURED: "green", ESTIMATED: "yellow"}
    table = Table(title="Estimativa do acervo", title_justify="left")
    for column in ("Item", "Situação", "Mínimo", "Provável", "Máximo", "Base"):
        table.add_column(column, overflow="fold")
    group = None
    for item in items:
        if group is not None and item.grupo != group:
            table.add_section()
        group = item.grupo
        style = styles.get(item.situacao, "dim")
        table.add_row(
            Text(item.nome),
            f"[{style}]{item.situacao}[/{style}]",
            *(Text(text) for text in item.scenarios()),
            Text(item.base),
        )
    console.print(table)
    console.print(f"Espaço livre no HD (medido): {human_size(free)}")
    console.print(
        "Estimativas trazem intervalo de 95% e supõem amostra sorteada. O que está como "
        "desconhecido não tem amostra suficiente."
    )


@warc_app.command("fechar")
def warc_close() -> None:
    """Fecha o volume em uso e registra o SHA-256 dele."""
    with session() as ctx:
        name = WarcRecorder(ctx.settings, ctx.storage, ctx.db).close_volume()
    console.print(f"Volume fechado: {name}" if name else "Não há volume em uso.")


@warc_app.command("indexar")
def warc_index() -> None:
    """Gera o índice CDXJ, usado para navegar offline com o pywb."""
    with session() as ctx:
        relative, count = WarcRecorder(ctx.settings, ctx.storage, ctx.db).write_index()
        console.print(f"Índice com {count} capturas: {ctx.storage.path(relative)}")


@warc_app.command("conferir")
def warc_check() -> None:
    """Percorre o acervo só com o índice e os volumes, como na navegação offline."""
    with session() as ctx:
        WarcRecorder(ctx.settings, ctx.storage, ctx.db).write_index()
        result = check_replay(ctx.storage)
    _table(
        "Navegação offline",
        [
            ("Capturas", result.capturas),
            ("Páginas abertas", result.paginas),
            ("Links internos seguidos", result.vinculos),
            ("Destinos ainda não preservados", len(result.fora_do_acervo)),
            ("Problemas", len(result.problemas)),
        ],
    )
    for text in result.problemas:
        console.print(f"[red]{escape(text)}[/red]")
    if result.problemas:
        raise typer.Exit(1)


@warc_app.command("extrair")
def warc_extract(url: Annotated[str, typer.Argument(help="Endereço original.")]) -> None:
    """Recupera um arquivo a partir do WARC e confere o SHA-256."""
    with session() as ctx:
        relative, sha = WarcRecorder(ctx.settings, ctx.storage, ctx.db).extract(url)
        console.print(f"Recuperado em {ctx.storage.path(relative)} (SHA-256 {sha})")


@app.command("import-backup")
def import_backup_command(
    pasta: Annotated[Path, typer.Argument(help="Pasta com a cópia do site (só leitura).")],
    autorizacao: Annotated[str, typer.Option(help="Quem autorizou, como e quando.")],
) -> None:
    """Importa um backup entregue pelo responsável pelo site."""
    with session() as ctx, crawling(ctx) as engine:
        _show_run("Importação de backup", import_backup(engine, pasta, autorizacao))


@app.command("export-station")
def export_station_command(
    chave: Annotated[str, typer.Argument(help="Código (SP-0839) ou id interno.")],
) -> None:
    """Exporta uma pasta autossuficiente de uma estação, com as mídias coletadas."""
    with session() as ctx:
        relative, copied, missing = export_station(ctx.storage, ctx.db, chave)
        console.print(
            f"Exportado em {ctx.storage.path(relative)}: {copied} mídias copiadas, "
            f"{missing} ainda não coletadas."
        )


def main() -> None:
    # Saída redirecionada no PowerShell usa cp1252 e falharia com alguns caracteres.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        app(standalone_mode=True)
    except MemoriaError as exc:
        console.print(f"[bold red]Erro:[/bold red] {escape(str(exc))}")
        sys.exit(2)
    except KeyboardInterrupt:
        console.print("[yellow]Interrompido pelo usuário.[/yellow]")
        sys.exit(130)
