"""Correspondência entre os nomes da fonte e as companhias normalizadas. As fichas não mudam.

Grafias diferentes só entram na mesma entidade com evidência de contexto: linha ou ramal, estações
vizinhas, companhias antes e depois e período. O estado é informativo: sozinho, não une nem separa.
Decisões históricas ficam em `company_decisions`, com justificativa e fontes, e valem mais que a
regra. Sem evidência suficiente, o nome fica separado e pendente de revisão.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from memoria_ferroviaria.inventory.company_decisions import (
    ASSOCIATIONS,
    DECISIONS,
    Decision,
)
from memoria_ferroviaria.utils.common import slugify

COMPANY, LINE, LOOSE, SEVERAL, OTHER = (
    "companhia",
    "linha ou ramal",
    "texto solto",
    "mais de uma companhia",
    "órgão, serviço ou trecho a conferir",
)
# Significado das siglas: conhecimento geral, não informado pelo site. A regra fica registrada.
ACRONYMS = {
    "RFFSA": "Rede Ferroviária Federal S.A.",
    "REFESA": "Rede Ferroviária Federal S.A.",
    "FEPASA": "Ferrovia Paulista S.A.",
    "CPTM": "Companhia Paulista de Trens Metropolitanos",
    "CBTU": "Companhia Brasileira de Trens Urbanos",
    "FCA": "Ferrovia Centro-Atlântica",
    "ALL": "América Latina Logística",
    "MRS": "MRS Logística",
    "CVRD": "Companhia Vale do Rio Doce",
    "CFN": "Companhia Ferroviária do Nordeste",
    "RVPSC": "Rede de Viação Paraná-Santa Catarina",
    "VFRGS": "Viação Férrea do Rio Grande do Sul",
    "RMV": "Rede Mineira de Viação",
    "EFCB": "Estrada de Ferro Central do Brasil",
    "EFOM": "Estrada de Ferro Oeste de Minas",
    "CMTC": "Companhia Municipal de Transportes Coletivos",
    "ABPF": "Associação Brasileira de Preservação Ferroviária",
}
_TYPOS = {"FAPASA": "FEPASA", "Supervias": "Supervia"}
_OTHERS = re.compile(
    r"^(Inspetoria Federal|Ramal particular|Trem de Prata|Metr[oô] de|VLT de|Light and Power)", re.I
)
_LINE = re.compile(r"\bkm\b|^(?:Linha|Variante|Tronco|Ramal d[aeo])\b", re.I)
_EXPANSIONS = (
    (r"\bE\s?[.;]\s?F\s?[.;]\s*", "Estrada de Ferro "),
    (r"\bV\.\s?F\.\s?F\.\s*", "Viação Férrea Federal "),
    (r"\bV\.\s?F\.\s*", "Viação Férrea "),
    (r"\bCia\.\s*", "Companhia "),
    (r"\bCie\.\s*", "Compagnie "),
    (r"^C\.\s*(?=Estrada)", "Companhia "),
    (r"\bR\.\s?G\.\s*do\b", "Rio Grande do"),
    (r"\bS\. Paulo\b", "São Paulo"),
    (r"\bRy\.?(?=\s|$)", "Railway"),
    (r"\bCo\.(?=\s|$)", "Company"),
    (r"\b(?:Ltd|Lmtd)\.?(?=\s|$)", "Limited"),
)
SIMILAR = 0.85
_ALIASES = (("goyaz", "goiaz"), ("correia", "correa"), ("nazareth", "nazare"), ("luiz", "luis"),
            ("ytuana", "ituana"), ("bresilien", "bresil"))  # fmt: skip


def describe(name: str) -> dict:
    """Tipo, nome proposto e regras aplicadas a um nome extraído."""
    rules: list[str] = []
    bare = re.sub(r"\s*\([^()]*(?:\([^()]*\)[^()]*)*\)?\s*", " ", name)
    bare = re.sub(r"\s+", " ", bare).strip(" ;")
    if bare != name.strip():
        rules.append("período separado do nome")
    if re.search(r"\se$", bare):
        bare = bare[:-2].strip()
        rules.append("conjunção solta removida do fim")
    if not bare or bare[0].islower():
        return {"tipo": LOOSE, "proposto": "", "chave": "", "regras": rules}
    if _LINE.search(bare):
        return {"tipo": LINE, "proposto": "", "chave": "", "regras": rules}
    parts = [p.strip() for p in bare.split("/") if p.strip()]
    if len(parts) > 1:
        names = [describe(p)["proposto"] or p for p in parts]
        return {
            "tipo": SEVERAL,
            "proposto": " | ".join(names),
            "chave": "",
            "regras": [*rules, "separação por barra"],
        }
    bare = parts[0]
    if match := re.match(r"(.+?)\s+-\s+((?:linha|ramal|circular)\b.+)$", bare, re.I):
        bare = match[1]
        rules.append(f"trecho separado do nome: {match[2]}")
    written = _spell_out(bare)
    if bare in _TYPOS:
        rules.append(f"erro de grafia provável: {bare} por {_TYPOS[bare]}")
        bare = _TYPOS[bare]
    kind = OTHER if _OTHERS.match(bare) else COMPANY
    if bare.upper() in ACRONYMS:
        rules.append(f"sigla {bare.upper()} por extenso (conhecimento geral)")
        proposed = ACRONYMS[bare.upper()]
    else:
        proposed = _spell_out(bare)
        if proposed != bare:
            rules.append("abreviatura por extenso")
    return {
        "tipo": kind,
        "forma": written,
        "proposto": proposed,
        "chave": key(proposed),
        "regras": rules,
    }


def _spell_out(name: str) -> str:
    for pattern, text in _EXPANSIONS:
        name = re.sub(pattern, text, name)
    return re.sub(r"\s+", " ", name).strip()


def key(name: str) -> str:
    """Igual para grafias que só diferem em acento, caixa, pontuação e ligação ('a', 'de')."""
    words = [
        w for w in slugify(name, 200).split("-") if w not in {"a", "de", "do", "da", "e", "the"}
    ]
    text = "-".join(words)
    for old, new in _ALIASES:
        text = text.replace(old, new)
    return text


def _core(name: str) -> str:
    """Parte distintiva do nome, sem 'Companhia', 'Estrada de Ferro' e semelhantes."""
    return re.sub(
        r"(?:^|-)(?:the|companhia|compagnie|estrada-ferro|ferroviaria|ferrovia|railway|company|"
        r"limited|viacao-ferrea)(?=-|$)", "", name
    ).strip("-")  # fmt: skip


def _similar(groups: dict[str, Counter]) -> dict[str, list[str]]:
    """Grupos diferentes com a parte distintiva igual ou quase igual."""
    cores = {k: _core(k) for k in sorted(groups)}
    keys = [k for k, core in cores.items() if core]
    found: dict[str, list[str]] = defaultdict(list)
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            matcher = SequenceMatcher(None, cores[a], cores[b], autojunk=False)
            if matcher.quick_ratio() >= SIMILAR and matcher.ratio() >= SIMILAR:
                found[a].append(groups[b].most_common(1)[0][0])
                found[b].append(groups[a].most_common(1)[0][0])
    return found


# ----------------------------------------------------------------------- contexto
DECIDED, SAME, CONTEXT, PENDING, NOT_COMPANY = (
    "decisão histórica",
    "mesma grafia",
    "grafia unida pelo contexto",
    "pendente de revisão",
    "não é companhia",
)
# Linhas com nome genérico existem em várias ferrovias e não ligam uma à outra.
_GENERIC_LINE = re.compile(
    r"^(?:linha-)?(?:tronco|principal|do-centro|centro|norte|do-norte|sul|do-sul)$"
)
# Companhia vizinha de muitas outras (como a RFFSA) não indica sucessão específica.
MAX_NEIGHBORS = 12


@dataclass
class Context:
    """Onde e quando um nome aparece."""

    fichas: Counter = field(default_factory=Counter)  # por UF
    linhas: Counter = field(default_factory=Counter)
    antes: Counter = field(default_factory=Counter)
    depois: Counter = field(default_factory=Counter)
    estacoes: set[str] = field(default_factory=set)
    vizinhas: set[str] = field(default_factory=set)
    nomes: list[str] = field(default_factory=list)
    kms: list[float] = field(default_factory=list)
    inicio: int | None = None
    fim: int | None = None

    def add(self, o: dict) -> None:
        self.fichas[o["uf"] or "sem UF"] += 1
        if o["linha"]:
            self.linhas[o["linha"]] += 1
        if o["_antes"]:
            self.antes[o["_antes"]] += 1
        if o["_depois"]:
            self.depois[o["_depois"]] += 1
        self.estacoes.add(o["url"])
        self.vizinhas |= o["_vizinhas"]
        self.nomes.append(o["estacao"])
        if o["quilometragem"] is not None:
            self.kms.append(o["quilometragem"])
        years = [y for y in (o["ano_inicio"], o["ano_fim"]) if y]
        if years:
            self.inicio = min(years + ([self.inicio] if self.inicio else []))
            self.fim = max(years + ([self.fim] if self.fim else []))

    def evidence(self, other: "Context", hubs: set[str]) -> tuple[list[str], list[str]]:
        """O que liga os dois nomes: evidência de contexto e dados só informativos."""
        strong, weak = [], []
        lines = {slugify(x): x for x in self.linhas}
        common = [
            text
            for slug, text in lines.items()
            if slug in {slugify(x) for x in other.linhas} and not _GENERIC_LINE.match(slug)
        ]
        if common:
            strong.append(f"mesma linha ou ramal ({', '.join(sorted(common)[:3])})")
        if self.estacoes & other.vizinhas or other.estacoes & self.vizinhas:
            strong.append("estações vizinhas entre si")
        for label, mine, theirs in (
            ("mesma antecessora", self.antes, other.antes),
            ("mesma sucessora", self.depois, other.depois),
        ):
            if shared := sorted((set(mine) & set(theirs)) - hubs):
                strong.append(f"{label} ({', '.join(shared[:3])})")
        if self.estacoes & other.estacoes:
            weak.append("aparecem juntas em uma ficha")
        if self.inicio and other.inicio:
            overlap = self.inicio <= other.fim and other.inicio <= self.fim
            weak.append("períodos se sobrepõem" if overlap else "períodos não se sobrepõem")
        same = sorted(set(self.fichas) & set(other.fichas) - {"sem UF"})
        weak.append(f"estados em comum: {', '.join(same)}" if same else "nenhum estado em comum")
        return strong, weak


@dataclass
class CompanyAudit:
    nomes: list[dict]  # um por nome extraído
    ocorrencias: list[dict]  # um por companhia em cada ficha: a tabela de correspondência


def audit_companies(
    stations: list[dict], decisions: tuple[Decision, ...] = DECISIONS
) -> CompanyAudit:
    occurrences = _occurrences(stations)
    info = {o["nome_extraido"]: describe(o["nome_extraido"]) for o in occurrences}
    around: dict[str, set[str]] = defaultdict(set)
    for o in occurrences:
        for neighbor in (o["_antes"], o["_depois"]):
            if neighbor:
                around[neighbor].add(info[o["nome_extraido"]]["proposto"])
    hubs = {name for name, others in around.items() if len(others) > MAX_NEIGHBORS}

    # 1. Decisões históricas, só no contexto para o qual foram tomadas.
    forms: dict[str, dict[str, Context]] = defaultdict(lambda: defaultdict(Context))
    for o in occurrences:
        data = info[o["nome_extraido"]]
        o["tipo"] = data["tipo"]
        o.update(entidade_id="", entidade="", situacao=NOT_COMPANY, justificativa="", fontes="")
        o["associada_a"] = "; ".join(
            f"{other} ({a.id})"
            for a in ASSOCIATIONS
            if data.get("forma") in a.formas
            for other in a.formas
            if other != data["forma"]
        )
        if not data["chave"]:
            if data["tipo"] == SEVERAL:
                o.update(situacao=PENDING, justificativa="mais de uma companhia no mesmo campo")
            continue
        named = [d for d in decisions if data["forma"] in d.formas]
        if decision := next((d for d in named if d.applies(o)), None):
            o.update(
                entidade_id=decision.entidade_id, entidade=decision.entidade, situacao=DECIDED,
                justificativa=f"{decision.id}: {decision.justificativa}",
                fontes="; ".join(decision.fontes),
            )  # fmt: skip
        elif named:
            o.update(
                entidade_id=f"{data['chave']}-a-conferir", entidade=data["forma"],
                situacao=PENDING,
                justificativa=f"fora do contexto da decisão {named[0].id}",
            )  # fmt: skip
        else:
            forms[data["chave"]][data["forma"]].add(o)

    # 2. Demais nomes: a grafia mais comum e as que o contexto liga a ela.
    entities: dict[tuple[str, str], dict] = {}
    for group_key, spellings in forms.items():
        entities |= _entities(group_key, spellings, hubs)
    for o in occurrences:
        data = info[o["nome_extraido"]]
        if o["tipo"] in (COMPANY, OTHER) and not o["entidade_id"]:
            o.update(entities[(data["chave"], data["forma"])])
            if o["tipo"] == OTHER:
                o.update(situacao=PENDING, justificativa="conferir se é companhia")
    rows = _name_rows(occurrences, info)
    for o in occurrences:
        for name in ("_antes", "_depois", "_vizinhas"):
            del o[name]
    return CompanyAudit(rows, occurrences)


def _occurrences(stations: list[dict]) -> list[dict]:
    out = []
    for facts in stations:
        names = [describe(c["nome"])["proposto"] for c in facts["companhias"]]
        line = facts.get("linha") or facts.get("ramal") or {}
        near = [*(facts.get("estacoes_anteriores") or []), *(facts.get("proximas_estacoes") or [])]
        for i, item in enumerate(facts["companhias"]):
            out.append(
                {
                    "id_estacao": facts.get("id_interno", ""),
                    "codigo": facts.get("codigo") or "",
                    "estacao": (facts.get("nome") or {}).get("normalizado") or "",
                    "uf": facts.get("uf") or "",
                    "linha": line.get("normalizado") or "",
                    "quilometragem": (facts.get("quilometragem") or {}).get("normalizado"),
                    "ordem": i + 1,
                    "texto_original": item["original"],
                    "nome_extraido": item["nome"],
                    "ano_inicio": item.get("ano_inicio"),
                    "ano_fim": item.get("ano_fim"),
                    "url": facts["url_original"],
                    "_antes": names[i - 1] if i else "",
                    "_depois": names[i + 1] if i + 1 < len(names) else "",
                    "_vizinhas": {n["url"] for n in near if n.get("url")},
                }
            )
    return out


def _entities(
    group_key: str, spellings: dict[str, Context], hubs: set[str]
) -> dict[tuple[str, str], dict]:
    """Entidade de cada grafia. Une só com evidência de contexto além do estado."""
    ordered = sorted(spellings, key=lambda s: (-spellings[s].fichas.total(), s))
    main = ordered[0]
    label = describe(main)["proposto"]
    out = {
        (group_key, main): {
            "entidade_id": group_key, "entidade": label, "situacao": SAME, "justificativa": "",
        }
    }  # fmt: skip
    for form in ordered[1:]:
        strong, weak = spellings[form].evidence(spellings[main], hubs)
        if strong:
            entity = {"entidade_id": group_key, "entidade": label, "situacao": CONTEXT}
        else:
            entity = {
                "entidade_id": f"{group_key}-a-conferir-{slugify(form, 200)}",
                "entidade": describe(form)["proposto"],
                "situacao": PENDING,
            }
        reasons = (
            "; ".join([*strong, *weak])
            if strong
            else "; ".join([f"sem evidência que ligue a '{label}'", *weak])
        )
        out[(group_key, form)] = {**entity, "justificativa": reasons}
    return out


def _name_rows(occurrences: list[dict], info: dict[str, dict]) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    labels: dict[str, Counter] = defaultdict(Counter)
    for o in occurrences:
        groups[(o["nome_extraido"], o["entidade_id"])].append(o)
        if o["entidade_id"]:
            labels[o["entidade_id"]][o["entidade"]] += 1
    similar = _similar({k: v for k, v in labels.items()})
    rows = []
    for (name, entity_id), items in groups.items():
        data, context = info[name], Context()
        for o in items:
            context.add(o)
        first = items[0]
        text = lambda counter, n=6: "; ".join(  # noqa: E731
            f"{k}: {v}" for k, v in counter.most_common(n)
        )
        rows.append(
            {
                "nome_extraido": name,
                "tipo": data["tipo"],
                "nome_por_extenso": data["proposto"],
                "entidade_id": entity_id,
                "entidade_proposta": first["entidade"],
                "situacao": first["situacao"],
                "justificativa": first["justificativa"],
                "fontes": first["fontes"],
                "associada_a": first["associada_a"],
                "regras_de_escrita": "; ".join(data["regras"]),
                "nomes_parecidos_nao_unir": "; ".join(similar.get(entity_id, [])),
                "fichas": len({o["url"] for o in items}),
                "estados": text(context.fichas, 30),
                "ano_mais_antigo": context.inicio,
                "ano_mais_recente": context.fim,
                "linhas_e_ramais": text(context.linhas),
                "km_menor": min(context.kms, default=None),
                "km_maior": max(context.kms, default=None),
                "antecessoras": text(context.antes),
                "sucessoras": text(context.depois),
                "estacoes": "; ".join(n for n in context.nomes[:5] if n),
                "exemplo_original": first["texto_original"],
                "exemplo_url": first["url"],
            }
        )
    rows.sort(key=lambda r: (-r["fichas"], r["nome_extraido"]))
    return rows
