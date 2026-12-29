"""Comparação do inventário antes e depois de uma releitura. Só lê os dois bancos.

As duas medições usam o mesmo código, para que a diferença venha dos dados e não do método.
"""

import json
from collections import Counter

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import UNKNOWN_CLASS, ControlDB, State
from memoria_ferroviaria.inventory import audit, companies
from memoria_ferroviaria.inventory.quality import is_dated, quality

HIGHER, LOWER, NEUTRAL = "maior é melhor", "menor é melhor", "só informa"
_DATES = ("inauguracao", "fechamento", "demolicao", "construcao_predio")


def measure(db: ControlDB) -> list[tuple[str, str, int, str]]:
    """(grupo, indicador, valor, sentido), sempre na mesma ordem."""
    summary, _ = quality(db)
    data = audit.load(db)
    rows = audit.station_rows(data)
    names = companies.audit_companies(data.stations)
    links = Counter(r["problema"] for r in audit.link_rows(data))
    kinds = summary["imagens_por_classe"]
    dates = Counter(
        name for facts in data.stations for name in _DATES for d in facts[name] if is_dated(d)
    )

    def read(field: str) -> int:
        return sum(r[f"situacao_{field}"] == audit.READ for r in rows)

    def media(condition: str) -> int:
        return db.scalar(
            f"SELECT COUNT(DISTINCT recurso_id) FROM midias_pagina WHERE exibida=1 AND {condition}"
        )

    known = [r for r in data.resources.values() if r["estado"] != State.EXTERNAL]
    out = [
        ("Fichas", "Fichas lidas", summary["fichas"], HIGHER),
        ("Fichas", "Fichas completas", summary["fichas_completas"], HIGHER),
        ("Fichas", "Fichas incompletas", summary["fichas_incompletas"], LOWER),
        ("Fichas", "Fichas com algum campo a corrigir ou revisar",
         sum(r["campos_pendentes"] > 0 for r in rows), LOWER),
        ("Fichas", "Nomes de estação identificados", read("nome"), HIGHER),
        ("Fichas", "Códigos identificados",
         sum(f["codigo"] is not None for f in data.stations), HIGHER),
        ("Fichas", "Fichas com município", read("municipio"), HIGHER),
        ("Fichas", "Municípios distintos",
         len({(r["uf"], r["municipio"]) for r in rows if r["municipio"]}), HIGHER),
        ("Fichas", "Fichas com linha ou ramal",
         sum(bool(r["linha"] or r["ramal"]) for r in rows), HIGHER),
        ("Fichas", "Quilometragens interpretadas", read("quilometragem"), HIGHER),
        ("Fichas", "Altitudes interpretadas", read("altitude"), HIGHER),
        ("Fichas", "Fichas com vizinhas separadas",
         sum(bool(f["estacoes_anteriores"] or f["proximas_estacoes"]) for f in data.stations),
         HIGHER),
        ("Datas", "Datas interpretadas, no total", dates.total(), HIGHER),
        ("Datas", "Inaugurações interpretadas", dates["inauguracao"], HIGHER),
        ("Datas", "Datas do prédio interpretadas", dates["construcao_predio"], HIGHER),
        ("Imagens", "Fotografias classificadas", kinds.get("fotografia", 0), HIGHER),
        ("Imagens", "Mapas classificados", kinds.get("mapa", 0), HIGHER),
        ("Imagens", "Recortes classificados", kinds.get("recorte_jornal", 0), HIGHER),
        ("Imagens", "Imagens desconhecidas", summary["imagens_sem_classificacao"], LOWER),
        ("Imagens", "Versões reduzidas de outra imagem", kinds.get("versao_reduzida", 0), NEUTRAL),
        ("Imagens", "Imagens com miniatura associada", media("miniatura_id IS NOT NULL"), HIGHER),
        ("Imagens", "Imagens com legenda na página", media("tem_legenda=1"), HIGHER),
        ("Imagens", "Imagens com autoria ou acervo indicado", media("creditos>0"), HIGHER),
        ("Companhias", "Fichas com companhia",
         sum(r["situacao_companhia"] != audit.UNREAD for r in rows), HIGHER),
        ("Companhias", "Companhias identificadas (entidades propostas)",
         len({r["entidade_id"] for r in names.nomes if r["entidade_id"]}), NEUTRAL),
        ("Companhias", "Nomes extraídos", len({r["nome_extraido"] for r in names.nomes}), NEUTRAL),
        ("Companhias", "Nomes pendentes de revisão",
         sum(r["situacao"] == companies.PENDING for r in names.nomes), LOWER),
        ("Companhias", "Ocorrências pendentes nas fichas",
         sum(r["situacao"] == companies.PENDING for r in names.ocorrencias), LOWER),
        ("Extração", "Páginas pendentes de releitura", summary["paginas_a_revisitar"], LOWER),
        ("Extração", "Erros de extração pendentes", summary["falhas_de_extracao_pendentes"], LOWER),
        ("Links", "Links quebrados (HTTP 404)", links["HTTP 404"], LOWER),
        ("Links", "Acessos com erro", links.total() - links["HTTP 404"], LOWER),
        ("Recursos", "Recursos internos conhecidos", len(known), HIGHER),
        ("Recursos", "Páginas conhecidas", sum(r["tipo"] == urls.PAGE for r in known), HIGHER),
        ("Recursos", "Imagens de conteúdo sem classe registrada",
         sum(r["papel"] == "conteudo" and r["classe"] is None for r in known), LOWER),
    ]  # fmt: skip
    return out


def compare(before: ControlDB, after: ControlDB) -> list[dict]:
    """Uma linha por indicador. `melhoria` é positiva quando o número foi na direção desejada."""
    rows = [_read_again(before, after)]
    for old, new in zip(measure(before), measure(after), strict=True):
        group, name, a, direction = old
        b = new[2]
        sign = {HIGHER: 1, LOWER: -1}.get(direction)
        rows.append(
            {
                "grupo": group,
                "indicador": name,
                "antes": a,
                "depois": b,
                "diferenca": b - a,
                "diferenca_percentual": round((b - a) / a * 100, 2) if a else None,
                "sentido": direction,
                "melhoria_absoluta": sign * (b - a) if sign else None,
                "melhoria_percentual": round(sign * (b - a) / a * 100, 2) if sign and a else None,
            }
        )
    return rows


def _read_again(before: ControlDB, after: ControlDB) -> dict:
    query = "SELECT COUNT(DISTINCT recurso_id) FROM revisitas WHERE situacao='resolvida'"
    a, b = before.scalar(query), after.scalar(query)
    return {
        "grupo": "Extração",
        "indicador": "Páginas processadas na releitura",
        "antes": a,
        "depois": b,
        "diferenca": b - a,
        "diferenca_percentual": None,
        "sentido": NEUTRAL,
        "melhoria_absoluta": None,
        "melhoria_percentual": None,
    }


def divergence_rows(db: ControlDB, only_review: bool = False) -> list[dict]:
    """Diferenças entre leituras, com os valores curtos e sem textos autorais."""
    where = "WHERE d.situacao='revisar'" if only_review else ""
    return [
        {
            "pagina": r["pagina"],
            "campo": r["campo"],
            "tipo": r["tipo"],
            "situacao": r["situacao"],
            "valor_anterior": _short(r["anterior"]),
            "valor_novo": _short(r["novo"]),
            "recurso": r["recurso"] if r["recurso"] != r["pagina"] else "",
            "origem": r["origem"],
            "registrado_em": r["registrado_em"],
        }
        for r in db.query(
            "SELECT d.*, p.url AS pagina, r.url AS recurso FROM divergencias d "
            "JOIN recursos p ON p.id=d.pagina_id JOIN recursos r ON r.id=d.recurso_id "
            f"{where} ORDER BY d.situacao DESC, d.tipo, d.campo, p.url, d.id"
        )
    ]


def divergence_summary(db: ControlDB) -> list[dict]:
    return [
        dict(r)
        for r in db.query(
            "SELECT campo, tipo, situacao, origem, COUNT(*) AS registros FROM divergencias "
            "GROUP BY 1, 2, 3, 4 ORDER BY situacao DESC, registros DESC, campo"
        )
    ]


def _short(value: str | None) -> str:
    if value is None:
        return ""
    data = json.loads(value)
    items = data if isinstance(data, list) else [data]
    texts = [(i.get("original") or i.get("nome") or "") if isinstance(i, dict) else str(i)
             for i in items]  # fmt: skip
    return " | ".join(texts)


def new_resources(before: ControlDB, after: ControlDB) -> list[dict]:
    """Endereços que só apareceram depois, por tipo e situação."""
    known = {r[0] for r in before.query("SELECT url FROM recursos")}
    fresh = Counter(
        (r["tipo"], r["papel"] or "", r["classe"] or UNKNOWN_CLASS if r["papel"] else "",
         r["estado"])
        for r in after.query("SELECT url, tipo, papel, classe, estado FROM recursos")
        if r["url"] not in known
    )  # fmt: skip
    return [
        {"tipo": a, "papel": b, "classe": c, "estado": d, "recursos": n}
        for (a, b, c, d), n in fresh.most_common()
    ]
