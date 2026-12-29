"""Estimativa progressiva do acervo, separando o medido, o estimado e o desconhecido.

- Medido: contado ou lido no que já foi acessado.
- Estimado: extrapolado de uma amostra SORTEADA com pelo menos MIN_SAMPLE itens. Traz intervalo de
  95% e a base do cálculo.
- Desconhecido: falta amostra. Nenhum número é apresentado.

A amostra precisa ser sorteada (inventory --sortear): a ordem normal de visita começa pelos índices
e daria médias erradas.
"""

import math
from dataclasses import asdict, dataclass
from statistics import fmean, stdev

from memoria_ferroviaria.config.settings import Settings, WarcMode
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import DB_RELATIVE, ControlDB, State
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import human_size

MIN_SAMPLE = 30
MEASURED, ESTIMATED, UNKNOWN = "medido", "estimado", "desconhecido"
# Cabeçalhos por item, já comprimidos: 843 bytes medidos em captura sintética, com folga.
WARC_OVERHEAD = 1000
_GONE = (State.MISSING, State.IGNORED, State.REDIRECTED, State.BLOCKED, State.EXTERNAL)


@dataclass
class Quantity:
    grupo: str
    nome: str
    situacao: str
    valor: float | None = None
    minimo: float | None = None
    maximo: float | None = None
    unidade: str = "itens"
    base: str = ""

    def text(self) -> str:
        if self.valor is None:
            return "-"
        main = _format(self.valor, self.unidade)
        if self.minimo is None or self.maximo is None:
            return main
        return f"{main} (entre {_format(self.minimo, self.unidade)} e " + (
            f"{_format(self.maximo, self.unidade)})"
        )

    def scenarios(self) -> tuple[str, str, str]:
        """Mínimo, provável e máximo. Valor medido aparece só na coluna do meio."""
        if self.valor is None:
            return "-", "-", "-"
        main = _format(self.valor, self.unidade)
        if self.minimo is None or self.maximo is None:
            return "-", main, "-"
        return _format(self.minimo, self.unidade), main, _format(self.maximo, self.unidade)


def _decimal(value: float, places: int) -> str:
    return f"{value:.{places}f}".replace(".", ",")


def _format(value: float, unit: str) -> str:
    if unit == "bytes":
        return human_size(value)
    if unit == "%":
        return f"{_decimal(value, 2)}%"
    if unit == "segundos":
        hours = value / 3600
        if hours < 1:
            return f"{value / 60:.0f} min"
        return f"{_decimal(hours / 24, 1)} dias" if hours >= 48 else f"{_decimal(hours, 1)} h"
    return f"{value:,.0f}".replace(",", ".")


@dataclass
class _Mean:
    n: int
    mean: float
    margin: float  # metade do intervalo de 95%

    @classmethod
    def of(cls, values: list[float]) -> "_Mean":
        n = len(values)
        spread = 1.96 * stdev(values) / math.sqrt(n) if n > 1 else 0.0
        return cls(n, fmean(values) if n else 0.0, spread)

    @property
    def enough(self) -> bool:
        return self.n >= MIN_SAMPLE

    @property
    def low(self) -> float:
        return max(0.0, self.mean - self.margin)

    @property
    def high(self) -> float:
        return self.mean + self.margin


def wilson(hits: int, n: int) -> tuple[float, float]:
    z = 1.96
    p, z2 = hits / n, z * z
    center = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0.0, center - half), min(1.0, center + half)


def _role(row) -> str:
    if row["tipo"] == urls.IMAGE:
        return {"decorativa": "decoracao", "miniatura": "miniatura"}.get(
            urls.image_role(row["url"]), "fotografia"
        )
    return row["tipo"]


LABELS = {
    "pagina": "Páginas",
    "fotografia": "Fotografias, mapas e recortes",
    "miniatura": "Miniaturas",
    "decoracao": "Imagens de decoração",
    "documento": "Documentos",
    "outro": "Outros arquivos",
}


def estimate(db: ControlDB, settings: Settings, storage: Storage | None = None) -> list[Quantity]:
    """`storage` acrescenta o banco de dados e o percentual do HD."""
    marks = ",".join("?" * len(_GONE))
    rows = [
        dict(r)
        for r in db.query(
            "SELECT id, url, tipo, estado, categoria, origem_id, tamanho_informado, tamanho_gzip, "
            "tentativas, "
            f"sorteado FROM recursos WHERE estado NOT IN ({marks})",
            _GONE,
        )
    ]
    for row in rows:
        row["papel"] = _role(row)
    known = {role: [r for r in rows if r["papel"] == role] for role in LABELS}
    pages = known["pagina"]
    seen = [p for p in pages if p["categoria"]]
    # Página recusada ou sem resposta em todas as tentativas não será lida: não conta como pendente.
    given_up = sum(
        p["estado"] == State.ERROR and p["tentativas"] >= settings.retry_times for p in pages
    )
    pending = len(pages) - len(seen) - given_up
    sample = [p for p in seen if p["sorteado"]]
    complete = bool(seen) and pending == 0

    out: list[Quantity] = []
    totals: dict[str, tuple[float, float, float] | None] = {}

    # ------------------------------------------------------------- quantidades
    def discovered_by(page_ids: set[int], role: str) -> dict[int, int]:
        counts = dict.fromkeys(page_ids, 0)
        for item in known[role]:
            if item["origem_id"] in counts:
                counts[item["origem_id"]] += 1
        return counts

    sample_ids = {p["id"] for p in sample}
    new_pages = _Mean.of([float(v) for v in discovered_by(sample_ids, "pagina").values()])
    pages_total: tuple[float, float, float] | None = None
    if complete:
        pages_total = (len(pages),) * 3
    elif new_pages.enough and new_pages.high < 0.9:
        # Cada página pendente revela r novas, que revelam r² etc.: pendentes / (1 - r).
        def grow(r: float) -> float:
            return len(seen) + pending / (1 - r)

        pages_total = (grow(new_pages.mean), grow(new_pages.low), grow(new_pages.high))
    totals["pagina"] = pages_total

    out.append(Quantity("Quantidades", "Páginas descobertas", MEASURED, len(pages),
                        base=f"{len(seen)} já lidas"))  # fmt: skip
    out.append(_total("Páginas no site", pages_total, complete, new_pages, sample))

    stations = sum(p["categoria"] == "estacao" for p in seen)
    listed = db.scalar(
        "SELECT COUNT(*) FROM (SELECT DISTINCT CASE WHEN url<>'' THEN url ELSE "
        "nome||'|'||companhia||'|'||linha END FROM entradas_indice)"
    )
    out.append(Quantity("Quantidades", "Estações com página já lida", MEASURED, stations))
    out.append(Quantity("Quantidades", "Estações citadas nos índices já lidos", MEASURED, listed,
                        base="inclui as que não têm página"))  # fmt: skip
    if complete:
        station_total = Quantity("Quantidades", "Estações com página", MEASURED, stations,
                                 base="todas as páginas descobertas foram lidas")  # fmt: skip
    elif pages_total and len(sample) >= MIN_SAMPLE:
        hits = sum(p["categoria"] == "estacao" for p in sample)
        low, high = wilson(hits, len(sample))
        station_total = Quantity(
            "Quantidades", "Estações com página", ESTIMATED,
            stations + (pages_total[0] - len(seen)) * hits / len(sample),
            stations + (pages_total[1] - len(seen)) * low,
            stations + (pages_total[2] - len(seen)) * high,
            base=f"{hits} de {len(sample)} páginas sorteadas são estações",
        )  # fmt: skip
    else:
        station_total = Quantity("Quantidades", "Estações com página", UNKNOWN,
                                 base=_missing(len(sample), pages_total))  # fmt: skip
    out.append(station_total)

    for role in ("fotografia", "miniatura", "documento", "outro", "decoracao"):
        found = len(known[role])
        if role in {"fotografia", "documento"}:
            out.append(Quantity("Quantidades", f"{LABELS[role]}: já descobertos", MEASURED, found))
        per_page = _Mean.of([float(v) for v in discovered_by(sample_ids, role).values()])
        if complete:
            totals[role] = (found,) * 3
        elif pages_total and per_page.enough:
            totals[role] = tuple(
                found + (total - len(seen)) * rate
                for total, rate in zip(
                    pages_total, (per_page.mean, per_page.low, per_page.high), strict=True
                )
            )
        else:
            totals[role] = None
        if role in {"fotografia", "documento"}:
            out.append(_total(f"{LABELS[role]}: no site", totals[role], complete, per_page, sample))

    # ---------------------------------------------------------------- tamanhos
    volumes: dict[str, tuple[float, float, float] | None] = {}
    for role, label in LABELS.items():
        items = [r for r in known[role] if r["tamanho_informado"] is not None]
        drawn = [r for r in items if r["sorteado"]] or []
        measured_all = bool(known[role]) and len(items) == len(known[role])
        sizes = _Mean.of([float(r["tamanho_informado"]) for r in drawn])
        if items:
            average = fmean(r["tamanho_informado"] for r in items)
            out.append(Quantity("Tamanhos", f"{label}: tamanho médio", MEASURED, average,
                                unidade="bytes", base=f"média de {len(items)} medidos, "
                                f"{len(drawn)} sorteados"))  # fmt: skip
        elif known[role]:
            out.append(Quantity("Tamanhos", f"{label}: tamanho médio", UNKNOWN,
                                base="nenhum medido"))  # fmt: skip
        volumes[role] = _volume(totals[role], items, sizes, measured_all)

    measured_bytes = sum(r["tamanho_informado"] or 0 for r in rows)
    out.append(Quantity("Armazenamento", "Soma do que já foi medido", MEASURED, measured_bytes,
                        unidade="bytes"))  # fmt: skip
    lacking = [LABELS[role].lower() for role, volume in volumes.items() if volume is None]
    bronze = None if lacking else tuple(sum(v[i] for v in volumes.values()) for i in range(3))
    everything_measured = complete and all(r["tamanho_informado"] is not None for r in rows)
    out.append(
        _range("Armazenamento", "Arquivos originais (Bronze)", bronze, "bytes",
               "todos medidos" if everything_measured else "médias sorteadas x quantidades",
               f"falta amostra de: {', '.join(lacking)}", exact=everything_measured)
    )  # fmt: skip
    for name, roles in (
        ("Páginas HTML", ("pagina",)),
        ("Imagens", ("fotografia", "miniatura", "decoracao")),
        ("Documentos", ("documento",)),
    ):
        parts = [volumes[role] for role in roles]
        value = None if None in parts else tuple(sum(p[i] for p in parts) for i in range(3))
        exact = complete and all(
            r["tamanho_informado"] is not None for r in rows if r["papel"] in roles
        )
        out.append(_range("Armazenamento", name, value, "bytes", "parcela dos originais",
                          "falta amostra", exact=exact))  # fmt: skip
    warc = _warc(db, settings, volumes, totals, rows)
    out += warc
    database = _database(db, storage, rows, totals)
    out.append(database)
    out += _overall(storage, bronze, warc[-1], database)
    out.append(_time(db, settings, rows, totals))
    out.append(_processing(db, totals, station_total))
    return out


def _database(db, storage, rows, totals) -> Quantity:
    """Banco de controle mais Silver e Gold factuais, proporcional aos itens registrados."""
    group, name = "Armazenamento", "Banco de dados"
    if storage is None or not rows:
        return Quantity(group, name, UNKNOWN, unidade="bytes", base="nada registrado")
    size = storage.path(DB_RELATIVE).stat().st_size
    if any(value is None for value in totals.values()) or len(rows) < MIN_SAMPLE:
        return Quantity(group, name, UNKNOWN, unidade="bytes",
                        base=f"hoje: {human_size(size)}; depende do total de itens")  # fmt: skip
    value = tuple(size / len(rows) * sum(t[i] for t in totals.values()) for i in range(3))
    # O banco e até 5 cópias de segurança (checkpoints).
    return Quantity(group, name, ESTIMATED, *(v * 6 for v in value), unidade="bytes",
                    base=f"hoje: {human_size(size)} para {len(rows)} itens; inclui 5 cópias de "
                    "segurança")  # fmt: skip


def _overall(storage, bronze, warc: Quantity, database: Quantity) -> list[Quantity]:
    group = "Armazenamento"
    parts = [warc, database]
    if bronze is None or any(p.valor is None for p in parts):
        reason = "depende das parcelas desconhecidas acima"
        return [
            Quantity(group, "Espaço total", UNKNOWN, unidade="bytes", base=reason),
            Quantity(group, "Percentual do HD", UNKNOWN, unidade="%", base=reason),
        ]
    total = tuple(
        bronze[i] + sum((p.valor, p.minimo or p.valor, p.maximo or p.valor)[i] for p in parts)
        for i in range(3)
    )
    out = [Quantity(group, "Espaço total", ESTIMATED, *total, unidade="bytes",
                    base="originais + WARC + banco de dados")]  # fmt: skip
    capacity = storage.manager.probe.total_bytes(storage.root)
    out.append(Quantity(group, "Percentual do HD", ESTIMATED,
                        *(v / capacity * 100 for v in total), unidade="%",
                        base=f"HD de {human_size(capacity)}"))  # fmt: skip
    return out


def _processing(db, totals, stations: Quantity) -> Quantity:
    """Tempo de leitura das fichas, medido durante o inventário neste computador."""
    row = db.query("SELECT COUNT(*) AS n, AVG(segundos) AS s FROM fatos_estacao")[0]
    if row["n"] < MIN_SAMPLE or stations.valor is None:
        return Quantity("Tempo", "Processamento das estações", UNKNOWN, unidade="segundos",
                        base=f"{row['n']} fichas cronometradas")  # fmt: skip
    values = (stations.valor, stations.minimo or stations.valor, stations.maximo or stations.valor)
    return Quantity("Tempo", "Processamento das estações", ESTIMATED,
                    *(v * row["s"] for v in values), unidade="segundos",
                    base=f"{_decimal(row['s'], 3)} s por ficha, medido em {row['n']}; sem contar a "
                    "gravação em disco")  # fmt: skip


def _missing(sample_size: int, pages_total) -> str:
    if sample_size < MIN_SAMPLE:
        return f"faltam {MIN_SAMPLE - sample_size} páginas sorteadas (inventory --sortear)"
    return "o total de páginas ainda é desconhecido" if pages_total is None else ""


def _total(name: str, value, complete: bool, rate: _Mean, sample: list) -> Quantity:
    if value is None:
        base = _missing(len(sample), None)
        if rate.enough and name != "Páginas no site":
            base = "o total de páginas ainda é desconhecido"
        elif rate.enough:
            pace = _decimal(rate.mean, 1)
            base = f"cada página sorteada ainda revela {pace} novas: a fila está crescendo"
        return Quantity("Quantidades", name, UNKNOWN, base=base)
    if complete:
        return Quantity("Quantidades", name, MEASURED, value[0],
                        base="todas as páginas descobertas foram lidas")  # fmt: skip
    base = f"{rate.n} páginas sorteadas; {_decimal(rate.mean, 2)} novos em cada"
    return Quantity("Quantidades", name, ESTIMATED, *value, base=base)


def _range(group, name, value, unit, base, missing, *, exact=False) -> Quantity:
    if value is None:
        return Quantity(group, name, UNKNOWN, unidade=unit, base=missing)
    if exact:
        return Quantity(group, name, MEASURED, value[0], unidade=unit, base=base)
    return Quantity(group, name, ESTIMATED, *value, unidade=unit, base=base)


def _volume(total, items: list, sizes: _Mean, measured_all: bool):
    """Soma medida mais (quantidade restante x média sorteada)."""
    if total is None:
        return None
    known_bytes = sum(r["tamanho_informado"] for r in items)
    rest = [max(0.0, t - len(items)) for t in total]
    if measured_all and max(rest) == 0 or max(total) == 0:
        return (known_bytes,) * 3
    if not sizes.enough:
        return None
    return tuple(
        known_bytes + r * s for r, s in zip(rest, (sizes.mean, sizes.low, sizes.high), strict=True)
    )


def _warc(db, settings, volumes, totals, rows) -> list[Quantity]:
    group = "Armazenamento"
    used = db.scalar("SELECT COALESCE(SUM(comprimento), 0) FROM warc_registros")
    out = [Quantity(group, "WARC já gravado", MEASURED, used, unidade="bytes")]
    name = f"WARC adicional (modo {settings.warc_mode})"
    if settings.warc_mode is WarcMode.OFF:
        return [*out, Quantity(group, name, MEASURED, 0, unidade="bytes", base="desligado")]
    zipped = [r for r in rows if r["tamanho_gzip"] and r["tamanho_informado"]]
    roles = ["pagina"] if settings.warc_mode is WarcMode.HTML else list(LABELS)
    if len(zipped) < MIN_SAMPLE or any(volumes[r] is None or totals[r] is None for r in roles):
        missing = (
            f"compressão medida em {len(zipped)} páginas (mínimo {MIN_SAMPLE})"
            if len(zipped) < MIN_SAMPLE
            else "depende do volume dos originais"
        )
        out.append(Quantity(group, name, UNKNOWN, unidade="bytes", base=missing))
        return out
    ratio = sum(r["tamanho_gzip"] for r in zipped) / sum(r["tamanho_informado"] for r in zipped)
    value = tuple(
        sum(
            volumes[r][i] * (ratio if r == "pagina" else 1.0) + totals[r][i] * WARC_OVERHEAD
            for r in roles
        )
        for i in range(3)
    )
    out.append(
        Quantity(group, name, ESTIMATED, *value, unidade="bytes",
                 base=f"páginas comprimidas a {ratio:.0%} (medido); imagens sem ganho e "
                 f"{WARC_OVERHEAD} bytes de cabeçalhos por item (hipóteses); sem descontar "
                 "conteúdo repetido")
    )  # fmt: skip
    return out


def _time(db, settings, rows, totals) -> Quantity:
    done = sum(r["estado"] == State.COLLECTED for r in rows)
    speed = db.query(
        "SELECT COALESCE(SUM(recursos), 0) AS n, COALESCE(SUM(segundos), 0) AS s FROM execucoes "
        "WHERE comando IN ('inventory', 'collect')"
    )[0]
    if speed["n"] >= MIN_SAMPLE:
        pace, base = speed["s"] / speed["n"], f"ritmo medido em {speed['n']} acessos"
    else:
        pace, base = settings.download_delay, "ritmo mínimo configurado, sem medição"
    name = "Tempo de coleta contínua"
    if any(value is None for value in totals.values()):
        left = len(rows) - done
        return Quantity("Tempo", f"{name}: só do já descoberto", ESTIMATED, left * pace,
                        unidade="segundos",
                        base=f"{left} itens; {base}; o total do site é desconhecido")  # fmt: skip
    value = tuple(max(0, sum(t[i] for t in totals.values()) - done) * pace for i in range(3))
    return Quantity("Tempo", name, ESTIMATED, *value, unidade="segundos", base=base)


def as_dicts(items: list[Quantity]) -> list[dict]:
    return [asdict(item) for item in items]
