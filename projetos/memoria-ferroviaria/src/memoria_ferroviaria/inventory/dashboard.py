"""Painel local em um único arquivo HTML, que abre sem internet. Só mostra o que tem dado real."""

import json
from collections import Counter
from datetime import datetime
from html import escape

from plotly.offline import get_plotlyjs

from memoria_ferroviaria import __version__
from memoria_ferroviaria.config.settings import Settings
from memoria_ferroviaria.database.control import ControlDB, State
from memoria_ferroviaria.inventory.census import CLASS_NAMES, Census, count, percent, take_census
from memoria_ferroviaria.inventory.diagnosis import (
    GB,
    Diagnosis,
    diagnose,
    image_summary,
    link_summary,
    storage_rows,
)
from memoria_ferroviaria.inventory.estimate import Quantity, estimate
from memoria_ferroviaria.inventory.summary import stored_bytes
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import human_size, now_iso

DASHBOARD = "control/reports/dashboard.html"
TOP_COMPANIES = 15
MAX_ROWS = 200


def write_dashboard(
    storage: Storage, db: ControlDB, settings: Settings, diagnosis: Diagnosis | None = None
) -> str:
    census = take_census(db)
    items = estimate(db, settings, storage)
    # O diagnóstico depende da amostra; sem ela, o painel mostra só o andamento.
    if diagnosis is None and db.scalar("SELECT COUNT(*) FROM amostra_estratos"):
        diagnosis = diagnose(storage, db, settings)
    storage.write_text(DASHBOARD, render(storage, db, settings, census, items, diagnosis))
    return DASHBOARD


def render(
    storage: Storage,
    db: ControlDB,
    settings: Settings,
    c: Census,
    items: list[Quantity],
    d: Diagnosis | None = None,
) -> str:
    charts: list[dict] = []
    body = [_progress(db, c, settings.retry_times), _tiles(c, d)]
    ranking = _company_ranking(d) if d else c.por_companhia
    body.append(
        '<div class="grid">'
        + _chart(charts, "Estações por estado", "Fichas lidas, pela UF da página.", c.por_uf)
        + _chart(
            charts,
            "Estações por década de inauguração",
            _decade_note(c),
            c.por_decada,
            vertical=True,
        )
        + _chart(
            charts,
            "Estações por companhia ferroviária",
            _company_note(len(ranking)),
            ranking[:TOP_COMPANIES],
            table=ranking,
        )
        + _chart(
            charts,
            "Recursos encontrados",
            "Endereços diferentes descobertos no site até agora.",
            c.recursos,
        )
        + "</div>"
    )
    if d:
        body.append(_diagnosis(charts, d))
    body += [_storage(storage, db, items, charts, d), _problems(db, c), _structure(c)]
    payload = json.dumps(charts, ensure_ascii=False).replace("<", "\\u003c")
    return _PAGE.format(
        style=_STYLE,
        generated=escape(_local(now_iso())),
        version=__version__,
        body="\n".join(part for part in body if part),
        plotly=get_plotlyjs() if charts else "",
        data=payload,
        script=_SCRIPT,
    )


# ------------------------------------------------------------------------- partes
def _local(moment: str) -> str:
    """O banco guarda UTC; o painel mostra a hora deste computador."""
    return datetime.fromisoformat(moment).astimezone().strftime("%d/%m/%Y %H:%M")


def _table(headers: list[str], rows: list[tuple]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    lines = "".join(
        "<tr>"
        + "".join(
            f'<td class="num">{count(v)}</td>'
            if isinstance(v, int | float)
            else f"<td{' class=curto' if len(str(v)) < 18 else ''}>{escape(str(v))}</td>"
            for v in row
        )
        + "</tr>"
        for row in rows
    )
    return (
        f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{lines}</tbody></table></div>"
    )


def _card(title: str, note: str, content: str, *, wide: bool = False) -> str:
    hint = f'<p class="note">{escape(note)}</p>' if note else ""
    return (
        f'<section class="card{" wide" if wide else ""}"><h2>{escape(title)}</h2>'
        f"{hint}{content}</section>"
    )


def _chart(charts, title, note, rows, *, table=None, headers=None, vertical=False) -> str:
    if not rows:
        return ""
    charts.append(
        {
            "id": f"g{len(charts)}",
            "tipo": "colunas" if vertical else "barras",
            "nomes": [name for name, _ in rows],
            "valores": [value for _, value in rows],
        }
    )
    details = (
        "<details><summary>Ver tabela</summary>"
        + _table(headers or ["Item", "Quantidade"], table or rows)
        + "</details>"
    )
    div = (
        f'<div class="plot" id="{charts[-1]["id"]}" role="img" aria-label="{escape(title)}"></div>'
    )
    return _card(title, note, div + details)


def _plot(charts: list[dict], label: str) -> str:
    """Espaço do último gráfico acrescentado."""
    name = charts[-1]["id"]
    return f'<div class="plot" id="{name}" role="img" aria-label="{escape(label)}"></div>'


def _progress(db: ControlDB, c: Census, attempts: int) -> str:
    if c.cobertura is None:
        return _card("Inventário", "", "<p>Nenhuma página lida até agora.</p>", wide=True)
    left = c.paginas_descobertas - c.paginas_lidas
    failed = db.scalar(
        "SELECT COUNT(*) FROM recursos WHERE tipo='pagina' AND estado=? AND tentativas>=?",
        (State.ERROR, attempts),
    )
    text = "Inventário em andamento."
    if left <= 0:
        text = "Todas as páginas descobertas foram lidas."
    elif left == failed:
        text = f"Inventário concluído. {count(left)} endereços recusaram o acesso: veja os erros."
    last = db.scalar("SELECT MAX(verificado_em) FROM recursos")
    pace = db.query(
        "SELECT COALESCE(SUM(recursos),0) AS n, COALESCE(SUM(segundos),0) AS s FROM execucoes "
        "WHERE comando='inventory'"
    )[0]
    details = [f"{count(c.paginas_lidas)} de {count(c.paginas_descobertas)} páginas descobertas"]
    if pace["n"] and pace["s"]:
        details.append(f"{pace['n'] / pace['s'] * 60:.0f} acessos por minuto")
    if last:
        details.append(f"último acesso em {_local(last)}")
    return _card(
        "Progresso do inventário",
        "",
        f'<div class="hero">{percent(c.cobertura)}</div>'
        f'<div class="meter"><span style="width:{min(c.cobertura, 100):.2f}%"></span></div>'
        f"<p>{escape(text)} {escape('; '.join(details))}.</p>",
        wide=True,
    )


def _companies_tile(c: Census, d: Diagnosis | None) -> tuple[str, int, str]:
    if d is None:
        return "Companhias", c.companhias, "grafias equivalentes unidas"
    entities = {r["entidade_id"] for r in d.correspondencia if r["entidade_id"]}
    names = {r["nome_extraido"] for r in d.companhias}
    return "Companhias", len(entities), f"entidades propostas, de {count(len(names))} nomes"


def _company_ranking(d: Diagnosis) -> list[tuple[str, int]]:
    pages: dict[tuple[str, str], set[str]] = {}
    for r in d.correspondencia:
        if r["entidade_id"]:
            pages.setdefault((r["entidade_id"], r["entidade"]), set()).add(r["url"])
    ranking = [(name, len(urls)) for (_, name), urls in pages.items()]
    return sorted(ranking, key=lambda item: (-item[1], item[0]))


def _tiles(c: Census, d: Diagnosis | None = None) -> str:
    tiles = [
        ("Estações com ficha", c.estacoes, "páginas de estação já lidas"),
        ("Estações citadas nos índices", c.estacoes_citadas,
         f"{count(c.citadas_sem_pagina)} sem página própria"),
        ("Estados", sum(uf != "Sem UF" for uf, _ in c.por_uf), ""),
        ("Municípios", c.municipios, "nomes distintos por UF"),
        _companies_tile(c, d),
        ("Linhas", c.linhas, "nomes distintos por companhia"),
        ("Ramais", c.ramais, "nomes distintos por companhia"),
        *((CLASS_NAMES.get(k, k), n, "classe confirmada") for k, n in sorted(c.midias.items())),
    ]  # fmt: skip
    cells = "".join(
        f'<div class="tile"><span>{escape(name)}</span><strong>{count(value)}</strong>'
        f"<small>{escape(note)}</small></div>"
        for name, value, note in tiles
        if value
    )
    return f'<div class="tiles">{cells}</div>' if cells else ""


def _decade_note(c: Census) -> str:
    note = "Primeira inauguração informada na ficha."
    if c.inauguracoes_aproximadas:
        note += f" {count(c.inauguracoes_aproximadas)} datas são aproximadas ou incertas."
    return note


def _company_note(total: int) -> str:
    note = "Uma estação conta para cada companhia que a operou."
    if total > TOP_COMPANIES:
        note = f"As {TOP_COMPANIES} maiores de {total}. {note}"
    return note


def _diagnosis(charts: list[dict], d: Diagnosis) -> str:
    fields = [r for r in d.completude if r["% interpretada (aplicáveis)"] is not None]
    cards = [
        _chart(
            charts,
            "Completude das fichas, em %",
            "Fichas com o campo interpretado, entre aquelas em que ele se aplica.",
            [(r["campo"], r["% interpretada (aplicáveis)"]) for r in fields],
            table=[tuple("-" if v is None else v for v in r.values()) for r in d.completude],
            headers=list(d.completude[0]),
        )
    ]
    images = Counter()
    for r in image_summary(d):
        name = {
            "confirmada": f"{CLASS_NAMES.get(r['classe'], r['classe'])}: confirmada",
            "provavel": f"{CLASS_NAMES.get(r['classe'], r['classe'])}: provável, "
            f"confiança {r['confianca']}",
            "versao_reduzida": "Versão reduzida de outra imagem",
        }.get(r["situacao"], "Desconhecida")
        images[name] += r["imagens"]
    cards.append(
        _chart(
            charts,
            "Classe das imagens",
            "Confirmada: legenda, capa ou endereço de mapa. Provável: só pelo nome do arquivo.",
            images.most_common(),
        )
    )
    companies = Counter(r["situacao"] for r in d.companhias)
    cards.append(
        _chart(
            charts,
            "Nomes extraídos do campo companhia",
            "Situação na tabela de correspondência. Os nomes originais continuam nas fichas.",
            [(k.capitalize(), n) for k, n in companies.most_common()],
        )
    )
    causes = Counter()
    for r in link_summary(d):
        causes[r["causa_provavel"].capitalize()] += r["enderecos"]
    cards.append(
        _chart(
            charts,
            "Links quebrados e acessos com erro, por causa",
            f"{count(sum(r['recuperavel'] == 'sim' for r in d.links))} de {count(len(d.links))} "
            "têm alternativa conhecida ou merecem nova tentativa.",
            causes.most_common(),
        )
    )
    return '<div class="grid">' + "".join(cards) + "</div>"


def _sized_storage(d: Diagnosis, charts: list[dict]) -> str:
    """Cenários da amostra estratificada e duração da coleta."""
    rows = storage_rows(d)
    parts = [r for r in rows if r["unidade"] == "GB" and r["componente"] != "Total"]
    charts.append(
        {
            "id": f"g{len(charts)}",
            "tipo": "faixas",
            "nomes": [r["componente"] for r in parts],
            "valores": [r["central"] for r in parts],
            "minimos": [r["otimista"] for r in parts],
            "maximos": [r["conservador"] for r in parts],
        }
    )
    s = d.dimensionamento
    out = (
        "<h3>Espaço necessário para o acervo completo, em GB</h3>"
        '<p class="note">Barra: cenário central. Traço: do otimista ao conservador. Arquivos '
        f"originais: {_two(s.total)} GB, IC95 de {_two(s.inferior)} a {_two(s.superior)} GB.</p>"
        + _plot(charts, "Espaço necessário")
        + _table(
            ["Componente", "Unidade", "Otimista", "Central", "Conservador", "Base"],
            [
                (r["componente"], r["unidade"],
                 *(f"{r[k]:.2f}".replace(".", ",") for k in ("otimista", "central", "conservador")),
                 r["base"])
                for r in rows
            ],
        ).replace('class="scroll"', 'class="scroll inteira"', 1)
    )  # fmt: skip
    if seconds := d.duracao.get("segundos"):
        hours = {k: f"{v / 3600:.1f}".replace(".", ",") for k, v in seconds.items()}
        out += (
            "<h3>Duração da coleta futura</h3>"
            f"<p><strong>{hours['central']} horas</strong> sem interrupção, de "
            f"{hours['otimista']} a {hours['conservador']}, para cerca de "
            f"{count(round(d.duracao['itens']))} itens com 3 s entre acessos.</p>"
        )
    return out


def _two(size: float) -> str:
    return f"{size / GB:.2f}".replace(".", ",")


def _storage(
    storage: Storage,
    db: ControlDB,
    items: list[Quantity],
    charts: list[dict],
    d: Diagnosis | None = None,
) -> str:
    used, free = stored_bytes(storage, db), storage.free_bytes()
    capacity = storage.manager.probe.total_bytes(storage.root)
    out = (
        f"<p><strong>{escape(human_size(used))}</strong> ocupados pelo projeto hoje. "
        f"O HD tem {escape(human_size(capacity))}, com {escape(human_size(free))} livres.</p>"
    )
    if d and d.cenarios:
        return _card(
            "Armazenamento e dimensionamento",
            "HTML e documentos: medidos por inteiro. Mídias: amostra aleatória estratificada.",
            out + _sized_storage(d, charts),
            wide=True,
        )
    parts = [
        q for q in items
        if q.grupo == "Armazenamento" and q.unidade == "bytes" and q.valor
        and q.nome.startswith(("Páginas HTML", "Imagens", "Documentos", "Banco", "WARC adicional"))
    ]  # fmt: skip
    if parts:
        gb = 1024**3
        charts.append(
            {
                "id": f"g{len(charts)}",
                "tipo": "faixas",
                "nomes": [q.nome for q in parts],
                "valores": [q.valor / gb for q in parts],
                "minimos": [(q.valor if q.minimo is None else q.minimo) / gb for q in parts],
                "maximos": [(q.valor if q.maximo is None else q.maximo) / gb for q in parts],
            }
        )
        out += (
            "<h3>Espaço necessário para o acervo completo, em GB</h3>"
            '<p class="note">Barra: cenário provável. Traço: do mínimo ao máximo.</p>'
            + _plot(charts, "Espaço necessário")
        )
    out += scenario_table(items)
    return _card(
        "Armazenamento e dimensionamento",
        "Medido: contado ou lido. Estimado: calculado por amostra sorteada, com intervalo de 95%. "
        "Desconhecido: falta amostra.",
        out,
        wide=True,
    )


def scenario_table(items: list[Quantity]) -> str:
    rows = []
    for q in items:
        low, mid, high = q.scenarios()
        rows.append((q.nome, q.situacao, low, mid, high, q.base))
    table = _table(["Item", "Situação", "Mínimo", "Provável", "Máximo", "Base"], rows)
    return table.replace('class="scroll"', 'class="scroll inteira"', 1)


def _problems(db: ControlDB, c: Census) -> str:
    parts = []
    if c.quebrados:
        rows = [
            (q["url"], f"HTTP {q['status_http']}", q["citacoes"], q["exemplo"] or "")
            for q in c.quebrados[:MAX_ROWS]
        ]
        more = f" Lista com os {MAX_ROWS} primeiros." if len(c.quebrados) > MAX_ROWS else ""
        parts.append(
            f"<h3>Links quebrados: {count(c.links_quebrados)}</h3>"
            '<p class="note">Todas as páginas são verificadas. Nas mídias, só as '
            f"{count(c.midias_verificadas)} sorteadas para a amostra.{more}</p>"
            + _table(["Endereço", "Resposta", "Citações", "Exemplo de origem"], rows)
        )
    errors = db.query(
        "SELECT url, ultimo_erro, tentativas FROM recursos WHERE estado=? ORDER BY url LIMIT ?",
        (State.ERROR, MAX_ROWS),
    )
    if errors:
        parts.append(
            f"<h3>Acessos com erro: {count(c.erros)}</h3>"
            + _table(["Endereço", "Erro", "Tentativas"], [tuple(row) for row in errors])
        )
    if c.fichas_com_erro:
        parts.append(
            f"<p>Fichas com falha de extração, total ou parcial: {count(c.fichas_com_erro)}.</p>"
        )
    if not parts:
        if not c.paginas_lidas:
            return ""
        parts = ["<p>Nenhum erro registrado até agora.</p>"]
    return _card("Erros e links quebrados", "", "".join(parts), wide=True)


def _structure(c: Census) -> str:
    parts = []
    if c.paginas_repetidas:
        rows = [(" | ".join(g["urls"]), g["n"]) for g in c.paginas_repetidas[:MAX_ROWS]]
        parts.append(
            f"<h3>Grupos de páginas com conteúdo idêntico: {count(len(c.paginas_repetidas))}</h3>"
            + _table(["Endereços", "Quantidade"], rows)
        )
    if c.codigos_repetidos:
        parts.append(
            f"<h3>Códigos usados em mais de uma ficha: {count(len(c.codigos_repetidos))}</h3>"
            + _table(["Código", "Fichas"], c.codigos_repetidos[:MAX_ROWS])
        )
    if c.leiautes:
        parts.append(
            f"<h3>Variações de estrutura nas fichas: {count(len(c.leiautes))}</h3>"
            + _table(["Características", "Fichas"], c.leiautes[:MAX_ROWS])
        )
    if c.dominios_externos:
        parts.append(
            f"<h3>Recursos externos: {count(c.externos)}</h3>"
            '<p class="note">São só registrados. Nenhum é acessado.</p>'
            + _table(["Site", "Endereços"], c.dominios_externos[:MAX_ROWS])
        )
    return _card("Estrutura do site", "", "".join(parts), wide=True) if parts else ""


_PAGE = """<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Memória Ferroviária: painel do inventário</title><style>{style}</style></head>
<body><main><header><h1>Memória Ferroviária</h1>
<p>Painel local do inventário de estacoesferroviarias.com.br, site de Ralph Mennucci Giesbrecht.
Gerado em {generated}, versão {version}. Contém apenas contagens e dados factuais.</p></header>
{body}
</main><script>{plotly}</script>
<script type="application/json" id="dados">{data}</script><script>{script}</script></body></html>
"""

_STYLE = """
:root{color-scheme:light;--fundo:#f6f6f4;--cartao:#fff;--tinta:#191919;--suave:#666;
--linha:#e7e7e7;--serie:#257de0;--trilho:#e3ecf8}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--fundo:#141414;--cartao:#1f1f1f;
--tinta:#f2f2f2;--suave:#a8a8a8;--linha:#363636;--serie:#338ced;--trilho:#26364a}}
*{box-sizing:border-box}body{margin:0;background:var(--fundo);color:var(--tinta);
font:15px/1.5 system-ui,"Segoe UI",sans-serif}main{max-width:1240px;margin:auto;padding:28px 20px}
h1{font-size:28px;margin:0}h2{font-size:17px;margin:0 0 2px}h3{font-size:15px;margin:22px 0 4px}
header p,.note,small{color:var(--suave)}header p{margin:4px 0 20px;max-width:75ch}
.note{margin:0 0 8px;font-size:13px;max-width:80ch}
.card{background:var(--cartao);border:1px solid var(--linha);border-radius:10px;padding:18px 20px;
margin-bottom:16px;min-width:0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,480px),1fr));gap:0 16px;
align-items:start}
.hero{font-size:44px;font-weight:600;line-height:1.2}
.meter{height:12px;border-radius:6px;background:var(--trilho);overflow:hidden;margin:6px 0 10px}
.meter span{display:block;height:100%;background:var(--serie);border-radius:6px}
.card p{margin:4px 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px;
margin-bottom:16px}
.tile{background:var(--cartao);border:1px solid var(--linha);border-radius:10px;padding:12px 16px;
display:flex;flex-direction:column}.tile strong{font-size:26px;font-weight:600;line-height:1.3}
.tile span{color:var(--suave)}.tile small{font-size:12px}
.scroll{overflow:auto;max-height:420px;margin-top:8px}
.inteira{max-height:none}
table{border-collapse:collapse;width:100%;font-size:13px}
th{position:sticky;top:0;background:var(--cartao);text-align:left}
th{white-space:nowrap}
th,td{padding:6px 14px 6px 0;border-bottom:1px solid var(--linha);vertical-align:top;
overflow-wrap:anywhere}td.curto{white-space:nowrap}td.num{font-variant-numeric:tabular-nums}
summary{cursor:pointer;color:var(--suave);font-size:13px;margin-top:6px}
"""

_SCRIPT = """
(function(){
  var dados=JSON.parse(document.getElementById('dados').textContent);
  if(!dados.length||!window.Plotly)return;
  function cor(n){return getComputedStyle(document.documentElement).getPropertyValue(n).trim();}
  function desenhar(){
    dados.forEach(function(g){
      var colunas=g.tipo==='colunas',faixas=g.tipo==='faixas',n=g.nomes.length;
      var formato=faixas?',.2f':',.0f';
      var t={type:'bar',marker:{color:cor('--serie'),cornerradius:4},cliponaxis:false,
        orientation:colunas?'v':'h',x:colunas?g.nomes:g.valores,y:colunas?g.valores:g.nomes,
        textposition:'outside',textfont:{color:cor('--tinta')},
        texttemplate:colunas?'%{y:'+formato+'}':'%{x:'+formato+'}',
        hovertemplate:(colunas?'%{x}: %{y:'+formato+'}':'%{y}: %{x:'+formato+'}')+
          '<extra></extra>'};
      if(faixas){
        t.texttemplate='';t.customdata=g.minimos.map(function(m,i){return [m,g.maximos[i]];});
        t.hovertemplate='%{y}<br>provável %{x:,.2f} GB<br>de %{customdata[0]:,.2f} a '+
          '%{customdata[1]:,.2f} GB<extra></extra>';
        t.error_x={type:'data',symmetric:false,color:cor('--tinta'),thickness:1.5,width:5,
          array:g.maximos.map(function(m,i){return m-g.valores[i];}),
          arrayminus:g.valores.map(function(v,i){return v-g.minimos[i];})};
      }
      var valor={showgrid:true,gridcolor:cor('--linha'),zeroline:false,fixedrange:true,
        rangemode:'tozero',nticks:6,automargin:true,tickformat:faixas?'':',.0f'};
      var nome={type:'category',automargin:true,fixedrange:true,ticks:'outside',ticklen:6,
        tickcolor:'rgba(0,0,0,0)',tickangle:colunas&&n>14?-45:0,showgrid:false};
      if(!colunas)nome.autorange='reversed';
      Plotly.react(g.id,[t],{height:colunas?330:Math.max(150,n*28+60),
        margin:{l:10,r:56,t:14,b:36},bargap:0.32,separators:',.',showlegend:false,
        paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'rgba(0,0,0,0)',
        font:{family:'system-ui,Segoe UI,sans-serif',size:13,color:cor('--suave')},
        xaxis:colunas?nome:valor,yaxis:colunas?valor:nome},
        {displayModeBar:false,responsive:true,locale:'pt-BR'});
    });
  }
  desenhar();
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change',desenhar);
})();
"""
