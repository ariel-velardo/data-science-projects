"""Contagens factuais do que o inventário já leu. Só valores medidos."""

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import REDUCED, UNKNOWN_CLASS, ControlDB, State
from memoria_ferroviaria.inventory.estimate import Quantity
from memoria_ferroviaria.utils.common import slugify

UNKNOWN_DECADE = "Sem data"
INVALID_DECADE = "Data inválida"
CLASS_NAMES = {
    "fotografia": "Fotografias",
    "mapa": "Mapas",
    "recorte_jornal": "Recortes de jornal",
    "documento": "Documentos",
}


@dataclass
class Census:
    paginas_descobertas: int = 0
    paginas_lidas: int = 0
    estacoes: int = 0
    codigos_repetidos: list[tuple[str, int]] = field(default_factory=list)
    estacoes_citadas: int = 0
    citadas_sem_pagina: int = 0
    por_uf: list[tuple[str, int]] = field(default_factory=list)
    municipios: int = 0
    companhias: int = 0
    por_companhia: list[tuple[str, int]] = field(default_factory=list)
    linhas: int = 0
    ramais: int = 0
    por_decada: list[tuple[str, int]] = field(default_factory=list)
    inauguracoes_aproximadas: int = 0
    midias: dict[str, int] = field(default_factory=dict)
    midias_sem_classe: int = 0
    recursos: list[tuple[str, int]] = field(default_factory=list)
    links_quebrados: int = 0
    quebrados: list[dict] = field(default_factory=list)
    externos: int = 0
    dominios_externos: list[tuple[str, int]] = field(default_factory=list)
    redirecionados: int = 0
    paginas_repetidas: list[dict] = field(default_factory=list)
    leiautes: list[tuple[str, int]] = field(default_factory=list)
    erros: int = 0
    fichas_com_erro: int = 0
    com_alerta: int = 0
    midias_verificadas: int = 0

    @property
    def cobertura(self) -> float | None:
        total = self.paginas_descobertas
        return self.paginas_lidas / total * 100 if total else None


def _key(name: str) -> str:
    """Junta grafias do mesmo nome: 'E. F. Sorocabana' e 'Estrada de Ferro SOROCABANA'."""
    name = re.sub(r"\bEstrada de Ferro\b", "EF", name, flags=re.IGNORECASE)
    name = re.sub(r"\bCompanhia\b", "Cia", name, flags=re.IGNORECASE)
    return slugify(name).replace("-", "")


class _Names:
    """Conta nomes normalizados e mostra a grafia mais comum."""

    def __init__(self) -> None:
        self.counts: Counter = Counter()
        self.spellings: dict[str, Counter] = {}

    def add(self, name: str) -> str:
        key = _key(name)
        self.spellings.setdefault(key, Counter())[name] += 1
        return key

    def ranking(self) -> list[tuple[str, int]]:
        return [
            (self.spellings[key].most_common(1)[0][0], n) for key, n in self.counts.most_common()
        ]


def take_census(db: ControlDB) -> Census:
    c = Census()
    states = dict(db.query("SELECT estado, COUNT(*) FROM recursos GROUP BY estado"))
    gone = (State.IGNORED, State.EXTERNAL, State.REDIRECTED, State.MISSING, State.BLOCKED)
    marks = ",".join("?" * len(gone))
    c.paginas_descobertas = db.scalar(
        f"SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND estado NOT IN ({marks})", gone
    )
    c.paginas_lidas = db.scalar(
        "SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND categoria IS NOT NULL "
        f"AND estado NOT IN ({marks})",
        gone,
    )
    c.redirecionados = states.get(State.REDIRECTED, 0)
    c.erros = states.get(State.ERROR, 0)
    c.externos = states.get(State.EXTERNAL, 0)
    _stations(db, c)
    _resources(db, c, gone, marks)
    _links(db, c)
    return c


def _stations(db: ControlDB, c: Census) -> None:
    companies, codes, layouts = _Names(), Counter(), Counter()
    cities, lines, branches = set(), set(), set()
    states, decades = Counter(), Counter()
    for row in db.query("SELECT dados, leiaute, erro FROM fatos_estacao"):
        c.fichas_com_erro += row["erro"] is not None
        if row["dados"] is None:
            continue
        c.estacoes += 1
        facts = json.loads(row["dados"])
        layouts[row["leiaute"] or "sem características reconhecidas"] += 1
        c.com_alerta += bool(facts["alertas"] or facts["campos_nao_reconhecidos"])
        if facts["codigo"]:
            codes[facts["codigo"]] += 1
        uf = facts["uf"]
        states[uf or "Sem UF"] += 1
        if city := facts["municipio"]:
            cities.add((uf, _key(city["normalizado"] or city["original"])))
        keys = {companies.add(item["nome"]) for item in facts["companhias"] if item["nome"]}
        companies.counts.update(keys)
        # "Linha-tronco" existe em várias companhias: a linha é contada junto com a primeira delas.
        owner = _key(facts["companhias"][0]["nome"]) if facts["companhias"] else ""
        if facts["linha"]:
            lines.add((owner, _key(facts["linha"]["original"])))
        if facts["ramal"]:
            branches.add((owner, _key(facts["ramal"]["original"])))
        decades[_decade(facts["inauguracao"])] += 1
        c.inauguracoes_aproximadas += any(
            d["aproximada"] or d["incerta"] for d in facts["inauguracao"][:1]
        )
    c.codigos_repetidos = [(code, n) for code, n in codes.most_common() if n > 1]
    c.por_uf = states.most_common()
    c.municipios = len(cities)
    c.por_companhia = companies.ranking()
    c.companhias = len(c.por_companhia)
    c.linhas, c.ramais = len(lines), len(branches)
    c.por_decada = sorted(decades.items(), key=lambda item: (not item[0].isdigit(), item[0]))
    c.leiautes = layouts.most_common()


def _decade(dates: list[dict]) -> str:
    """Década da primeira inauguração. Sem ano legível, 'Sem data'."""
    for item in dates:
        text = item["normalizado"] or item["inicio"]
        if text and (year := int(text[:4])) >= 1800:
            # "8983" é erro de digitação na página: não vira década nem é corrigido.
            return f"{year // 10 * 10}" if year <= date.today().year else INVALID_DECADE
    return UNKNOWN_DECADE


def _resources(db: ControlDB, c: Census, gone: tuple, marks: str) -> None:
    c.midias = {
        row["classe"]: row["n"]
        for row in db.query(
            "SELECT classe, COUNT(*) AS n FROM recursos WHERE classe<>? AND papel='conteudo' "
            f"AND estado NOT IN ({marks}) GROUP BY classe",
            (UNKNOWN_CLASS, *gone),
        )
    }
    names = {
        "pagina": "Páginas",
        "conteudo": "Fotografias, mapas e recortes",
        "miniatura": "Miniaturas",
        "decorativa": "Imagens de decoração",
        "documento": "Documentos",
        "outro": "Outros arquivos",
    }
    counts = Counter()
    for row in db.query(
        "SELECT COALESCE(papel, tipo) AS papel, COUNT(*) AS n FROM recursos "
        f"WHERE estado NOT IN ({marks}) GROUP BY 1",
        gone,
    ):
        counts[names.get(row["papel"], row["papel"])] += row["n"]
    c.recursos = counts.most_common()
    c.midias_sem_classe = db.scalar(
        "SELECT COUNT(*) FROM recursos WHERE papel='conteudo' AND "
        f"COALESCE(classe, ?)=? AND NOT {REDUCED} AND estado NOT IN ({marks})",
        (UNKNOWN_CLASS, UNKNOWN_CLASS, *gone),
    )
    c.midias_verificadas = db.scalar(
        "SELECT COUNT(*) FROM recursos WHERE tipo<>'pagina' AND status_http IS NOT NULL"
    )
    mentioned = db.query("SELECT DISTINCT nome, companhia, linha, url FROM entradas_indice")
    pages = {row["url"] for row in mentioned if row["url"]}
    loose = {(r["nome"], r["companhia"], r["linha"]) for r in mentioned if not r["url"]}
    c.estacoes_citadas, c.citadas_sem_pagina = len(pages) + len(loose), len(loose)


def _links(db: ControlDB, c: Census) -> None:
    c.quebrados = [
        dict(row)
        for row in db.query(
            "SELECT r.url, r.tipo, r.status_http, COUNT(v.origem_id) AS citacoes, "
            "MIN(o.url) AS exemplo FROM recursos r LEFT JOIN vinculos v ON v.destino_id=r.id "
            "LEFT JOIN recursos o ON o.id=v.origem_id WHERE r.estado=? "
            "GROUP BY r.id ORDER BY citacoes DESC, r.url",
            (State.MISSING,),
        )
    ]
    c.links_quebrados = len(c.quebrados)
    domains = Counter(
        (urlsplit(row["url"]).hostname or "?").removeprefix("www.")
        for row in db.query("SELECT url FROM recursos WHERE estado=?", (State.EXTERNAL,))
    )
    c.dominios_externos = domains.most_common()
    c.paginas_repetidas = [
        {"urls": sorted(row["urls"].split("\n")), "n": row["n"]}
        for row in db.query(
            "SELECT GROUP_CONCAT(url, char(10)) AS urls, COUNT(*) AS n FROM recursos "
            "WHERE sha256_lido IS NOT NULL AND tipo=? GROUP BY sha256_lido HAVING n>1 "
            "ORDER BY n DESC",
            (urls.PAGE,),
        )
    ]


def count(value: float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def percent(value: float) -> str:
    return f"{value:.1f}%".replace(".", ",")


def summary_rows(c: Census, items: list[Quantity]) -> list[tuple[str, str]]:
    """Resumo para a tela e para o relatório em texto. Só valores medidos."""
    if c.cobertura is None:
        return [("Páginas", "nenhuma lida")]
    total = next(q for q in items if q.nome == "Páginas no site")
    size = "desconhecido" if total.valor is None else f"{total.text()}, {total.situacao}"
    return [
        ("Páginas lidas / descobertas",
         f"{count(c.paginas_lidas)} / {count(c.paginas_descobertas)} ({percent(c.cobertura)})"),
        ("Páginas no site", size),
        ("Estações com ficha", count(c.estacoes)),
        ("Estações citadas nos índices",
         f"{count(c.estacoes_citadas)} ({count(c.citadas_sem_pagina)} sem página)"),
        ("Estados", count(sum(uf != "Sem UF" for uf, _ in c.por_uf))),
        ("Municípios", count(c.municipios)),
        ("Companhias ferroviárias", count(c.companhias)),
        ("Linhas / ramais", f"{count(c.linhas)} / {count(c.ramais)}"),
        *((CLASS_NAMES.get(k, k), count(n)) for k, n in sorted(c.midias.items())),
        ("Imagens ainda sem classificação", count(c.midias_sem_classe)),
        ("Links quebrados", count(c.links_quebrados)),
        ("Recursos externos", count(c.externos)),
        ("Endereços que redirecionam", count(c.redirecionados)),
        ("Grupos de páginas idênticas", count(len(c.paginas_repetidas))),
        ("Variações de estrutura", count(len(c.leiautes))),
        ("Acessos com erro", count(c.erros)),
    ]  # fmt: skip
