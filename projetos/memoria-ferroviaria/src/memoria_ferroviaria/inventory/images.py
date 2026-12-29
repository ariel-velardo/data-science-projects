"""Classe provável das imagens sem classe, só com o que já está no banco.

O nome do arquivo costuma terminar em um código de ano ("sabara8992" é de 1899). O código não prova
o que a imagem mostra, mas a proporção de fotografias e recortes em cada grupo pode ser medida nas
imagens que já têm classe pela legenda. O resultado fica em `classificacao_imagens`, separado: a
`classe` oficial só muda por evidência direta (legenda, capa ou endereço de mapa).
"""

import re
from collections import Counter, defaultdict
from urllib.parse import unquote

from memoria_ferroviaria.database.control import UNKNOWN_CLASS, ControlDB, State
from memoria_ferroviaria.inventory.estimate import wilson
from memoria_ferroviaria.parsers.media import is_map_url, same_picture
from memoria_ferroviaria.utils.common import now_iso

VERSION = "1"
MIN_REFERENCE = 30
# Limite inferior de 95% da precisão. Um nível intermediário foi testado e descartado: medido fora
# de São Paulo, acertou só 62% das imagens paulistas, contra 99% do nível "alta".
LEVELS = (("alta", 0.95), ("baixa", 0.60))
CONFIRMED, REDUCED_COPY, LIKELY, UNKNOWN = (
    "confirmada",
    "versao_reduzida",
    "provavel",
    "desconhecida",
)
# Pastas das fichas paulistas: uma letra, ou as linhas com pasta própria.
_SAO_PAULO = re.compile(r"https?://[^/]+/(?:[a-z]|mmg|braganca|santos[^/]*)/")
_VARIANT = re.compile(r"[-_ ]?(?:peq|gr|b|g)$")
_WORDS = {"oesp": "sigla OESP", "guialevi": "Guia Levi", "horario": "horário", "ibge": "IBGE"}


def name_group(url: str) -> str:
    """Grupo do nome do arquivo, usado para comparar com as imagens de classe conhecida."""
    stem = unquote(url.rsplit("/", 1)[-1], errors="replace").rsplit(".", 1)[0].lower()
    plain = re.sub(r"[-_ ]", "", stem)
    for word, label in _WORDS.items():
        if word in plain:
            return label
    match = re.search(r"\d+$", _VARIANT.sub("", stem))
    if match is None:
        return "sem código final"
    digits = match[0]
    if len(digits) == 4:
        if 1850 <= int(digits) <= 2030:
            return "ano por extenso"
        return f"código {digits[:2]}xx"
    return f"código de {len(digits)} dígito{'s' if len(digits) > 1 else ''}"


def classify_images(db: ControlDB) -> dict:
    """Refaz a tabela inteira. Não acessa o site e não altera `recursos`."""
    rows = db.query(
        "SELECT id, url, classe FROM recursos WHERE papel='conteudo' AND estado NOT IN (?,?)",
        (State.EXTERNAL, State.MISSING),
    )
    urls = {r["id"]: r["url"] for r in rows}
    known = {r["id"]: r["classe"] for r in rows if (r["classe"] or UNKNOWN_CLASS) != UNKNOWN_CLASS}
    reduced = _reduced_copies(db, urls)

    reference: dict[str, Counter] = defaultdict(Counter)
    for item, kind in known.items():
        if not is_map_url(urls[item]):  # reconhecida pelo próprio endereço: não serve de referência
            reference[name_group(urls[item])][kind] += 1

    out, moment = [], now_iso()
    for item, url in urls.items():
        kind, status, level, precision, size = UNKNOWN_CLASS, UNKNOWN, None, None, None
        if item in known:
            kind, status, level = known[item], CONFIRMED, "direta"
            evidence = "endereço de mapa" if is_map_url(url) else "legenda ou capa na página"
        elif item in reduced:
            large = reduced[item]
            kind, status = known.get(large, UNKNOWN_CLASS), REDUCED_COPY
            evidence = f"versão menor de {urls.get(large, 'outra imagem')}"
        else:
            group = name_group(url)
            counts = reference.get(group, Counter())
            size = counts.total()
            evidence = f"nome do arquivo: {group}; {size} imagens de referência"
            if rule := _rule(counts):
                kind, level = rule
                status, precision = LIKELY, counts[kind] / size
        out.append((item, kind, status, level, precision, size, evidence, VERSION, moment))
    with db.tx() as c:
        c.execute("DELETE FROM classificacao_imagens")
        c.executemany("INSERT INTO classificacao_imagens VALUES (?,?,?,?,?,?,?,?,?)", out)
    return summary(db)


def _rule(counts: Counter) -> tuple[str, str] | None:
    """Classe mais comum do grupo e nível de confiança, ou None se a evidência for fraca."""
    size = counts.total()
    if size < MIN_REFERENCE:
        return None
    best, hits = counts.most_common(1)[0]
    floor = wilson(hits, size)[0]
    level = next((name for name, limit in LEVELS if floor >= limit), None)
    return (best, level) if level else None


def region_check(db: ControlDB) -> dict[str, dict[str, int]]:
    """Acerto da regra em São Paulo quando ela é aprendida só com os outros estados.

    Quase todas as imagens sem classe são de São Paulo, e quase toda a referência é de fora.
    """
    train: dict[str, Counter] = defaultdict(Counter)
    test = []
    for url, kind in db.query(
        "SELECT url, classe FROM recursos WHERE papel='conteudo' AND estado NOT IN (?,?) "
        "AND classe IN ('fotografia','recorte_jornal','mapa')",
        (State.EXTERNAL, State.MISSING),
    ):
        if is_map_url(url):
            continue
        if _SAO_PAULO.match(url):
            test.append((name_group(url), kind))
        else:
            train[name_group(url)][kind] += 1
    rules = {group: rule for group, counts in train.items() if (rule := _rule(counts))}
    out = {name: {"testadas": 0, "acertos": 0} for name, _ in LEVELS}
    for group, kind in test:
        if group in rules:
            best, level = rules[group]
            out[level]["testadas"] += 1
            out[level]["acertos"] += best == kind
    return out


def _reduced_copies(db: ControlDB, urls: dict[int, str]) -> dict[int, int]:
    """Imagem menor -> maior: registrada pelo parser ou deduzida do par na mesma página."""
    pairs = {
        r["miniatura_id"]: r["recurso_id"]
        for r in db.query(
            "SELECT miniatura_id, recurso_id FROM midias_pagina WHERE miniatura_id IS NOT NULL"
        )
    }
    pages: dict[int, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    for row in db.query(
        "SELECT origem_id, destino_id, relacao FROM vinculos WHERE relacao<>'link'"
    ):
        if row["destino_id"] in urls:
            pages[row["origem_id"]][row["relacao"]].add(row["destino_id"])
    enlarged = {i for page in pages.values() for i in page["imagem_ampliada"]}
    for page in pages.values():
        for small in page["imagem_incorporada"] - enlarged:
            for large in page["imagem_ampliada"]:
                if small not in pairs and same_picture(urls[small], urls[large]):
                    pairs[small] = large
    return pairs


def summary(db: ControlDB) -> dict:
    rows = db.query(
        "SELECT situacao, classe, COALESCE(confianca, '') AS confianca, COUNT(*) AS n "
        "FROM classificacao_imagens GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC"
    )
    return {
        "linhas": [dict(r) for r in rows],
        "total": sum(r["n"] for r in rows),
        **{
            status: sum(r["n"] for r in rows if r["situacao"] == status)
            for status in (CONFIRMED, REDUCED_COPY, LIKELY, UNKNOWN)
        },
    }
