"""Junta uma nova leitura à ficha já guardada, sem perder o que era válido.

Nada aqui acessa o site nem grava: as diferenças são devolvidas para a tabela `divergencias`.
"""

import re

from memoria_ferroviaria.parsers.values import is_municipality, is_unnamed

RECOVERED = "recuperado"  # estava vazio
REREAD = "reinterpretado"  # mesmo texto na página, interpretação nova
FIXED = "corrigido"  # o valor antigo era sabidamente errado
CHANGED = "alterado"  # texto diferente do anterior: conferir
KEPT = "mantido"  # a nova leitura veio vazia ou pior: vale o valor anterior; conferir
TO_REVIEW = frozenset({CHANGED, KEPT})
NEIGHBORS_ALERT = "vizinhas não separadas"
KEPT_NOTE = "valor da leitura anterior mantido: "

# Campos que só fazem sentido juntos: trocar um e manter o outro misturaria duas leituras.
GROUPS = (
    ("linha", "ramal"),
    ("estacoes_anteriores", "proximas_estacoes"),
    *(
        (name,)
        for name in (
            "codigo",
            "nome",
            "nomes_anteriores",
            "uf",
            "municipio",
            "municipios_anteriores",
            "companhias",
            "quilometragem",
            "altitude_m",
            "inauguracao",
            "fechamento",
            "demolicao",
            "construcao_predio",
            "uso_informado",
            "trilhos",
            "conservacao",
            "coordenadas",
            "autor_pagina",
            "atualizacao_pagina",
        )
    ),
)
_INTERPRETED = ("normalizado", "inicio", "ano_inicio", "ano_fim")


def _items(value) -> list:
    return value if isinstance(value, list) else [value] if value else []


def _sources(value) -> list:
    """O que a página diz, sem a interpretação."""
    return [
        (v.get("original") or (v.get("nome"), v.get("url"))) if isinstance(v, dict) else v
        for v in _items(value)
    ]


def _known(value) -> int:
    """Quantas partes do valor foram interpretadas."""
    return sum(
        v.get(key) is not None for v in _items(value) if isinstance(v, dict) for key in _INTERPRETED
    )


def _known_error(name: str, value) -> bool:
    """Leituras antigas sabidamente erradas: linha ou município como companhia, "?" como nome."""
    if name == "companhias":
        return any(
            re.search(r"\bkm\b", c["nome"]) or is_municipality(c["nome"]) for c in value or []
        )
    return name == "municipio" and bool(value) and is_unnamed(value["normalizado"])


def merge_facts(old: dict, new: dict) -> tuple[dict, list[dict]]:
    """Ficha final e diferenças. Vale a leitura nova, menos onde ela perdeu informação."""
    merged, changes = dict(new), []
    for group in GROUPS:
        before = {name: old.get(name) for name in group}
        after = {name: new.get(name) for name in group}
        if before == after:
            continue
        lost = any(before.values()) and not any(after.values())
        same_text = all(_sources(before[n]) == _sources(after[n]) for n in group)
        worse = same_text and sum(map(_known, before.values())) > sum(map(_known, after.values()))
        wrong = _known_error(group[0], before[group[0]])
        for name in group:
            if before[name] == after[name]:
                continue
            if wrong:
                kind = FIXED
                merged["alertas"] = [a for a in merged["alertas"] if a != KEPT_NOTE + name]
            elif lost or worse:
                kind = KEPT
                merged[name] = before[name]
            elif not before[name]:
                # O outro campo do grupo mudou também: não é só um vazio preenchido.
                filled = all(not before[n] or before[n] == after[n] for n in group)
                kind = RECOVERED if filled else CHANGED
            else:
                kind = REREAD if same_text else CHANGED
            changes.append(
                {"campo": name, "tipo": kind, "anterior": before[name], "novo": after[name]}
            )
        if lost and "estacoes_anteriores" in group:
            merged["alertas"] = [a for a in merged["alertas"] if NEIGHBORS_ALERT not in a]
    kept = sorted(c["campo"] for c in changes if c["tipo"] == KEPT)
    if kept:
        merged["alertas"] = [*merged["alertas"], KEPT_NOTE + ", ".join(kept)]
    return merged, changes
