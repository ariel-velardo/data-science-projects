"""Relatórios em Markdown do diagnóstico. Os números vêm do resultado; o texto explica o método."""

from collections import Counter
from datetime import datetime

from memoria_ferroviaria import __version__
from memoria_ferroviaria.inventory import sizing
from memoria_ferroviaria.inventory.company_decisions import decision_rows
from memoria_ferroviaria.inventory.diagnosis import (
    FOLDER,
    GB,
    WORKBOOK,
    Diagnosis,
    image_summary,
    indicators,
    link_summary,
    number,
    outside_rows,
    resource_rows,
    storage_rows,
    to_csv,
    workbook,
)
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import human_size


def _show(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "sim" if value else "não"
    if isinstance(value, float):
        return number(value)
    return number(value, 0) if isinstance(value, int) else str(value).replace("|", "/")


def _table(rows: list[dict], names: dict[str, str] | None = None) -> str:
    if not rows:
        return "Sem dados.\n"
    names = names or {k: k.replace("_", " ") for k in rows[0]}
    lines = [
        "| " + " | ".join(names.values()) + " |",
        "|" + "|".join("---:" if _numeric(rows, k) else "---" for k in names) + "|",
    ]
    lines += ["| " + " | ".join(_show(r[k]) for k in names) + " |" for r in rows]
    return "\n".join(lines) + "\n"


def _numeric(rows: list[dict], key: str) -> bool:
    return all(isinstance(r[key], int | float | None) for r in rows)


def _header(title: str, d: Diagnosis) -> str:
    local = datetime.fromisoformat(d.gerado_em).astimezone().strftime("%d/%m/%Y %H:%M")
    return f"# {title}\n\nGerado em {local}, versão {__version__}. Só dados do inventário.\n"


def executive(d: Diagnosis) -> str:
    c = d.conciliacao
    groups: dict[str, list[dict]] = {}
    for item in indicators(d):
        groups.setdefault(item["grupo"], []).append(item)
    parts = [_header("Resumo executivo do inventário", d)]
    columns = {"indicador": "Indicador", "valor": "Valor", "tipo": "Tipo", "observacao": "Nota"}
    parts += [f"## {name}\n\n{_table(rows, columns)}" for name, rows in groups.items()]
    others = ", ".join(f"{k}: {n}" for k, n in c["detalhe_nao_ficha"].items())
    kinds = Counter(r["interpretacao"] for r in d.sem_pagina)
    parts.append(
        "## Por que 5.360 citações, 424 sem página e 5.018 fichas não se contradizem\n\n".replace(
            "5.360 citações, 424 sem página e 5.018 fichas",
            f"{_show(c['citacoes'])} citações, {_show(c['sem_pagina'])} sem página e "
            f"{_show(c['fichas'])} fichas",
        )
        + f"- {_show(c['citacoes'])} citações = {_show(c['enderecos_citados'])} endereços + "
        f"{_show(c['sem_pagina'])} textos sem link.\n"
        f"- {_show(c['enderecos_citados'])} endereços = {_show(c['fichas_citadas'])} fichas + "
        f"{_show(c['enderecos_que_nao_sao_ficha'])} que não são ficha ({others}).\n"
        f"- {_show(c['fichas'])} fichas = {_show(c['fichas_citadas'])} citadas nas tabelas + "
        f"{_show(c['fichas_fora_da_tabela'])} encontradas por outros links.\n"
        "- Os textos sem link são: "
        + "; ".join(f"{k}: {n}" for k, n in kinds.most_common())
        + ".\n"
    )
    parts.append("## Completude das fichas\n\n" + _table(d.completude))
    decisions = "\n".join(
        f"- **{r['nome']}** ({r['situacao']}): "
        + "; ".join(x for x in (r["decisao"], r["justificativa"], r["ressalva"]) if x)
        + f". Fontes: {r['fontes']}"
        for r in decision_rows()
    )
    parts.append(f"## Decisões históricas sobre companhias\n\n{decisions}\n")
    parts.append(
        "## Imagens: antes e depois\n\n"
        + _table(image_summary(d))
        + "\n'provavel' é inferência pelo nome do arquivo. A classe oficial só muda por legenda, "
        "capa ou endereço de mapa.\n"
    )
    parts.append("## Links quebrados e acessos com erro\n\n" + _table(link_summary(d)))
    parts.append("## Limitações\n\n" + "\n".join(f"- {x}" for x in limitations(d)) + "\n")
    return "\n".join(parts)


def limitations(d: Diagnosis) -> list[str]:
    out = [
        "Campos 'presente, não interpretada' trazem texto na página que o parser não interpreta; o "
        "texto original está na ficha.",
        "Nome ausente está como 'presente, não interpretada' e município ausente como 'ausente na "
        "fonte' com base em 10 páginas conferidas, não em todas.",
        "Textos históricos, depoimentos, legendas e créditos não foram guardados nesta etapa; só "
        "foram contados.",
        "Companhias com a mesma grafia foram tratadas como a mesma empresa, sem conferência "
        "histórica caso a caso.",
        "A expansão das siglas das companhias é conhecimento geral, não informação do site.",
        "Alternativas para links quebrados vêm do próprio inventário e não foram conferidas uma a "
        "uma.",
    ]
    check = d.referencia_imagens
    if check["alta"]["testadas"]:
        text = ", ".join(
            f"{name}: {number(v['acertos'] / v['testadas'] * 100, 1)}% de {v['testadas']}"
            for name, v in check.items()
            if v["testadas"]
        )
        out.append(
            "A classe provável das imagens vem do nome do arquivo e não foi conferida na página. "
            f"Acerto em São Paulo da regra aprendida nos outros estados: {text}."
        )
    if d.dimensionamento:
        out += [
            "O tamanho das mídias é o informado pelo servidor (Content-Length); nenhum arquivo foi "
            "baixado para conferir.",
            "Recursos que nenhuma página cita não aparecem no inventário. O cenário conservador "
            "supõe 5%.",
            "Silver, Gold, crescimento do SQLite e cabeçalhos do WARC são hipóteses declaradas.",
        ]
    return out


def statistics(d: Diagnosis) -> str:
    s = d.dimensionamento
    parts = [_header("Dimensionamento estatístico", d)]
    if s is None:
        return parts[0] + "\nA amostra ainda não foi medida: execute `amostrar`.\n"
    sampled = [x for x in s.estratos if not x.censo]
    parts.append(
        "## Método\n\n"
        f"- Amostra aleatória estratificada, semente {s.semente}: cada categoria é ordenada pelo "
        "SHA-256 de `semente:URL` e os primeiros itens são medidos.\n"
        "- Tamanho pelo Content-Length de requisições HEAD, uma por vez, com 3 s de intervalo. "
        "Nenhum arquivo foi baixado.\n"
        "- HTML: censo, com o tamanho real das páginas lidas no inventário.\n"
        f"- IC95 por bootstrap dentro de cada categoria ({_show(sizing.REPLICAS)} réplicas), "
        "porque as distribuições são assimétricas. O intervalo normal aparece só para comparar.\n"
        "- Categorias medidas por inteiro não têm intervalo: não há incerteza de amostragem.\n"
    )
    rows = resource_rows(d)
    count = {
        "categoria": "Categoria", "metodo": "Método", "populacao": "População",
        "amostra": "Amostra", "validas": "Válidas", "indisponiveis": "Indisponíveis",
        "inexistentes_404": "404", "sem_tamanho": "Sem tamanho",
    }  # fmt: skip
    parts.append("## População e amostra\n\n" + _table(rows, count))
    kb = [
        {k: (v / 1024 if k in _KB and v is not None else v) for k, v in r.items()}
        for r in rows
        if r["metodo"] != "soma"
    ]
    parts.append("## Tamanho por arquivo, em KB\n\n" + _table(kb, {"categoria": "Categoria"} | _KB))
    totals = [
        {
            "c": r["categoria"],
            "t": r["total_estimado"] / GB if r["total_estimado"] is not None else None,
            "i": _interval(r["ic95_inferior"], r["ic95_superior"]),
            "n": _interval(r["ic95_normal_inferior"], r["ic95_normal_superior"]),
        }
        for r in rows
    ]
    names = {"c": "Categoria", "t": "Total (GB)", "i": "IC95 bootstrap", "n": "IC95 normal"}
    parts.append("## Total estimado\n\n" + _table(totals, names))
    missing = sum(x.inexistentes for x in sampled)
    unknown = sum(x.sem_tamanho + x.pendentes for x in s.estratos)
    parts.append(
        "## Itens sem tamanho\n\n"
        f"- Inexistentes na amostra (404): {missing}. Contam como zero no total, porque a mesma "
        "proporção da população não ocupará espaço. Não entram na média por arquivo.\n"
        f"- Sem tamanho por outra razão: {unknown}. Ficam fora da média e são listados acima. No "
        "cenário conservador, cada um pesa como o percentil 95 da categoria.\n"
    )
    parts.append(
        "## Cenários de armazenamento, em GB\n\n"
        + _table(
            storage_rows(d),
            {"componente": "Componente", "unidade": "Unidade", "otimista": "Otimista",
             "central": "Central", "conservador": "Conservador", "base": "Base"},
        )
    )  # fmt: skip
    parts.append(
        "## O que cada camada contém, sem dupla contagem\n\n"
        "HTML, imagens e documentos aparecem em duas cópias físicas: os arquivos da Bronze e os "
        "registros do WARC. As duas ocupam espaço, por isso as duas entram no total. As categorias "
        "abaixo detalham essas camadas e não são somadas de novo. Silver, Gold, SQLite, "
        "temporários e backups não contêm imagens.\n\n"
        + _table(
            [{k: v / MB if k not in ("categoria", "itens") else v for k, v in r.items()}
             for r in d.decomposicao],
            {"categoria": "Categoria", "itens": "Itens esperados", "originais": "Originais (MB)",
             "arredondamento_ntfs": "Blocos do NTFS (MB)", "manifestos": "Manifestos (MB)",
             "bronze": "Bronze (MB)", "warc": "WARC (MB)"},
        )
    )  # fmt: skip
    parts.append(
        "### As mesmas medições, pela classe de hoje\n\n"
        "A tabela acima usa a classe que cada imagem tinha no sorteio, porque é ela que define o "
        "peso de cada medição. Aqui o mesmo total é repartido pela classe atual. Categorias com "
        "poucas medições são imprecisas.\n\n"
        + _table(
            [{**r, "originais": r["originais"] / MB} for r in d.por_classe_atual],
            {
                "categoria": "Categoria",
                "itens_no_sorteio": "Itens no sorteio",
                "itens_hoje": "Itens hoje",
                "medidos": "Arquivos medidos",
                "originais": "Originais (MB)",
            },
        )
    )
    if seconds := d.duracao.get("segundos"):
        pace = d.duracao["segundos_por_acesso"]
        lines = [
            {"c": k, "p": pace[k], "h": seconds[k] / 3600, "d": seconds[k] / 86400,
             "b": (seconds[k] + d.duracao["pausas"]) / 86400}
            for k in sizing.SCENARIOS
        ]  # fmt: skip
        head = {"c": "Cenário", "p": "Segundos por acesso", "h": "Horas", "d": "Dias",
                "b": "Dias, com pausas entre blocos"}  # fmt: skip
        parts.append(
            f"## Duração da coleta\n\n{_show(round(d.duracao['itens']))} itens, no ritmo de "
            f"{d.duracao['blocos_medidos']} blocos do inventário (menor, médio e percentil 95), "
            "rodando sem interrupção. O ritmo foi medido em páginas; imagens maiores podem "
            "demorar mais."
            "\n\n" + _table(lines, head)
        )
        extra = d.duracao["parcelas"]
        inside = sum(r["horas"] for r in extra if r["no_central"] == "dentro")
        parts.append(
            "### Composição do cenário central\n\n"
            + _table(
                extra,
                {"parcela": "Parcela", "quantidade": "Quantidade", "segundos_cada": "Segundos cada",
                 "horas": "Horas", "no_central": "Dentro ou fora do central"},
            )
            + f"\nDentro do cenário central: {number(inside, 1)} h. Com as parcelas de fora: "
            f"{number(sum(r['horas'] for r in extra), 1)} h. O tempo de transferência de imagens "
            "grandes não foi medido.\n"
        )  # fmt: skip
    largest = max((max(x.valores), x.nome) for x in s.estratos if x.valores)
    parts.append(
        f"Maior arquivo observado: {human_size(largest[0])} "
        f"({sizing.LABELS.get(largest[1], largest[1])}).\n"
    )
    parts.append("## Limitações\n\n" + "\n".join(f"- {x}" for x in limitations(d)) + "\n")
    return "\n".join(parts)


MB = 1024**2
_KB = {
    "media": "Média", "mediana": "Mediana", "desvio_padrao": "Desvio padrão", "p90": "P90",
    "p95": "P95", "p99": "P99", "minimo": "Mínimo", "maximo": "Máximo",
}  # fmt: skip


def _interval(low, high) -> str:
    return "-" if low is None else f"{number(low / GB)} a {number(high / GB)}"


def comparative(d: Diagnosis) -> str:
    parts = [_header("Releitura: antes e depois", d)]
    names = {
        "indicador": "Indicador", "antes": "Antes", "depois": "Depois", "diferenca": "Diferença",
        "diferenca_percentual": "Diferença (%)", "sentido": "Sentido",
        "melhoria_absoluta": "Melhoria", "melhoria_percentual": "Melhoria (%)",
    }  # fmt: skip
    parts.append(
        "Os dois lados foram medidos com o mesmo código, sobre o backup e sobre o banco atual. "
        "Melhoria positiva é avanço na direção desejada; percentual sobre o valor de antes.\n"
    )
    for group in dict.fromkeys(r["grupo"] for r in d.comparacao):
        rows = [r for r in d.comparacao if r["grupo"] == group]
        parts.append(f"## {group}\n\n{_table(rows, names)}")
    parts.append("## Recursos que não existiam no backup\n\n" + _table(d.novos_recursos))
    parts.append(
        "## Divergências entre as leituras\n\n"
        "Os dois valores ficam guardados. 'mantido': a nova leitura não trouxe o dado, ou trouxe "
        "um indício diferente, e vale o anterior. 'alterado': a página traz outro texto e "
        "vale o novo. As duas situações ficam para revisão.\n\n" + _table(d.resumo_divergencias)
    )
    return "\n".join(parts)


def write_diagnosis(storage: Storage, d: Diagnosis) -> list[str]:
    tables = {
        "qualidade_estacoes.csv": d.estacoes,
        "qualidade_companhias.csv": [{**r, "decisao": ""} for r in d.companhias],
        "companhias_correspondencia.csv": d.correspondencia,
        "companhias_decisoes.csv": decision_rows(),
        "imagens_classificacao.csv": d.imagens,
        "links_quebrados.csv": d.links,
        "estacoes_sem_pagina.csv": d.sem_pagina,
        "estacoes_fora_dos_indices.csv": outside_rows(d),
        "recursos_por_categoria.csv": resource_rows(d),
        "estimativa_armazenamento.csv": storage_rows(d),
        "armazenamento_por_categoria.csv": d.decomposicao,
        "divergencias_releitura.csv": d.divergencias,
    }
    texts = {"resumo_executivo.md": executive(d), "dimensionamento_estatistico.md": statistics(d)}
    if d.comparacao:
        tables["comparativo_releitura.csv"] = d.comparacao
        texts["comparativo_releitura.md"] = comparative(d)
    paths = [
        *(storage.write_text(f"{FOLDER}/{name}", text) for name, text in texts.items()),
        *(storage.write_text(f"{FOLDER}/{name}", to_csv(rows)) for name, rows in tables.items()),
        storage.write_bytes(f"{FOLDER}/{WORKBOOK}", workbook(d)),
    ]
    return [str(p) for p in paths]
