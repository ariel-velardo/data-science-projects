"""Diagnóstico do inventário concluído: reúne as auditorias e grava os relatórios. Só lê o banco.

Os CSV usam ponto e vírgula, vírgula decimal e UTF-8 com BOM, como o Excel em português espera. A
planilha é montada em memória, para não deixar arquivo temporário fora do HD.
"""

import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import xlsxwriter

from memoria_ferroviaria import __version__
from memoria_ferroviaria.config.settings import Settings
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.inventory import audit, companies, comparison, images, sizing
from memoria_ferroviaria.inventory.company_decisions import decision_rows
from memoria_ferroviaria.inventory.quality import IMAGES
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso

FOLDER = "control/reports"
WORKBOOK = "inventario_ferroviario_diagnostico.xlsx"
GB = 1024**3
_BYTES = ("media", "mediana", "desvio_padrao", "p90", "p95", "p99", "minimo", "maximo",
          "total_estimado", "ic95_inferior", "ic95_superior", "ic95_normal_inferior",
          "ic95_normal_superior")  # fmt: skip


@dataclass
class Diagnosis:
    gerado_em: str
    estacoes: list[dict]
    completude: list[dict]
    conciliacao: dict
    companhias: list[dict]
    correspondencia: list[dict]
    imagens: list[dict]
    referencia_imagens: dict
    links: list[dict]
    sem_pagina: list[dict]
    dimensionamento: sizing.Sizing | None
    cenarios: list[dict]
    duracao: dict
    paginas_a_reler: int
    paginas_vazias: list[str]
    decomposicao: list[dict] = field(default_factory=list)
    por_classe_atual: list[dict] = field(default_factory=list)
    comparacao: list[dict] = field(default_factory=list)
    novos_recursos: list[dict] = field(default_factory=list)
    divergencias: list[dict] = field(default_factory=list)
    resumo_divergencias: list[dict] = field(default_factory=list)

    def scenario(self, name: str) -> dict:
        return next((r for r in self.cenarios if r["componente"] == name), {})


def diagnose(
    storage: Storage, db: ControlDB, settings: Settings, baseline: ControlDB | None = None
) -> Diagnosis:
    """`baseline`: banco de um backup anterior, para a comparação antes e depois."""
    before = image_classes(baseline) if baseline else {}
    data = audit.load(db)
    stations = audit.station_rows(data)
    names = companies.audit_companies(data.stations)
    measured = sizing.measure(db)
    duration = sizing.duration(db, measured) if measured else {}
    if duration.get("segundos"):
        blocks = duration["itens"] / settings.inventory_limit_max
        duration["pausas"] = blocks * settings.inventory_pause_seconds
        duration["parcelas"] = sizing.duration_parts(duration, measured, settings)
    return Diagnosis(
        now_iso(),
        stations,
        audit.completeness(stations),
        audit.reconciliation(data),
        names.nomes,
        names.ocorrencias,
        _image_rows(db, data, before),
        images.region_check(db),
        audit.link_rows(data),
        audit.missing_page_rows(data),
        measured,
        sizing.scenarios(db, storage, settings, measured) if measured else [],
        duration,
        db.scalar("SELECT COUNT(DISTINCT recurso_id) FROM revisitas WHERE situacao='pendente'"),
        [
            r[0]
            for r in db.query(
                "SELECT url FROM recursos WHERE tipo='pagina' AND status_http=200 "
                "AND tamanho_informado=0 ORDER BY url"
            )
        ],
        sizing.decomposition(db, settings, measured) if measured else [],
        sizing.by_current_class(db, measured) if measured else [],
        comparison.compare(baseline, db) if baseline else [],
        comparison.new_resources(baseline, db) if baseline else [],
        comparison.divergence_rows(db),
        comparison.divergence_summary(db),
    )


def image_classes(db: ControlDB) -> dict[str, str]:
    return dict(
        map(
            tuple,
            db.query(
                "SELECT url, COALESCE(classe, 'sem registro') FROM recursos WHERE tipo='imagem'"
            ),
        )
    )


def _image_rows(db: ControlDB, data: audit.Data, before: dict[str, str]) -> list[dict]:
    names = {f["recurso_id"]: (f["nome"] or {}).get("normalizado") or "" for f in data.stations}
    to_read = {
        r[0]
        for r in db.query(
            "SELECT recurso_id FROM revisitas WHERE situacao='pendente' AND motivo=?", (IMAGES,)
        )
    }
    rows = []
    for item in db.query("SELECT * FROM classificacao_imagens"):
        resource = data.resources[item["recurso_id"]]
        path = urlsplit(resource["url"]).path
        folder, _, file = path.rpartition("/")
        links = data.links_to[item["recurso_id"]]
        pages = sorted({source for source, _ in links})
        relations = {relation for _, relation in links}
        rows.append(
            {
                "url": resource["url"],
                "arquivo": file,
                "extensao": file.rpartition(".")[2].lower() if "." in file else "",
                "pasta": folder,
                "classe_antes": before.get(resource["url"], ""),
                "situacao": item["situacao"],
                "classe": item["classe"],
                "confianca": item["confianca"] or "",
                "precisao_na_referencia": item["precisao"],
                "imagens_de_referencia": item["referencia"],
                "evidencia": item["evidencia"],
                "aparece_como": ", ".join(sorted(relations)),
                "paginas_associadas": len(pages),
                "estacao_exemplo": next((names[p] for p in pages if names.get(p)), ""),
                "pagina_exemplo": data.resources[pages[0]]["url"] if pages else "",
                "sem_confirmacao": item["situacao"] != images.CONFIRMED,
                "pagina_na_lista_de_releitura": any(p in to_read for p in pages),
            }
        )
    rows.sort(key=lambda r: r["url"])
    return rows


# ------------------------------------------------------------------------- tabelas
def outside_rows(d: Diagnosis) -> list[dict]:
    keep = ("id_interno", "codigo", "nome", "uf", "municipio", "tipo_de_pagina", "companhias",
            "linha", "ramal", "situacao_no_indice", "url")  # fmt: skip
    return [{k: r[k] for k in keep} for r in d.estacoes if not r["indices_que_citam"]]


def resource_rows(d: Diagnosis) -> list[dict]:
    if not d.dimensionamento:
        return []
    rows = []
    for stratum in d.dimensionamento.estratos:
        info = stratum.describe()
        rows.append({k: round(v) if k in _BYTES and v is not None else v for k, v in info.items()})
    s = d.dimensionamento
    total = dict.fromkeys(rows[0])
    total |= {
        "categoria": "Total",
        "metodo": "soma",
        **{k: sum(r[k] for r in rows) for k in
           ("populacao", "amostra", "validas", "indisponiveis", "inexistentes_404", "sem_tamanho")},
        "total_estimado": round(s.total),
        "ic95_inferior": round(s.inferior),
        "ic95_superior": round(s.superior),
    }  # fmt: skip
    return [*rows, total]


def storage_rows(d: Diagnosis) -> list[dict]:
    rows = []
    for r in d.cenarios:
        percent = r["componente"].startswith("Percentual")
        line = {"componente": r["componente"], "unidade": "%" if percent else "GB"}
        for name in sizing.SCENARIOS:
            line[name] = round(r[name] if percent else r[name] / GB, 4)
        for name in sizing.SCENARIOS:
            line[f"{name}_bytes"] = None if percent else round(r[name])
        rows.append({**line, "base": r["base"]})
    return rows


def image_summary(d: Diagnosis) -> list[dict]:
    """Antes e depois, por situação, classe e confiança."""
    rows = Counter(
        (r["classe_antes"] or "sem comparação", r["situacao"], r["classe"], r["confianca"])
        for r in d.imagens
    )
    return [
        {"classe_antes": a, "situacao": b, "classe": c, "confianca": e, "imagens": n}
        for (a, b, c, e), n in sorted(rows.items(), key=lambda x: (x[0][1], -x[1]))
    ]


def link_summary(d: Diagnosis) -> list[dict]:
    keys = ("problema", "causa_provavel", "confianca_da_alternativa", "recuperavel")
    rows = Counter(tuple(r[k] for k in keys) for r in d.links)
    return [{**dict(zip(keys, k, strict=True)), "enderecos": n} for k, n in rows.most_common()]


def indicators(d: Diagnosis) -> list[dict]:
    """Números principais. `tipo` separa o que foi contado do que foi estimado."""
    out: list[dict] = []

    def add(group: str, name: str, value, kind: str = "medido", note: str = "") -> None:
        out.append(
            {"grupo": group, "indicador": name, "valor": value, "tipo": kind, "observacao": note}
        )

    c = d.conciliacao
    kinds = Counter(r["tipo_de_pagina"] for r in d.estacoes)
    where = Counter(r["situacao_no_indice"] for r in d.estacoes)
    add("Estações", "Fichas lidas", c["fichas"],
        note=f"{kinds['estação']} estações, {kinds['rotunda']} rotundas e "
        f"{kinds['porto fluvial']} portos fluviais")  # fmt: skip
    add("Estações", "Citações nos índices", c["citacoes"], note="endereços e textos distintos")
    add("Estações", "Citações sem página", c["sem_pagina"])
    possible = [r for r in d.sem_pagina if r["interpretacao"] == "possível estação"]
    add("Estações", "Citações sem página que parecem estações", len(possible),
        note=f"{sum(r['fichas_com_o_mesmo_nome'] > 0 for r in possible)} têm ficha de mesmo nome "
        "para conferir")  # fmt: skip
    add("Estações", "Fichas citadas nas tabelas dos índices", c["fichas_citadas"])
    add("Estações", "Fichas fora das tabelas dos índices", c["fichas_fora_da_tabela"],
        note=f"{where['só com link em página de índice']} têm link em página de índice; "
        f"{where['sem vínculo com índices']} não têm")  # fmt: skip
    add("Estações", "Fichas com código repetido", sum(r["codigo_repetido"] for r in d.estacoes))
    add("Estações", "Fichas com homônimas", sum(r["homonimas"] > 0 for r in d.estacoes))
    add("Estações", "Fichas com par antiga/nova/velha",
        sum(r["par_antiga_nova"] > 0 for r in d.estacoes))  # fmt: skip
    add("Estações", "Fichas citadas em mais de um índice",
        sum(r["indices_que_citam"] > 1 for r in d.estacoes))  # fmt: skip
    pending = sum(r["campos_pendentes"] > 0 for r in d.estacoes)
    add("Qualidade", "Fichas com algum campo a corrigir ou revisar", pending)
    add("Qualidade", "Páginas anotadas para releitura", d.paginas_a_reler)
    types = Counter(r["tipo"] for r in d.companhias)
    entities = {r["entidade_id"] for r in d.companhias if r["entidade_id"]}
    names = {r["nome_extraido"] for r in d.companhias}
    add("Companhias", "Nomes extraídos", len(names))
    add("Companhias", "Entidades propostas", len(entities), "proposta",
        "os nomes originais continuam nas fichas")  # fmt: skip
    decided = Counter(r["situacao"] for r in d.companhias)
    add("Companhias", "Nomes com decisão histórica", decided[companies.DECIDED])
    add("Companhias", "Nomes unidos a outra grafia pelo contexto", decided[companies.CONTEXT],
        "proposta")  # fmt: skip
    add("Companhias", "Nomes pendentes de revisão", decided[companies.PENDING])
    for name in (companies.LINE, companies.SEVERAL, companies.LOOSE, companies.OTHER):
        add("Companhias", f"Nomes do tipo '{name}'", types[name])
    status = Counter(r["situacao"] for r in d.imagens)
    levels = Counter(r["confianca"] for r in d.imagens if r["situacao"] == images.LIKELY)
    before = sum(r["classe_antes"] == "desconhecida" for r in d.imagens)
    add("Imagens", "Imagens de conteúdo", len(d.imagens))
    if before:
        add("Imagens", "Sem classe antes", before)
    add("Imagens", "Classe confirmada", status[images.CONFIRMED])
    add("Imagens", "Classe provável, confiança alta", levels["alta"], "inferido")
    add("Imagens", "Classe provável, confiança baixa", levels["baixa"], "inferido")
    add("Imagens", "Versões reduzidas de outra imagem", status[images.REDUCED_COPY])
    add("Imagens", "Desconhecidas, sem indício", status[images.UNKNOWN])
    add("Imagens", "Sem confirmação por legenda, capa ou endereço",
        len(d.imagens) - status[images.CONFIRMED])  # fmt: skip
    problems = Counter(r["problema"] for r in d.links)
    add("Links", "Links quebrados (HTTP 404)", problems["HTTP 404"])
    add("Links", "Acessos com erro", len(d.links) - problems["HTTP 404"],
        note="; ".join(f"{k}: {n}" for k, n in problems.items() if k != "HTTP 404"))  # fmt: skip
    recoverable = [r for r in d.links if r["recuperavel"] == "sim"]
    add("Links", "Recuperáveis", len(recoverable),
        note="alternativa já conhecida ou nova tentativa")  # fmt: skip
    add(
        "Links",
        "Páginas vazias no servidor",
        len(d.paginas_vazias),
        note="; ".join(d.paginas_vazias),
    )
    if d.dimensionamento:
        s = d.dimensionamento
        add("Recursos", "Recursos internos dimensionados", sum(x.populacao for x in s.estratos))
        expected = round(sum(x.expected_items for x in s.estratos))
        add("Recursos", "Recursos que devem existir", expected,
            "estimado", "descontados os inexistentes da amostra")  # fmt: skip
        add("Armazenamento", "Arquivos originais, em GB", round(s.total / GB, 2), "estimado",
            f"IC95: {number(s.inferior / GB)} a {number(s.superior / GB)} GB")  # fmt: skip
        total, share = d.scenario("Total"), d.scenario("Percentual do espaço livre")
        for name in sizing.SCENARIOS:
            add("Armazenamento", f"Total, cenário {name}, em GB", round(total[name] / GB, 2),
                "estimado", f"{number(share[name], 3)}% do espaço livre")  # fmt: skip
        for name, seconds in (d.duracao.get("segundos") or {}).items():
            add("Duração", f"Coleta contínua, cenário {name}, em horas", round(seconds / 3600, 1),
                "estimado")  # fmt: skip
    return out


def checks(d: Diagnosis) -> list[dict]:
    """Contas que precisam fechar entre as tabelas."""
    c = d.conciliacao
    status = Counter(r["situacao"] for r in d.imagens)
    parts = d.decomposicao[-1] if d.decomposicao else {}
    pairs = [
        ("fichas = citadas nas tabelas + fora delas",
         c["fichas"], c["fichas_citadas"] + c["fichas_fora_da_tabela"]),
        ("citações = endereços + textos sem página",
         c["citacoes"], c["enderecos_citados"] + c["sem_pagina"]),
        ("endereços citados = fichas citadas + outros endereços",
         c["enderecos_citados"], c["fichas_citadas"] + sum(c["detalhe_nao_ficha"].values())),
        ("linhas de estações = fichas", len(d.estacoes), c["fichas"]),
        ("linhas sem página = citações sem página", len(d.sem_pagina), c["sem_pagina"]),
        ("correspondência = fichas somadas de cada nome de companhia",
         len({(r["url"], r["nome_extraido"], r["entidade_id"]) for r in d.correspondencia}),
         sum(r["fichas"] for r in d.companhias)),
        ("imagens = soma das situações", len(d.imagens), sum(status.values())),
        *((f"situações do campo {r['campo']} = fichas",
           sum(r[s] for s in audit.STATUSES), c["fichas"]) for r in d.completude),
        *((f"{name} por categoria = cenário central, em bytes",
           round(parts[name.lower()]), round(d.scenario(name)["central"]))
          for name in ("Bronze", "WARC") if parts),
    ]  # fmt: skip
    return [
        {
            "conferencia": name,
            "esperado": a,
            "encontrado": b,
            "resultado": "ok" if a == b else "ERRO",
        }
        for name, a, b in pairs
    ]


# ------------------------------------------------------------------------ gravação
def number(value: float, digits: int = 2) -> str:
    return f"{value:,.{digits}f}".translate(str.maketrans(",.", ".,"))


def _cell(value):
    if isinstance(value, bool):
        return "sim" if value else "não"
    return "" if value is None else value


def to_csv(rows: list[dict]) -> str:
    text = io.StringIO()
    writer = csv.writer(text, delimiter=";", lineterminator="\r\n")
    if rows:
        writer.writerow(rows[0])
    for row in rows:
        writer.writerow(
            str(v).replace(".", ",") if isinstance(v, float) else v
            for v in map(_cell, row.values())
        )
    return "\ufeff" + text.getvalue()


DICTIONARY = {
    "Resumo": "Números principais; a coluna tipo separa medido, estimado, inferido e proposta.",
    "Antes e depois": "Indicadores medidos no backup e agora, com o mesmo código. Melhoria "
    "positiva é avanço na direção desejada.",
    "Divergências": "Diferenças entre a ficha guardada e a nova leitura. 'mantido': vale o valor "
    "anterior; 'alterado': vale o novo. As duas pedem revisão.",
    "Por categoria": "Bytes de cada categoria na Bronze e no WARC, cenário central.",
    "Dimensionamento": "Tamanho dos arquivos, em bytes, por categoria. HTML e documentos: censo. "
    "Demais: amostra aleatória estratificada e IC95 por bootstrap.",
    "Armazenamento": "Consumo por camada em três cenários. 1 GB = 1.073.741.824 bytes, como no "
    "Windows.",
    "Completude": "Situação de cada campo nas fichas; cada ficha entra em uma situação só.",
    "Estações": "Uma linha por ficha, com valores originais e a situação de cada campo.",
    "Companhias": "Um nome extraído por linha, com o contexto (período, linhas, trecho, sucessão, "
    "estações e estados) e a entidade proposta. A coluna decisao é para preencher.",
    "Correspondência": "Cada companhia de cada ficha: texto original, nome extraído e entidade.",
    "Decisões históricas": "Decisões, com justificativa e fontes, e associações entre nomes.",
    "Imagens resumo": "Classe antes e depois da reclassificação local.",
    "Imagens": "Uma linha por imagem. 'provavel' é inferência pelo nome do arquivo, não fato.",
    "Links resumo": "Links quebrados e acessos com erro, por causa.",
    "Links": "Um endereço por linha, com a alternativa já conhecida pelo inventário.",
    "Citações sem página": "Textos dos índices sem link. Nem todos são estações.",
    "Fora dos índices": "Fichas que não aparecem nas tabelas dos índices.",
    "Conferências": "Contas que precisam fechar entre as abas.",
}  # fmt: skip


def sheets(d: Diagnosis) -> dict[str, list[dict]]:
    return {
        "Resumo": indicators(d),
        "Antes e depois": d.comparacao,
        "Divergências": d.divergencias,
        "Dimensionamento": resource_rows(d),
        "Armazenamento": storage_rows(d),
        "Por categoria": d.decomposicao,
        "Completude": d.completude,
        "Estações": d.estacoes,
        "Companhias": [{**r, "decisao": ""} for r in d.companhias],
        "Correspondência": d.correspondencia,
        "Decisões históricas": decision_rows(),
        "Imagens resumo": image_summary(d),
        "Imagens": d.imagens,
        "Links resumo": link_summary(d),
        "Links": d.links,
        "Citações sem página": d.sem_pagina,
        "Fora dos índices": outside_rows(d),
        "Conferências": checks(d),
    }


def workbook(d: Diagnosis) -> bytes:
    output = io.BytesIO()
    book = xlsxwriter.Workbook(
        output,
        {"in_memory": True, "strings_to_urls": False, "strings_to_formulas": False,
         "strings_to_numbers": False},
    )  # fmt: skip
    head = book.add_format(
        {"bold": True, "bg_color": "#1F4E79", "font_color": "#FFFFFF", "valign": "vcenter",
         "text_wrap": True, "border": 1, "border_color": "#D9D9D9"}
    )  # fmt: skip
    integer, decimal = (book.add_format({"num_format": f}) for f in ("#,##0", "#,##0.00##"))
    wrap = book.add_format({"text_wrap": True, "valign": "top"})
    colors = {
        audit.READ: "#E2EFDA", audit.ABSENT: "#EDEDED", audit.UNREAD: "#FFF2CC",
        audit.INVALID: "#F8CBAD", audit.REVIEW: "#FCE4D6",
    }  # fmt: skip
    marks = {name: book.add_format({"bg_color": color}) for name, color in colors.items()}

    def fill(name: str, rows: list[dict]) -> None:
        sheet = book.add_worksheet(name)
        sheet.hide_gridlines(2)
        if not rows:
            sheet.write_string(0, 0, "Sem dados.")
            return
        columns = list(rows[0])
        for j, column in enumerate(columns):
            sheet.write_string(0, j, column, head)
            sample = [len(str(_cell(r[column]))) for r in rows[:2000]]
            width = min(max([len(column) * 0.8, *sample]) + 2, 60)
            sheet.set_column(j, j, max(width, 9))
        for i, row in enumerate(rows, 1):
            for j, value in enumerate(map(_cell, row.values())):
                if isinstance(value, float) and not value.is_integer():
                    sheet.write_number(i, j, value, decimal)
                elif isinstance(value, int | float):
                    sheet.write_number(i, j, value, integer)
                elif value != "":
                    sheet.write_string(i, j, value)
        sheet.set_row(0, 32)
        sheet.freeze_panes(1, 1)
        sheet.autofilter(0, 0, len(rows), len(columns) - 1)
        for j, column in enumerate(columns):
            if column.startswith("situacao_") and column != "situacao_no_indice":
                for text, style in marks.items():
                    sheet.conditional_format(
                        1, j, len(rows), j,
                        {"type": "cell", "criteria": "==", "value": f'"{text}"', "format": style},
                    )  # fmt: skip

    about = book.add_worksheet("Leia-me")
    about.hide_gridlines(2)
    about.set_column(0, 0, 24)
    about.set_column(1, 1, 110)
    lines = [
        ("Memória Ferroviária", "Diagnóstico do inventário de estacoesferroviarias.com.br"),
        ("Gerado em (UTC)", d.gerado_em),
        ("Versão", __version__),
        ("Escopo", "Só contagens, metadados factuais e endereços. Textos autorais não entram."),
        ("Campo vazio", "Informação que não foi encontrada. Nada foi preenchido por suposição."),
        *DICTIONARY.items(),
    ]
    for i, (name, text) in enumerate(lines):
        about.write_string(i, 0, name, head)
        about.write_string(i, 1, text, wrap)
    for name, rows in sheets(d).items():
        fill(name, rows)
    book.close()
    return output.getvalue()
