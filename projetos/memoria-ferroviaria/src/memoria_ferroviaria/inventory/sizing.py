"""Dimensionamento por amostragem aleatória estratificada, com semente reproduzível.

- O sorteio ordena cada estrato pelo SHA-256 de "semente:URL". A mesma semente e a mesma população
  dão sempre a mesma amostra, e aumentar a amostra mantém os itens já sorteados.
- O tamanho vem do Content-Length de uma requisição HEAD. Nenhum arquivo é baixado.
- Item sorteado que não existe mais (404) entra como zero: é a parcela da população que não ocupará
  espaço. Item sem tamanho por outra razão fica fora da média e pesa no cenário conservador.
- As distribuições são assimétricas; o intervalo de 95% vem de bootstrap dentro de cada estrato.
"""

import hashlib
import json
import math
import random
from collections import Counter
from dataclasses import dataclass, field
from statistics import fmean, median, stdev

from memoria_ferroviaria.config.settings import Settings, WarcMode
from memoria_ferroviaria.database.control import DB_RELATIVE, UNKNOWN_CLASS, ControlDB, State
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso

SEED = 20261228
REPLICAS = 5000
CLUSTER = 4096  # unidade de alocação do NTFS neste HD
HTML = "html"
PLAN = {
    "fotografia": 200,
    "desconhecida": 250,
    "miniatura": 120,
    "mapa": 100,
    "recorte_jornal": 100,
    "documento": 100,
    "decorativa": 100,
    "outro": 100,
}
LABELS = {
    HTML: "HTML",
    "fotografia": "Fotografias",
    "mapa": "Mapas",
    "recorte_jornal": "Recortes de jornal",
    "desconhecida": "Imagens desconhecidas",
    "miniatura": "Miniaturas",
    "documento": "Documentos",
    "decorativa": "Imagens de decoração",
    "outro": "Outros recursos internos",
}
MIN_FOR_INTERVAL = 30
_STRATUM = (
    f"CASE WHEN tipo<>'imagem' THEN tipo WHEN papel IN ('decorativa','miniatura') THEN papel "
    f"ELSE COALESCE(classe, '{UNKNOWN_CLASS}') END"
)


def draw(db: ControlDB, seed: int = SEED, plan: dict[str, int] | None = None) -> dict[str, int]:
    """Sorteia e registra a amostra. Repetir com a mesma semente não muda o que já foi sorteado."""
    plan = plan or PLAN
    strata: dict[str, list[tuple[str, int]]] = {}
    for row in db.query(
        f"SELECT id, url, {_STRATUM} AS estrato FROM recursos WHERE tipo<>'pagina' AND estado<>?",
        (State.EXTERNAL,),
    ):
        key = hashlib.sha256(f"{seed}:{row['url']}".encode()).hexdigest()
        strata.setdefault(row["estrato"], []).append((key, row["id"]))
    done = {r[0] for r in db.query("SELECT estrato FROM amostra_estratos WHERE semente=?", (seed,))}
    with db.tx() as c:
        for name, items in strata.items():
            if name in done:
                continue
            chosen = sorted(items)[: plan.get(name, 100)]
            c.execute(
                "INSERT INTO amostra_estratos VALUES (?,?,?,?,?)",
                (seed, name, len(items), len(chosen), now_iso()),
            )
            c.executemany(
                "INSERT INTO amostras VALUES (?,?,?,?)",
                [(seed, name, item, order) for order, (_, item) in enumerate(chosen, 1)],
            )
    return {
        r["estrato"]: r["amostra"]
        for r in db.query("SELECT * FROM amostra_estratos WHERE semente=?", (seed,))
    }


# --------------------------------------------------------------------- estatísticas
def percentile(values: list[float], p: float) -> float:
    """Percentil por interpolação linear."""
    ordered = sorted(values)
    place = (len(ordered) - 1) * p
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def allocated(size: float) -> int:
    """Espaço ocupado no disco, em unidades de alocação inteiras."""
    return math.ceil(size / CLUSTER) * CLUSTER


@dataclass
class Stratum:
    nome: str
    populacao: int
    amostra: int
    censo: bool
    valores: list[int] = field(default_factory=list)
    inexistentes: int = 0
    sem_tamanho: int = 0
    pendentes: int = 0
    replicas: list[float] = field(default_factory=list, repr=False)

    @property
    def observed(self) -> list[int]:
        """Valores para o total: quem não existe ocupa zero."""
        return self.valores + [0] * self.inexistentes

    @property
    def total(self) -> float | None:
        if self.censo:
            return float(sum(self.valores))
        return self.populacao * fmean(self.observed) if self.observed else None

    @property
    def expected_items(self) -> float:
        if self.censo:
            return float(len(self.valores))
        observed = len(self.observed)
        return self.populacao * len(self.valores) / observed if observed else 0.0

    @property
    def overhead(self) -> float:
        """Fator entre o espaço ocupado no disco e o tamanho dos arquivos."""
        size = sum(self.valores)
        return sum(map(allocated, self.valores)) / size if size else 1.0

    def interval(self) -> tuple[float, float] | None:
        if self.censo or len(self.observed) < MIN_FOR_INTERVAL:
            return None
        return percentile(self.replicas, 0.025), percentile(self.replicas, 0.975)

    def normal_interval(self) -> tuple[float, float] | None:
        """Só para comparar com o bootstrap."""
        if self.censo or len(self.observed) < MIN_FOR_INTERVAL:
            return None
        half = 1.96 * stdev(self.observed) / math.sqrt(len(self.observed)) * self.populacao
        return max(0.0, self.total - half), self.total + half

    def describe(self) -> dict:
        v = [float(x) for x in self.valores]
        low, high = self.interval() or (None, None)
        normal = self.normal_interval() or (None, None)
        return {
            "categoria": LABELS.get(self.nome, self.nome),
            "metodo": "censo" if self.censo else "amostra",
            "populacao": self.populacao,
            "amostra": self.amostra,
            "validas": len(v),
            "indisponiveis": self.inexistentes + self.sem_tamanho + self.pendentes,
            "inexistentes_404": self.inexistentes,
            "sem_tamanho": self.sem_tamanho + self.pendentes,
            "media": fmean(v) if v else None,
            "mediana": median(v) if v else None,
            "desvio_padrao": stdev(v) if len(v) > 1 else None,
            "p90": percentile(v, 0.90) if v else None,
            "p95": percentile(v, 0.95) if v else None,
            "p99": percentile(v, 0.99) if v else None,
            "minimo": min(v) if v else None,
            "maximo": max(v) if v else None,
            "total_estimado": self.total,
            "ic95_inferior": low,
            "ic95_superior": high,
            "ic95_normal_inferior": normal[0],
            "ic95_normal_superior": normal[1],
        }


@dataclass
class Sizing:
    semente: int
    estratos: list[Stratum]
    total: float
    inferior: float
    superior: float

    def get(self, name: str) -> Stratum | None:
        return next((s for s in self.estratos if s.nome == name), None)


def measure(db: ControlDB, seed: int = SEED, replicas: int = REPLICAS) -> Sizing | None:
    """Estatísticas da amostra registrada. None se ainda não houve sorteio."""
    drawn = db.query("SELECT * FROM amostra_estratos WHERE semente=? ORDER BY estrato", (seed,))
    if not drawn:
        return None
    pages = [
        r[0]
        for r in db.query(
            "SELECT tamanho_informado FROM recursos WHERE tipo='pagina' "
            "AND tamanho_informado IS NOT NULL AND estado NOT IN (?,?,?)",
            (State.EXTERNAL, State.MISSING, State.REDIRECTED),
        )
    ]
    strata = [Stratum(HTML, len(pages), len(pages), True, pages)]
    for row in drawn:
        stratum = Stratum(
            row["estrato"], row["populacao"], row["amostra"], row["populacao"] == row["amostra"]
        )
        for item in db.query(
            "SELECT r.estado, r.tamanho_informado AS tamanho, r.status_http FROM amostras a "
            "JOIN recursos r ON r.id=a.recurso_id WHERE a.semente=? AND a.estrato=? "
            "ORDER BY a.ordem",
            (seed, row["estrato"]),
        ):
            if item["estado"] == State.MISSING:
                stratum.inexistentes += 1
            elif item["tamanho"] is not None:
                stratum.valores.append(item["tamanho"])
            elif item["estado"] == State.DISCOVERED:
                stratum.pendentes += 1
            else:
                stratum.sem_tamanho += 1
        strata.append(stratum)
    for stratum in strata:
        if stratum.censo or not stratum.observed:
            continue
        rng = random.Random(f"{seed}:{stratum.nome}")
        observed, n = stratum.observed, len(stratum.observed)
        stratum.replicas = [
            sum(rng.choices(observed, k=n)) / n * stratum.populacao for _ in range(replicas)
        ]
    sums = [0.0] * replicas
    fixed = 0.0
    for stratum in strata:
        if stratum.replicas:
            sums = [a + b for a, b in zip(sums, stratum.replicas, strict=True)]
        else:
            fixed += stratum.total or 0.0
    return Sizing(
        seed,
        strata,
        sum(s.total or 0.0 for s in strata),
        percentile(sums, 0.025) + fixed,
        percentile(sums, 0.975) + fixed,
    )


# ------------------------------------------------------------------------ cenários
SCENARIOS = ("otimista", "central", "conservador")


def scenarios(db: ControlDB, storage: Storage, settings: Settings, s: Sizing) -> list[dict]:
    """Consumo por camada. `base` diz o que foi medido e o que é hipótese."""
    items = sum(x.expected_items for x in s.estratos)
    margin = (1.0, 1.0, 1.05)  # recursos que o inventário possa não ter encontrado
    # Sem tamanho conhecido: no cenário conservador, cada um pesa como o percentil 95 do estrato.
    unknown = sum(
        x.populacao / x.amostra * (x.sem_tamanho + x.pendentes) * percentile(x.valores, 0.95)
        for x in s.estratos
        if x.valores and x.amostra
    )
    disk = sum((x.total or 0) * x.overhead for x in s.estratos) / s.total if s.total else 1.0
    files = [s.inferior, s.total, s.superior + unknown]
    manifests = [items * size for size in (500, 700, 1000)]
    bronze = [files[i] * disk * margin[i] + manifests[i] for i in range(3)]

    silver = [_silver(db) * factor for factor in (0.8, 1.0, 1.5)]
    gold = [_facts_bytes(db) * factor for factor in (0.5, 1.0, 2.0)]
    current = storage.path(DB_RELATIVE).stat().st_size
    sqlite = [current + items * size * m for size, m in zip((700, 1400, 2500), margin, strict=True)]
    warc = _warc(db, settings, s, files, items, margin)
    backups = sum(p.stat().st_size for p in storage.path("control/backups").glob("*.sqlite3"))
    largest = max((max(x.valores) for x in s.estratos if x.valores), default=0)
    rows = [
        ("Bronze", bronze,
         "arquivos originais: censo do HTML e amostra das mídias (medidos), arredondados para "
         "4 KB do NTFS, mais manifestos (hipótese: 500, 700 e 1.000 bytes por item); "
         "conservador com 5% de recursos não descobertos"),
        ("Silver", silver,
         "metadados medidos nas fichas; textos pelos caracteres contados e 650 bytes por mídia "
         "(hipótese), com 4 KB mínimos por arquivo; 0,8, 1 e 1,5 vez"),
        ("Gold", gold, "proporcional aos dados factuais já medidos (hipótese: 0,5, 1 e 2 vezes)"),
        ("SQLite", sqlite,
         "tamanho atual mais 700, 1.400 e 2.500 bytes por item coletado (hipótese)"),
        ("WARC", warc,
         f"modo {settings.warc_mode}; páginas pela compressão medida, mídias sem ganho, 1.000 "
         "bytes de cabeçalhos por item; sem descontar conteúdo repetido"),
        ("Arquivos temporários", [v + largest for v in sqlite],
         "pico: uma cópia do banco e o maior arquivo observado; liberado ao fim"),
        ("Backups", [backups + v * n for v, n in zip(sqlite, (5, 5, 10), strict=True)],
         "backups existentes e 5 cópias automáticas do banco; conservador com mais 5 manuais"),
    ]  # fmt: skip
    out = [
        {"componente": name, **dict(zip(SCENARIOS, values, strict=True)), "base": base}
        for name, values, base in rows
    ]
    total = {k: sum(r[k] for r in out) for k in SCENARIOS}
    out.append({"componente": "Total", **total, "base": "soma dos componentes"})
    free = storage.free_bytes()
    out.append(
        {
            "componente": "Percentual do espaço livre",
            **{k: v / free * 100 for k, v in total.items()},
            "base": f"{free} bytes livres no HD",
        }
    )
    return out


def decomposition(db: ControlDB, settings: Settings, s: Sizing) -> list[dict]:
    """Bytes de cada categoria no cenário central, na Bronze e no WARC: são duas cópias físicas."""
    rows = []
    for x in s.estratos:
        total, items = x.total or 0.0, x.expected_items
        warc = 0.0
        if settings.warc_mode is WarcMode.FULL or (
            settings.warc_mode is WarcMode.HTML and x.nome == HTML
        ):
            body = _zipped_pages(db) if x.nome == HTML else total
            warc = body + 1000 * items
        rows.append(
            {
                "categoria": LABELS.get(x.nome, x.nome),
                "itens": items,
                "originais": total,
                "arredondamento_ntfs": total * (x.overhead - 1),
                "manifestos": 700 * items,
                "bronze": total * x.overhead + 700 * items,
                "warc": warc,
            }
        )
    keys = [k for k in rows[0] if k != "categoria"]
    return [*rows, {"categoria": "Total", **{k: sum(r[k] for r in rows) for k in keys}}]


def by_current_class(db: ControlDB, s: Sizing) -> list[dict]:
    """O mesmo total, repartido pela classe de hoje. A amostra guarda a classe do sorteio.

    Cada item medido representa população/observados do seu estrato, seja qual for a classe nova.
    """
    today = dict(
        db.query(
            f"SELECT {_STRATUM}, COUNT(*) FROM recursos WHERE tipo<>'pagina' AND estado<>? "
            "GROUP BY 1",
            (State.EXTERNAL,),
        )
    )
    size, measured = Counter(), Counter()
    for x in s.estratos:
        if x.nome == HTML or not x.observed:
            continue
        weight = x.populacao / len(x.observed)
        for name, value in db.query(
            f"SELECT {_STRATUM}, tamanho_informado FROM amostras a JOIN recursos r "
            "ON r.id=a.recurso_id WHERE a.semente=? AND a.estrato=? AND r.estado<>? "
            "AND tamanho_informado IS NOT NULL",
            (s.semente, x.nome, State.MISSING),
        ):
            size[name] += value * weight
            measured[name] += 1
    before = {x.nome: x.populacao for x in s.estratos if x.nome != HTML}
    rows = [
        {
            "categoria": LABELS.get(name, name),
            "itens_no_sorteio": before.get(name, 0),
            "itens_hoje": today.get(name, 0),
            "medidos": measured[name],
            "originais": size[name],
        }
        for name in sorted(before.keys() | today.keys())
    ]
    keys = [k for k in rows[0] if k != "categoria"] if rows else []
    return [*rows, {"categoria": "Total sem HTML", **{k: sum(r[k] for r in rows) for k in keys}}]


def duration_parts(d: dict, s: Sizing, settings: Settings) -> list[dict]:
    """Do que são feitas as horas do cenário central e o que fica fora delas."""
    if not d.get("segundos"):
        return []
    items, pace = d["itens"], d["segundos_por_acesso"]["central"]
    gone = sum(x.populacao for x in s.estratos) - items
    delay = settings.download_delay
    rows = [
        ("Intervalo mínimo entre acessos", items, delay, "dentro"),
        ("Resposta do servidor, leitura e gravação", items, pace - delay, "dentro"),
        ("Acessos a endereços que não existem mais", gone, pace, "fora"),
        ("Pausas entre blocos", (items + gone) / settings.inventory_limit_max,
         settings.inventory_pause_seconds, "fora"),
        ("Novas tentativas, a 1% dos acessos (hipótese)", items * 0.01, pace, "fora"),
    ]  # fmt: skip
    return [
        {"parcela": n, "quantidade": q, "segundos_cada": sec, "horas": q * sec / 3600,
         "no_central": place}
        for n, q, sec, place in rows
    ]  # fmt: skip


def _zipped_pages(db: ControlDB) -> float:
    return float(
        db.scalar("SELECT COALESCE(SUM(tamanho_gzip), 0) FROM recursos WHERE tipo='pagina'")
    )


def _facts_bytes(db: ControlDB) -> float:
    return float(
        db.scalar("SELECT COALESCE(SUM(LENGTH(CAST(dados AS BLOB))), 0) FROM fatos_estacao")
    )


def _silver(db: ControlDB) -> float:
    total = 0
    for (data,) in db.query("SELECT dados FROM fatos_estacao WHERE dados IS NOT NULL"):
        facts = json.loads(data)
        counts = facts.get("contagens") or {}
        line = counts.get("caracteres_historia_linha", 0) * 1.05  # acentos ocupam 2 bytes
        station = counts.get("caracteres_historia_estacao", 0) * 1.05
        media = counts.get("midias", 0)
        sizes = [
            line + station + 2000,  # conteudo_completo: textos, ficha e menus
            line,
            station,
            500 * counts.get("depoimentos", 0),
            80 * counts.get("referencias", 0),
            650 * media,
            400 * media + 300,
            len(json.dumps(facts, ensure_ascii=False, indent=2).encode()),
        ]
        total += sum(allocated(size) for size in sizes)
    others = db.scalar("SELECT COUNT(*) FROM recursos WHERE categoria IN ('indice','outra')") or 0
    return float(total + others * 3 * CLUSTER)


def _warc(db, settings, s: Sizing, files: list[float], items: float, margin) -> list[float]:
    if settings.warc_mode is WarcMode.OFF:
        return [0.0, 0.0, 0.0]
    html = s.get(HTML)
    zipped = _zipped_pages(db)
    if settings.warc_mode is WarcMode.HTML:
        return [(zipped + html.populacao * size) for size in (850, 1000, 1500)]
    return [
        (files[i] - html.total + zipped + items * size) * margin[i]
        for i, size in enumerate((850, 1000, 1500))
    ]


def duration(db: ControlDB, s: Sizing) -> dict:
    """Tempo de uma coleta contínua, no ritmo medido neste computador."""
    blocks = [
        r["segundos"] / r["recursos"]
        for r in db.query(
            "SELECT recursos, segundos FROM execucoes WHERE comando='inventory' AND recursos>=100"
        )
    ]
    items = sum(x.expected_items for x in s.estratos)
    if not blocks:
        return {"itens": items, "blocos_medidos": 0}
    # Percentil 95, e não o máximo: um bloco parado por queda da internet não é ritmo.
    pace = (min(blocks), fmean(blocks), percentile(blocks, 0.95))
    factor = (1.0, 1.0, 1.10)  # conservador: 5% de recursos a mais e 5% de repetições
    return {
        "itens": items,
        "blocos_medidos": len(blocks),
        "segundos_por_acesso": dict(zip(SCENARIOS, pace, strict=True)),
        "segundos": {k: items * p * f for k, p, f in zip(SCENARIOS, pace, factor, strict=True)},
    }
