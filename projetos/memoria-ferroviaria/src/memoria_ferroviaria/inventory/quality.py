"""Reprocessamento local e relatório de qualidade. Nada aqui acessa o site."""

import csv
import io
import json
import re
from collections import Counter

from memoria_ferroviaria.database.control import REDUCED, UNKNOWN_CLASS, ControlDB, State
from memoria_ferroviaria.inventory.revision import merge_facts
from memoria_ferroviaria.parsers.media import is_map_url
from memoria_ferroviaria.parsers.station import PARSER_VERSION, READING_VERSION, reinterpret
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso, stamp

IMAGES = "classificar_imagens"
INCOMPLETE = "ficha_incompleta"
UNKNOWN_DATE = re.compile(
    r"^\W*([ns]\s*/?\s*d\.?|\?+|-+|desconhecid[oa]|nenhuma informação)?\W*$", re.I
)
_DATE_FIELDS = ("inauguracao", "fechamento", "demolicao", "construcao_predio")


def reclassify(db: ControlDB) -> dict[str, int]:
    """Aproveita o que já está no banco e anota as páginas que só uma nova leitura resolve.

    Pelo endereço dá para reconhecer mapas. Separar fotografia de recorte depende da legenda, que o
    inventário não guarda. Pode ser repetido: só mexe no que ainda está sem classe.
    """
    rows = db.query(
        "SELECT id, url, classe FROM recursos WHERE tipo='imagem' AND papel='conteudo' "
        "AND estado<>? AND COALESCE(classe, ?)=?",
        (State.EXTERNAL, UNKNOWN_CLASS, UNKNOWN_CLASS),
    )
    maps = [r["id"] for r in rows if is_map_url(r["url"])]
    unknown = [r["id"] for r in rows if r["classe"] is None and not is_map_url(r["url"])]
    with db.tx() as c:
        c.executemany("UPDATE recursos SET classe='mapa' WHERE id=?", [(i,) for i in maps])
        c.executemany(
            "UPDATE recursos SET classe=? WHERE id=?", [(UNKNOWN_CLASS, i) for i in unknown]
        )
    # Páginas lidas antes de a associação entre página e imagem ser guardada.
    pages = [
        (r[0], IMAGES)
        for r in db.query(
            "SELECT f.recurso_id FROM fatos_estacao f WHERE CAST(f.versao_parser AS INTEGER)<? "
            "AND NOT EXISTS ("
            "SELECT 1 FROM midias_pagina m WHERE m.pagina_id=f.recurso_id) AND EXISTS ("
            "SELECT 1 FROM vinculos v JOIN recursos r ON r.id=v.destino_id "
            "WHERE v.origem_id=f.recurso_id AND r.papel='conteudo' AND r.classe=?)",
            (READING_VERSION, UNKNOWN_CLASS),
        )
    ]
    for row in db.query(
        "SELECT recurso_id, dados FROM fatos_estacao WHERE CAST(versao_parser AS INTEGER)<? "
        "AND dados IS NOT NULL",
        (READING_VERSION,),
    ):
        facts = json.loads(row["dados"])
        lost = any(re.search(r"\bkm\b", c["nome"]) for c in facts["companhias"])
        split = not any("vizinhas não separadas" in text for text in facts["alertas"])
        if lost or not (facts["nome"] and facts["companhias"] and split):
            pages.append((row["recurso_id"], INCOMPLETE))
    db.mark_revisits(pages)
    reasons = Counter(reason for _, reason in pages)
    return {
        "mapas_reconhecidos": len(maps),
        "marcadas_desconhecidas": len(unknown),
        "paginas_a_revisitar": len({page for page, _ in pages}),
        "por_imagens": reasons[IMAGES],
        "por_ficha_incompleta": reasons[INCOMPLETE],
    }


def refresh_facts(db: ControlDB) -> int:
    """Aplica o parser atual aos textos originais já guardados. Devolve as fichas alteradas."""
    changed = 0
    for row in db.query(
        "SELECT * FROM fatos_estacao WHERE versao_parser<>? AND dados IS NOT NULL AND recurso_id "
        "NOT IN (SELECT recurso_id FROM revisitas WHERE situacao='pendente')",
        (PARSER_VERSION,),
    ):
        old = json.loads(row["dados"])
        new, changes = merge_facts(old, reinterpret(old))
        if new == old:
            continue
        changed += 1
        # A versão continua a da leitura da página: o que não foi guardado não foi refeito.
        db.save_facts(
            row["recurso_id"],
            parser=row["versao_parser"],
            data=new,
            layout=row["leiaute"],
            seconds=row["segundos"],
            error=row["erro"],
            changes=changes,
            origin="textos guardados",
        )
    return changed


def is_dated(item: dict) -> bool:
    """Data interpretada, mesmo sem limites exatos: "anos 1950?" é uma década conhecida."""
    return bool(item["normalizado"] or item["inicio"]) or item["precisao"] != "desconhecida"


def suspicious_company(company: dict) -> str | None:
    """Motivo para conferir o nome, ou None."""
    name = company["nome"]
    if re.search(r"\bkm\b", name):
        return "parece linha, não companhia"
    if not name or name[0].islower() or re.search(r"\se$", name):
        return "texto solto"
    if re.search(r"[()]", name):
        return "período não separado do nome"
    start, end = company["ano_inicio"], company["ano_fim"]
    if start and end and end < start:
        return "período invertido"
    return None


def _date_problem(item: dict) -> str | None:
    if item["normalizado"] or item["inicio"] or item["precisao"] != "desconhecida":
        return None
    if item["observacao"]:
        return item["observacao"]
    # "n/d (já demolido)" é data ausente, não inválida.
    text = re.sub(r"\([^()]*\)\s*$", "", item["original"])
    return None if UNKNOWN_DATE.match(text) else "texto não interpretado como data"


def missing_fields(facts: dict) -> list[str]:
    """Campos essenciais ausentes na ficha."""
    missing = [f for f in ("codigo", "nome", "uf", "municipio", "companhias") if not facts[f]]
    if not (facts["linha"] or facts["ramal"]):
        missing.append("linha")
    if not any(map(is_dated, facts["inauguracao"])):
        missing.append("inauguracao")
    return missing


def quality(db: ControlDB) -> tuple[dict, list[dict]]:
    """Resumo e lista de ocorrências. Só valores medidos."""
    issues: list[dict] = []
    total, complete, partial = 0, 0, 0
    absent: Counter = Counter()

    def add(kind: str, url: str, facts: dict | None, detail: str) -> None:
        name = (facts or {}).get("nome") or {}
        issues.append(
            {
                "problema": kind,
                "url": url,
                "codigo": (facts or {}).get("codigo") or "",
                "estacao": name.get("normalizado") or "",
                "detalhe": detail,
            }
        )

    for row in db.query(
        "SELECT r.url, f.dados, f.erro FROM fatos_estacao f JOIN recursos r ON r.id=f.recurso_id "
        "ORDER BY r.url"
    ):
        partial += row["erro"] is not None
        if row["dados"] is None:
            continue
        total += 1
        facts, url = json.loads(row["dados"]), row["url"]
        missing = missing_fields(facts)
        absent.update(missing)
        complete += not missing and row["erro"] is None
        if missing:
            add("ficha_incompleta", url, facts, ", ".join(missing))
        for name in _DATE_FIELDS:
            for item in facts[name]:
                if problem := _date_problem(item):
                    add("data_invalida", url, facts, f"{name}: '{item['original']}': {problem}")
        for company in facts["companhias"]:
            if reason := suspicious_company(company):
                add("companhia_suspeita", url, facts, f"'{company['original']}': {reason}")
    for row in db.query(
        "SELECT url, etapa, excecao, mensagem, ocorrido_em FROM falhas_extracao "
        "WHERE situacao='pendente' ORDER BY id"
    ):
        detail = f"{row['ocorrido_em']} {row['etapa']}: {row['excecao']}: {row['mensagem']}"
        add("falha_extracao", row["url"], None, detail)
    revisits = db.query(
        "SELECT r.url, v.motivo FROM revisitas v JOIN recursos r ON r.id=v.recurso_id "
        "WHERE v.situacao='pendente' ORDER BY r.url, v.motivo"
    )
    for row in revisits:
        add("revisita_pendente", row["url"], None, row["motivo"])
    kinds = Counter(issue["problema"] for issue in issues)
    images = dict(
        db.query(
            f"SELECT CASE WHEN COALESCE(classe, ?)=? AND {REDUCED} THEN 'versao_reduzida' "
            "ELSE COALESCE(classe, 'sem registro') END, COUNT(*) FROM recursos WHERE tipo='imagem' "
            "AND papel='conteudo' AND estado NOT IN (?,?) GROUP BY 1",
            (UNKNOWN_CLASS, UNKNOWN_CLASS, State.EXTERNAL, State.MISSING),
        )
    )
    summary = {
        "gerado_em": now_iso(),
        "paginas_lidas": db.scalar(
            "SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND categoria IS NOT NULL"
        ),
        "fichas": total,
        "fichas_completas": complete,
        "fichas_incompletas": kinds["ficha_incompleta"],
        "fichas_com_falha_de_extracao": partial,
        "municipios_ausentes": absent["municipio"],
        "estados_ausentes": absent["uf"],
        "inauguracoes_sem_data": absent["inauguracao"],
        "campos_ausentes": dict(absent.most_common()),
        "datas_invalidas": kinds["data_invalida"],
        "companhias_suspeitas": kinds["companhia_suspeita"],
        "imagens_por_classe": images,
        "imagens_sem_classificacao": images.get(UNKNOWN_CLASS, 0) + images.get("sem registro", 0),
        "falhas_de_extracao_pendentes": kinds["falha_extracao"],
        "paginas_a_revisitar": len({row["url"] for row in revisits}),
        "revisitas_por_motivo": dict(Counter(row["motivo"] for row in revisits)),
        "criterio_ficha_completa": "código, nome, UF, município, companhia, linha ou ramal e data "
        "de inauguração presentes, sem falha de extração",
    }
    return summary, issues


def write_quality(storage: Storage, db: ControlDB) -> tuple[dict, str, str]:
    summary, issues = quality(db)
    base = f"control/reports/qualidade-{stamp()}"
    storage.write_json(f"{base}.json", summary)
    text = io.StringIO()
    fields = ["problema", "url", "codigo", "estacao", "detalhe"]
    writer = csv.DictWriter(text, fields, delimiter=";", lineterminator="\n")
    writer.writeheader()
    writer.writerows(issues)
    # O BOM faz o Excel reconhecer os acentos.
    storage.write_text(f"{base}.csv", "\ufeff" + text.getvalue())
    return summary, f"{base}.json", f"{base}.csv"
