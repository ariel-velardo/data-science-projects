"""Números de andamento. Medidas e estimativas ficam sempre em campos separados."""

from dataclasses import asdict

from memoria_ferroviaria.config.settings import Settings
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.inventory.census import summary_rows, take_census
from memoria_ferroviaria.inventory.estimate import MIN_SAMPLE, as_dicts, estimate
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import human_size, now_iso, stamp


def stored_bytes(storage: Storage, db: ControlDB) -> int:
    """Bronze pelo banco (são muitos arquivos); o resto, lido do disco."""
    bronze = db.scalar(
        "SELECT COALESCE(SUM(tamanho), 0) FROM (SELECT DISTINCT caminho, tamanho FROM versoes)"
    )
    warc = db.scalar("SELECT COALESCE(SUM(comprimento), 0) FROM warc_registros")
    skip = storage.path("bronze")
    with storage.guarded():
        others = sum(
            p.stat().st_size
            for folder in storage.root.iterdir()
            if folder != skip
            for p in ([folder] if folder.is_file() else folder.rglob("*"))
            if p.is_file()
        )
    return bronze + warc + others


def summarize(storage: Storage, db: ControlDB, settings: Settings) -> dict:
    states = dict(db.query("SELECT estado, COUNT(*) FROM recursos GROUP BY estado"))
    total = sum(states.values())
    external = states.get(State.EXTERNAL, 0)
    pending = states.get(State.DISCOVERED, 0) + states.get(State.INVENTORIED, 0)
    speed = db.query(
        "SELECT SUM(recursos) AS n, SUM(segundos) AS s, SUM(bytes) AS b FROM execucoes "
        "WHERE comando='collect' AND segundos > 0"
    )[0]
    n, seconds, size = speed["n"] or 0, speed["s"] or 0, speed["b"] or 0
    # Sem inventário completo, a fila ainda cresce e a previsão vale só para o já descoberto.
    eta = pending * seconds / n if n >= MIN_SAMPLE and pending else None
    return {
        "urls_descobertas": total - external,
        "referencias_externas": external,
        "estados": states,
        "recursos_coletados": states.get(State.COLLECTED, 0),
        "recursos_pendentes": pending,
        "com_erro": states.get(State.ERROR, 0),
        "inexistentes": states.get(State.MISSING, 0),
        "em_quarentena": states.get(State.QUARANTINED, 0),
        "paginas_processadas": db.scalar("SELECT COUNT(*) FROM processados WHERE erro IS NULL"),
        "estacoes": db.scalar("SELECT COUNT(*) FROM processados WHERE categoria='estacao'"),
        "bytes_armazenados": stored_bytes(storage, db),
        "bytes_livres": storage.free_bytes(),
        "recursos_por_minuto": n / seconds * 60 if seconds else None,
        "bytes_por_segundo": size / seconds if seconds else None,
        "estimativa_segundos": eta,
    }


def write_report(storage: Storage, db: ControlDB, settings: Settings) -> str:
    data = summarize(storage, db, settings)
    items = estimate(db, settings, storage)
    census = take_census(db)
    errors = db.query(
        "SELECT url, estado, status_http, ultimo_erro, tentativas FROM recursos WHERE estado IN "
        "(?,?,?) ORDER BY estado, url LIMIT 500",
        (State.ERROR, State.MISSING, State.QUARANTINED),
    )
    runs = db.query("SELECT * FROM execucoes ORDER BY id DESC LIMIT 20")
    lines = [
        "# Relatório do acervo",
        "",
        f"Gerado em {now_iso()}.",
        "",
        "## Situação (valores medidos)",
        "",
        f"- URLs internas descobertas: {data['urls_descobertas']}",
        f"- Referências externas (não coletadas): {data['referencias_externas']}",
        f"- Coletados: {data['recursos_coletados']}; pendentes: {data['recursos_pendentes']}",
        f"- Erros: {data['com_erro']}; inexistentes: {data['inexistentes']}; "
        f"quarentena: {data['em_quarentena']}",
        f"- Estações na Silver: {data['estacoes']}",
        f"- Ocupado no HD pelo projeto: {human_size(data['bytes_armazenados'])}; "
        f"livre: {human_size(data['bytes_livres'])}",
        "",
        "## Conteúdo identificado (valores medidos no que já foi lido)",
        "",
        *(f"- {name}: {value}" for name, value in summary_rows(census, items)),
        "",
        "## Dimensionamento",
        "",
        "| Item | Situação | Mínimo | Provável | Máximo | Base |",
        "|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {q.nome} | {q.situacao} | {' | '.join(q.scenarios())} | {q.base or '-'} |"
        for q in items
    ]
    lines += [
        "",
        "Medido: contado ou lido. Estimado: extrapolado de amostra sorteada, com intervalo de 95%. "
        "Desconhecido: falta amostra.",
        "",
        "## Problemas",
        "",
    ]
    lines += [
        f"- [{e['estado']}] {e['url']}: {e['ultimo_erro']} ({e['tentativas']} tentativas)"
        for e in errors
    ] or ["Nenhum."]
    lines += [
        "",
        "## Últimas execuções",
        "",
        "| Comando | Início | Situação | Recursos |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {r['comando']} | {r['inicio']} | {r['situacao']} | {r['recursos']} |" for r in runs
    ]
    relative = f"control/reports/acervo-{stamp()}.md"
    storage.write_text(relative, "\n".join(lines) + "\n")
    storage.write_json(
        relative.replace(".md", ".json"),
        {**data, "censo": asdict(census), "estimativa": as_dicts(items)},
    )
    return relative
