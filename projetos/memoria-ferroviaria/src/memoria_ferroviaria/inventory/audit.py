"""Auditoria do inventário concluído: completude, estações, índices e links. Só lê o banco."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from difflib import get_close_matches
from urllib.parse import unquote, urlsplit

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.inventory.quality import UNKNOWN_DATE, is_dated
from memoria_ferroviaria.utils.common import slugify

READ = "interpretada"
ABSENT = "ausente na fonte"
UNREAD = "presente, não interpretada"
INVALID = "inválida"
NA = "não aplicável"
REVIEW = "depende de revisão"
NOT_STORED = "não armazenada nesta etapa"
STATUSES = (READ, ABSENT, UNREAD, INVALID, NA, REVIEW, NOT_STORED)
FIELDS = {
    "nome": "Nome",
    "codigo": "Código",
    "uf": "Estado",
    "municipio": "Município",
    "companhia": "Companhia ferroviária",
    "linha": "Linha",
    "ramal": "Ramal",
    "quilometragem": "Quilometragem",
    "altitude": "Altitude",
    "inauguracao": "Inauguração",
    "construcao": "Construção",
    "uso": "Situação de uso",
    "estacao_anterior": "Estação anterior",
    "proxima_estacao": "Próxima estação",
}
TEXTS = ("Histórico da linha", "Histórico da estação", "Depoimentos", "Referências",
         "Legendas das imagens", "Créditos das imagens")  # fmt: skip
_BLANK = re.compile(
    r"^\W*(?:[xX]+|m|km|[ns]\s*/?\s*d\.?|desconhecid[oa])?\W*(?:\(\d{4}\))?\W*$", re.I
)
_FULL_DATE = re.compile(r"^\W*\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{2,4}\W*$")
NEIGHBORS_ALERT = "vizinhas não separadas"


@dataclass
class Data:
    """Leitura única do banco, usada por todas as auditorias."""

    stations: list[dict]
    resources: dict[int, dict]
    by_url: dict[str, dict]
    links_to: dict[int, list[tuple[int, str]]]
    entries: list[dict]


def load(db: ControlDB) -> Data:
    resources = {
        r["id"]: dict(r)
        for r in db.query(
            "SELECT id, url, tipo, estado, status_http, ultimo_erro, categoria, papel, classe, "
            "tamanho_informado, tentativas, sha256_lido FROM recursos"
        )
    }
    links: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for source, target, relation in db.query("SELECT origem_id, destino_id, relacao FROM vinculos"):
        links[target].append((source, relation))
    stations = []
    for row in db.query("SELECT recurso_id, dados FROM fatos_estacao WHERE dados IS NOT NULL"):
        facts = json.loads(row["dados"])
        facts["recurso_id"] = row["recurso_id"]
        facts["url"] = resources[row["recurso_id"]]["url"]
        stations.append(facts)
    stations.sort(key=lambda f: f["url"])
    entries = [dict(r) for r in db.query("SELECT * FROM entradas_indice")]
    return Data(stations, resources, {r["url"]: r for r in resources.values()}, links, entries)


# ---------------------------------------------------------------------- completude
def _has_km(texts: list[str]) -> bool:
    return any(re.search(r"\bkm\s*\d", t, re.I) for t in texts)


def _dates(items: list[dict], extra: list[str]) -> str:
    if not items:
        values = [t.split(":", 1)[-1] for t in extra]
        return UNREAD if any(re.search(r"\d", v) for v in values) else ABSENT
    known = [d for d in items if is_dated(d)]
    years = [int(v[:4]) for d in known if (v := d["normalizado"] or d["inicio"])]
    if any(not 1850 <= y <= date.today().year for y in years):
        return INVALID
    if known:
        return READ
    texts = [re.sub(r"\([^()]*\)\s*$", "", d["original"]) for d in items]
    if all(UNKNOWN_DATE.match(t) for t in texts):
        return ABSENT
    if any(_FULL_DATE.match(t) for t in texts):
        return INVALID  # dia e mês impossíveis, como 31.06.1896
    return UNREAD if any(re.search(r"\d{2}", t) for t in texts) else ABSENT


def _measure(value: dict | None) -> str:
    if value is None or _BLANK.match(value["original"]):
        return ABSENT
    return READ if value["normalizado"] is not None else UNREAD


def is_roundhouse(facts: dict) -> bool:
    return "/rotundas/" in facts["url"]


def field_status(facts: dict, repeated: set[str]) -> dict[str, str]:
    """Situação de cada campo. Um campo tem uma situação só."""
    extra, alerts = facts["campos_nao_reconhecidos"], " | ".join(facts["alertas"])
    roundhouse = is_roundhouse(facts)
    out = {"nome": READ if facts["nome"] else UNREAD}  # a releitura mostrou o nome na página
    code = facts["codigo"]
    if code is None:
        typed = any(re.match(r"[A-Z]{2,3}\s*-{1,2}\s*\d{3}", t) for t in extra)
        out["codigo"] = UNREAD if typed else ABSENT
    else:
        out["codigo"] = REVIEW if code in repeated or code[:2] != facts["uf"] else READ
    out["uf"] = REVIEW if "UF obtida do código" in alerts else READ if facts["uf"] else ABSENT
    out["municipio"] = READ if facts["municipio"] else ABSENT
    names = [c["nome"] for c in facts["companhias"]]
    if not names or any(re.search(r"\bkm\b", n) for n in names):
        out["companhia"] = UNREAD
    else:
        odd = any(not n or n[0].islower() or re.search(r"[(/]", n) for n in names)
        out["companhia"] = REVIEW if odd else READ
    if facts["linha"] or facts["ramal"]:
        out["linha"] = READ if facts["linha"] else NA
        out["ramal"] = READ if facts["ramal"] else NA
    else:
        missing = NA if roundhouse else UNREAD if _has_km(extra) else ABSENT
        out["linha"] = out["ramal"] = missing
    out["quilometragem"] = _measure(facts["quilometragem"])
    if facts["quilometragem"] is None:
        out["quilometragem"] = NA if roundhouse else UNREAD if _has_km(extra) else ABSENT
    out["altitude"] = _measure(facts["altitude_m"])
    if facts["altitude_m"] is None:
        typed = any(re.match(r"Alti\w*\W.*\d", t, re.I) for t in extra)
        out["altitude"] = UNREAD if typed else NA if roundhouse else ABSENT
    out["inauguracao"] = _dates(facts["inauguracao"], [])
    if roundhouse and not facts["inauguracao"]:
        out["inauguracao"] = NA
    opened = [t for t in extra if t.startswith("Data de abertura do prédio")]
    out["construcao"] = _dates(facts["construcao_predio"], opened)
    use = facts["uso_informado"]
    unknown = use is None or re.fullmatch(
        r"\W*(?:n/?d|desconhecid[oa])?\W*", use["normalizado"] or "", re.I
    )
    out["uso"] = ABSENT if unknown else READ
    before, after = bool(facts["estacoes_anteriores"]), bool(facts["proximas_estacoes"])
    if NEIGHBORS_ALERT in alerts:
        out["estacao_anterior"] = out["proxima_estacao"] = UNREAD
    elif not before and not after:
        out["estacao_anterior"] = out["proxima_estacao"] = NA if roundhouse else ABSENT
    else:  # ponta da sequência mostrada na página
        out["estacao_anterior"] = READ if before else NA
        out["proxima_estacao"] = READ if after else NA
    return out


def completeness(rows: list[dict]) -> list[dict]:
    """Tabela por campo, a partir das linhas de `station_rows`."""
    out = []
    for name, label in FIELDS.items():
        counts = Counter(r[f"situacao_{name}"] for r in rows)
        applicable = len(rows) - counts[NA]
        line = {"campo": label, **{status: counts[status] for status in STATUSES}}
        line["% interpretada (aplicáveis)"] = (
            round(counts[READ] / applicable * 100, 1) if applicable else None
        )
        out.append(line)
    for label in TEXTS:
        line = {"campo": label, **dict.fromkeys(STATUSES, 0), NOT_STORED: len(rows)}
        out.append({**line, "% interpretada (aplicáveis)": None})
    return out


# ------------------------------------------------------------------------ estações
def _base_name(name: str) -> str:
    """'CAFELÂNDIA-NOVA' e 'CAFELÂNDIA (VELHA)' -> 'cafelandia'."""
    return re.sub(r"-(?:nova|velha|original)$", "", slugify(name))


def station_rows(data: Data) -> list[dict]:
    codes = Counter(f["codigo"] for f in data.stations if f["codigo"])
    repeated = {c for c, n in codes.items() if n > 1}
    hashes = Counter(f["sha256_origem"] for f in data.stations)
    name_of = {f["url"]: (f["nome"] or {}).get("normalizado") or "" for f in data.stations}
    same_name: dict[str, set[str]] = defaultdict(set)
    families: dict[tuple, set[str]] = defaultdict(set)
    for f in data.stations:
        if name := name_of[f["url"]]:
            same_name[slugify(name)].add(f["url"])
            families[(f["uf"], _base_name(name))].add(f["url"])
    index_names, index_pages = defaultdict(set), defaultdict(set)
    for e in data.entries:
        if e["url"]:
            index_names[e["url"]].add(re.sub(r"[<>^]+", " ", e["nome"]).strip())
            index_pages[e["url"]].add(e["origem_id"])
    rows = []
    for f in data.stations:
        url, name = f["url"], name_of[f["url"]]
        status = field_status(f, repeated)
        linked = any(
            data.resources[s]["categoria"] == "indice" for s, _ in data.links_to[f["recurso_id"]]
        )
        homonyms = len(same_name[slugify(name)]) - 1 if name else 0
        family = families[(f["uf"], _base_name(name))] - same_name[slugify(name)] if name else set()
        value = lambda key, part="normalizado": (f[key] or {}).get(part) or ""  # noqa: B023, E731
        rows.append(
            {
                "id_interno": f["id_interno"],
                "codigo": f["codigo"] or "",
                "nome": name,
                "nome_original": value("nome", "original"),
                "uf": f["uf"] or "",
                "municipio": value("municipio"),
                "tipo_de_pagina": (
                    "rotunda"
                    if is_roundhouse(f)
                    else "porto fluvial"
                    if "fluvial" in url.rsplit("/", 1)[-1]
                    else "estação"
                ),
                "companhias": " | ".join(c["original"] for c in f["companhias"]),
                "linha": value("linha", "original"),
                "ramal": value("ramal", "original"),
                "quilometragem": value("quilometragem", "original"),
                "altitude": value("altitude_m", "original"),
                "inauguracao": "; ".join(d["original"] for d in f["inauguracao"]),
                "construcao": "; ".join(d["original"] for d in f["construcao_predio"]),
                "uso_informado": value("uso_informado", "original"),
                "nomes_anteriores": "; ".join(f["nomes_anteriores"]),
                **{f"situacao_{k}": v for k, v in status.items()},
                "campos_pendentes": sum(v in {UNREAD, INVALID, REVIEW} for v in status.values()),
                "campos_ausentes": sum(v == ABSENT for v in status.values()),
                "codigo_repetido": f["codigo"] in repeated,
                "homonimas": homonyms,
                "par_antiga_nova": len(family),
                "conteudo_identico": hashes[f["sha256_origem"]] > 1,
                "varias_estacoes_na_pagina": len(f["inauguracao"]) > 1
                or bool(re.search(r"\w/\w|\be\b.*\be\b", value("nome", "original"))),
                "indices_que_citam": len(index_pages[url]),
                "nomes_no_indice": " | ".join(sorted(index_names[url])),
                "situacao_no_indice": (
                    "citada na tabela do índice"
                    if index_pages[url]
                    else "só com link em página de índice"
                    if linked
                    else "sem vínculo com índices"
                ),
                "alertas": "; ".join(f["alertas"]),
                "url": url,
            }
        )
    return rows


_STATES = {
    slugify(s)
    for s in (
        "Alagoas", "Amapá", "Bahia", "Ceará", "Espírito Santo", "Goiás", "Maranhão", "Mato Grosso",
        "Mato Grosso do Sul", "Estado do Mato Grosso do Sul", "Minas Gerais", "Pará", "Paraíba",
        "Paraná", "Pernambuco", "Piauí", "Rio de Janeiro", "Estado do Rio de Janeiro",
        "Rio Grande do Norte", "Rio Grande do Sul", "Rondônia", "Santa Catarina", "São Paulo",
        "Sergipe",
    )
}  # fmt: skip


def entry_kind(name: str) -> str:
    """O que é uma citação sem página: nem toda linha do índice é uma estação."""
    text = name.strip()
    plain = re.sub(r"[<>^\s]+", " ", text).strip()
    if not re.search(r"\w", plain):
        return "sinal gráfico"
    if re.match(r"^\W*(?:até|após|de|c\.)?\s*\d{4}|^n/d$|^\(\s*\d{4}", plain, re.I) or re.search(
        r"\baté hoje\b", plain, re.I
    ):
        return "data ou período"
    if re.match(r"^\W*até\b", plain, re.I):
        return "data ou período"
    if len(plain) > 60 or re.match(
        r"^(?:As estações|Estações|Trechos?|Trem|Inauguração|Nomes antigos|NOTA|Mais abaixo|"
        r"Por ordem|Ponte|Ramais e saídas|Prefeitura)\b", plain, re.I,
    ):  # fmt: skip
        return "título ou nota"
    if slugify(plain) in _STATES:
        return "título ou nota"
    if re.search(
        r"\b(?:ramal|ramais|linha|linhas|variante|tronco|saída|chegada|ligação|entroncamento|"
        r"trajeto)\b", plain, re.I,
    ):  # fmt: skip
        return "linha, ramal ou entroncamento"
    if re.match(r"^E\.\s?F\.|^(?:Central do Brasil|Leopoldina)$", plain):
        return "ferrovia"
    if re.match(r"^(?:Bagé-Marítima|Cacequi-Bagé|Livramento-|APUCARANA-|BENTO QUIRINO-)", plain):
        return "linha, ramal ou entroncamento"
    return "possível estação"


def missing_page_rows(data: Data) -> list[dict]:
    """Citações sem página, com as fichas de mesmo nome para conferência."""
    pages: dict[str, list[str]] = defaultdict(list)
    for f in data.stations:
        for name in [(f["nome"] or {}).get("normalizado") or "", *f["nomes_anteriores"]]:
            if name:
                pages[slugify(name)].append(f"{name}/{f['uf']} {f['url']}")
    groups: dict[tuple, set[str]] = defaultdict(set)
    for e in data.entries:
        if not e["url"]:
            source = data.resources[e["origem_id"]]["url"]
            groups[(e["nome"], e["companhia"], e["linha"])].add(source)
    rows = []
    for (name, company, line), sources in sorted(groups.items()):
        kind = entry_kind(name)
        same = (
            pages.get(slugify(re.sub(r"^\W+", "", name)), []) if kind == "possível estação" else []
        )
        rows.append(
            {
                "texto_no_indice": name,
                "companhia_no_indice": company,
                "linha_no_indice": line,
                "interpretacao": kind,
                "fichas_com_o_mesmo_nome": len(same),
                "candidatas": " | ".join(sorted(set(same))[:5]),
                "indices": " | ".join(sorted(sources)),
            }
        )
    return rows


def reconciliation(data: Data) -> dict[str, int]:
    """Fecha a conta entre citações nos índices e fichas."""
    cited = {e["url"] for e in data.entries if e["url"]}
    loose = {(e["nome"], e["companhia"], e["linha"]) for e in data.entries if not e["url"]}
    records = {f["url"] for f in data.stations}
    others = Counter()
    for url in cited - records:
        row = data.by_url.get(url)
        if row is None:
            others["endereço não registrado"] += 1
        elif row["estado"] == State.MISSING:
            others["página inexistente (404)"] += 1
        elif row["tipo"] == urls.IMAGE:
            others["imagem"] += 1
        elif row["estado"] == State.EXTERNAL:
            others["site externo"] += 1
        elif row["categoria"]:
            others[f"página do tipo {row['categoria']}"] += 1
        else:
            others["acesso com erro"] += 1
    return {
        "citacoes": len(cited) + len(loose),
        "sem_pagina": len(loose),
        "enderecos_citados": len(cited),
        "fichas_citadas": len(cited & records),
        "enderecos_que_nao_sao_ficha": len(cited - records),
        "detalhe_nao_ficha": dict(others.most_common()),
        "fichas_fora_da_tabela": len(records - cited),
        "fichas": len(records),
    }


# --------------------------------------------------------------------------- links
_EXTENSIONS = (".jpg", ".jpeg", ".gif", ".pdf", ".htm", ".html")
_ADDRESS = re.compile(r"https?:/{1,2}|<i>|%3Ci%3E|^www\.|/www\.", re.I)


def link_rows(data: Data) -> list[dict]:
    """Links quebrados e acessos com erro: causa e alternativa já conhecida pelo inventário."""
    alive = {
        r["url"]: r
        for r in data.resources.values()
        if r["estado"] not in {State.MISSING, State.EXTERNAL, State.ERROR}
    }
    names: dict[str, list[str]] = defaultdict(list)
    for url in alive:
        names[url.rsplit("/", 1)[-1].lower()].append(url)
    rows = []
    for r in sorted(data.resources.values(), key=lambda r: r["url"]):
        if r["estado"] not in {State.MISSING, State.ERROR}:
            continue
        cause, found, strength = _alternative(r, alive, names)
        sources = data.links_to[r["id"]]
        rows.append(
            {
                "url": r["url"],
                "tipo": r["tipo"],
                "problema": _problem(r),
                "causa_provavel": cause,
                "alternativa": " | ".join(found),
                "confianca_da_alternativa": strength,
                "recuperavel": "sim" if strength in {"alta", "média", "nova tentativa"} else "não",
                "citacoes": len(sources),
                "exemplo_de_origem": data.resources[sources[0][0]]["url"] if sources else "",
                "detalhe": (r["ultimo_erro"] or "").split("\r")[0].split("\n")[0],
            }
        )
    return rows


def _problem(r: dict) -> str:
    status = r["status_http"]
    if status:
        return f"HTTP {status}" if status < 500 else "HTTP 5xx"
    error = r["ultimo_erro"] or ""
    if "Timeout" in error:
        return "timeout"
    return "falha de rede local" if "getaddrinfo" in error or "Connect" in error else "outros"


def _alternative(r: dict, alive: dict, names: dict) -> tuple[str, list[str], str]:
    url, path = r["url"], urlsplit(r["url"]).path
    root = url[: len(url) - len(path)] if url.endswith(path) else url.split("/", 3)[0]
    last = path.rsplit("/", 1)[-1]
    if r["status_http"] == 403 or (r["estado"] == State.ERROR and "." not in last):
        return "link para uma pasta, que o servidor não lista; não é uma página", [], "-"
    if r["estado"] == State.ERROR:
        return "queda da internet durante o acesso", [url], "nova tentativa"
    if _ADDRESS.search(unquote(path, errors="replace")) or "%3C" in path:
        return "URL malformada: endereço externo gravado como relativo", [], "-"
    if not unquote(last, errors="replace").strip():
        return "URL malformada: endereço em branco", [], "-"
    for extension in _EXTENSIONS:
        if "." not in last and url + extension in alive:
            return "URL malformada: falta a extensão do arquivo", [url + extension], "alta"
    segments = path.strip("/").split("/")
    for cut in range(1, len(segments)):
        candidate = f"{root}/{'/'.join(segments[cut:])}"
        if candidate in alive:
            return "referência interna incorreta: caminho relativo errado", [candidate], "alta"
    same = names.get(last.lower(), [])
    if len(same) == 1:
        return "referência interna incorreta: arquivo em outra pasta", same, "média"
    if same:
        return "referência interna incorreta: arquivo em outra pasta", sorted(same)[:5], "baixa"
    cause = "arquivo ausente do site" if "." in last else "URL malformada: endereço incompleto"
    folder = url.rsplit("/", 1)[0] + "/"
    near = [u for u in alive if u.startswith(folder) and "/" not in u[len(folder) :]]
    close = get_close_matches(url, near, n=3, cutoff=0.97)
    return (cause, close, "baixa") if close else (cause, [], "-")
