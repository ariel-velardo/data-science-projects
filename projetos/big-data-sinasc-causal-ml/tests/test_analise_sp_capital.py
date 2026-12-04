"""Proteção da análise SP capital (ATO) contra regressões de organização e apresentação.

Os testes leem apenas arquivos versionados (notebooks executados e documentos);
nenhum deles precisa das bases do SINASC nem reexecuta modelos.
"""
import ast
import base64
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit

import numpy as np
import pytest

RAIZ = Path(__file__).resolve().parents[1]
PRINCIPAL = RAIZ / "notebooks" / "principal"
NB03 = PRINCIPAL / "03_estimacao_ato.ipynb"
NB04 = PRINCIPAL / "04_evolucao_historica.ipynb"
NB05 = PRINCIPAL / "05_temporalidade_prenatal.ipynb"
NB06 = PRINCIPAL / "06_analise_preditiva_e_peso.ipynb"
NB07 = PRINCIPAL / "07_distribuicao_peso_ao_nascer.ipynb"
MIME_PLOTLY = "application/vnd.plotly.v1+json"


def _nb(caminho):
    return json.loads(caminho.read_text(encoding="utf-8"))


def _texto(valor):
    return "".join(valor) if isinstance(valor, list) else valor


def _celula(nb, ident):
    return next(c for c in nb["cells"] if c.get("id") == ident)


def _saidas_texto(celula):
    partes = []
    for o in celula.get("outputs", []):
        if o.get("output_type") == "stream":
            partes.append(_texto(o["text"]))
        for chave in ("text/plain", "text/html", "text/markdown"):
            if chave in o.get("data", {}):
                partes.append(_texto(o["data"][chave]))
    return "\n".join(partes)


def _vetor(v):
    if isinstance(v, dict) and "bdata" in v:
        arr = np.frombuffer(base64.b64decode(v["bdata"]), dtype=v["dtype"])
        if "shape" in v:
            forma = v["shape"] if isinstance(v["shape"], list) else [int(s) for s in str(v["shape"]).split(",")]
            arr = arr.reshape(forma)
        return arr
    return np.asarray(v)


def _tracos(nb):
    return [t for c in nb["cells"] for o in c.get("outputs", [])
            for t in o.get("data", {}).get(MIME_PLOTLY, {}).get("data", [])]


def links_quebrados(arquivo):
    """Links relativos (e âncoras) inexistentes; links dentro de blocos de código são ignorados."""
    texto = arquivo.read_text(encoding='utf-8')
    if arquivo.suffix == '.md':
        linhas, cerca = [], None
        for linha in texto.splitlines():
            marcador = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', linha)
            if cerca is None:
                if marcador:
                    cerca = marcador.group(1)
                else:
                    linhas.append(linha)
            elif (marcador and marcador.group(1)[0] == cerca[0]
                  and len(marcador.group(1)) >= len(cerca)
                  and not marcador.group(2).strip()):
                cerca = None
        texto = '\n'.join(linhas)
    destinos = re.findall(r'\]\(([^)]+)\)', texto)
    destinos += re.findall(r'(?:href|src)="([^"]+)"', texto) if arquivo.suffix == '.html' else []
    erros = []
    for destino in destinos:
        u = urlsplit(destino.strip('<>'))
        if u.scheme:
            continue
        alvo = arquivo.parent / unquote(u.path) if u.path else arquivo
        if not alvo.exists():
            erros.append(destino)
        elif u.fragment and alvo.suffix in {'.md', '.html'}:
            conteudo = alvo.read_text(encoding='utf-8')
            ids = set(re.findall(r'id="([^"]+)"', conteudo))
            for titulo in re.findall(r'^#+\s+(.+)$', conteudo, re.M):
                slug = re.sub(r'[^\w -]', '', titulo.lower()).replace(' ', '-')
                ids.add(slug)
                ids.add(''.join(c for c in unicodedata.normalize('NFD', slug) if not unicodedata.combining(c)))
            if unquote(u.fragment) not in ids:
                erros.append(destino)
    return sorted(set(erros))


# ---------------------------------------------------------------- estrutura

def test_estrutura_reorganizada():
    esperados = [
        "notebooks/principal/01_qualidade_geografica.ipynb",
        "notebooks/principal/02_comparabilidade.ipynb",
        "notebooks/principal/03_estimacao_ato.ipynb",
        "notebooks/principal/04_evolucao_historica.ipynb",
        "notebooks/principal/05_temporalidade_prenatal.ipynb",
        "notebooks/principal/06_analise_preditiva_e_peso.ipynb",
        "notebooks/principal/07_distribuicao_peso_ao_nascer.ipynb",
        "docs/sp_capital_ato/RESUMO_PARA_REDACAO.md",
        "docs/sp_capital_ato/PACOTE_REDACAO_ETAPA_1.pdf",
        "docs/GUIA_DE_LEITURA.md",
        "docs/relatorio_analises_comentadas/RELATORIO_ANALISES_ESTATISTICAS_SINASC_2024.pdf",
        "docs/relatorio_analises_comentadas/main.tex",
        "docs/dados/DICIONARIO_ANALITICO_SINASC_2024.md",
        # Comparação de seis recortes de 2024, não coberta pela série paulista do 01.
        "outputs/qualidade_geografica_2024/RECOMENDACAO_RECORTE.md",
        "outputs/qualidade_geografica_2024/comparacao_recortes_2024.csv",
        "outputs/qualidade_geografica_2024/qualidade_variaveis_2024.csv",
        # Dependência de carregar_exercicio e proveniência do Parquet 2024.
        "outputs/diagnostics/fase1_amostra.json",
        "outputs/diagnostics/fase1_overlap.json",
        "outputs/diagnostics/fase2_aipw.json",
        "requirements.txt",
    ]
    assert [p for p in esperados if not (RAIZ / p).is_file()] == []
    assert {p.relative_to(RAIZ).as_posix() for p in (RAIZ / "notebooks").rglob("*.ipynb")} == {
        p for p in esperados if p.endswith(".ipynb")}
    retirados = ["docs/entrega", "outputs/entrega", "outputs/compartilhamento_professora",
                 "notebooks/apoio_aula", "requirements_before_spark.txt", "outputs/temporal/figuras",
                 # fase inicial Brasil 2024 (G1), retirada da árvore ativa
                 "notebooks/01_auditoria_sinasc_2024.ipynb", "notebooks/05_heterogeneidade_causal.ipynb",
                 "apresentacao", "docs/architecture", "docs/artigo", "docs/REPRODUCAO.md",
                 "src/validacao.py", "src/entrega.py", "scripts/validar_projeto.py", "scripts/executar_pipeline.py",
                 "notebooks/entrega_1_nacional_aipw", "docs/entrega_1_nacional_aipw",
                 "outputs/entrega_1_nacional_aipw", "docs/temporal", "outputs/temporal/estimacao_v2",
                 "outputs/temporal/estimativas", "outputs/temporal/v2_pre_estimacao",
                 "outputs/temporal/tabelas", "outputs/temporal/contrato_temporal.json",
                 "outputs/diagnostics/fase3_sensibilidades.json",
                 # Tabelas recalculadas nos notebooks e dicionário consolidado em Markdown.
                 "outputs/qualidade_geografica_2024/qualidade_sp_por_ano.csv",
                 "outputs/comparabilidade_sp_capital_2024",
                 "outputs/tables/dicionario_analitico_sinasc_2024.json"]
    assert [p for p in retirados if (RAIZ / p).exists()] == []


def test_notebooks_principais_validos():
    import nbformat
    for caminho in sorted(PRINCIPAL.glob("*.ipynb")):
        nb = nbformat.read(caminho, as_version=4)
        nbformat.validate(nb)
        codigo = [c for c in nb.cells if c.cell_type == "code"]
        assert all(c.execution_count is not None for c in codigo), caminho.name
        assert not any(o.output_type == "error" for c in codigo for o in c.outputs), caminho.name
        for c in codigo:
            for o in c.outputs:
                if MIME_PLOTLY in o.get("data", {}):
                    assert "image/png" in o["data"], f"{caminho.name}: gráfico sem PNG estático"


# ------------------------------------------------- resultados de referência

def test_resultado_principal_notebook_03():
    nb = _nb(NB03)
    populacao = _saidas_texto(_celula(nb, "38960580"))
    assert "População: 114.694 nascimentos | T=1 104.576 | T=0 10.118 | casos de baixo peso 9.850" in populacao
    bootstrap = _saidas_texto(_celula(nb, "d7f7e271"))
    assert "Bootstrap: 1000 réplicas" in bootstrap and "1000/1000" in bootstrap
    linha = re.search(r"<th>Diferença T=1 − T=0</th>(.*?)</tr>", bootstrap, re.S).group(1)
    assert re.findall(r"<td>([^<]*)</td>", linha) == ["", "", "-2,00 p.p.", "-2,61 a -1,37", "-1,74 p.p.", "-2,36 a -1,12"]
    rr = re.search(r"<th>Risco relativo T=1 / T=0 \(razão\)</th>(.*?)</tr>", bootstrap, re.S).group(1)
    assert re.findall(r"<td>([^<]*)</td>", rr) == ["", "", "0,81", "0,76 a 0,86", "0,83", "0,78 a 0,89"]
    # Sensibilidade da inferência: confere réplicas e valores apresentados, sem exigir significância.
    agrupado = _saidas_texto(_celula(nb, "ato-variancia-estab-2"))
    assert "Bootstrap por estabelecimento: 1000 réplicas" in agrupado and "1000/1000" in agrupado
    sensibilidade = re.search(r"<th>Dependência dentro do estabelecimento \(sensibilidade\)</th>(.*?)</tr>",
                              agrupado, re.S).group(1)
    assert re.findall(r"<td>([^<]*)</td>", sensibilidade) == [
        "276 estabelecimentos + 593 nascimentos isolados", "-1,74", "0,42", "-2,60 a -0,96"]
    risco = next(t for t in _tracos(nb) if t.get("name") == "Risco ponderado ATO")
    assert np.round(_vetor(risco["y"]).astype(float), 2).tolist() == [8.68, 10.42]
    pesos = _saidas_texto(_celula(nb, "360e6d38"))
    assert re.search(r"n efetivo \(Kish\)\s+84\.995\s+10\.096", pesos)


def test_perfil_ponderado_separa_grupos_na_situacao_conjugal():
    perfil = _saidas_texto(_celula(_nb(NB03), "e7844949"))
    assert "T=1 ponderado (ATO)" in perfil and "T=0 ponderado (ATO)" in perfil
    assert "População de sobreposição (ATO)" not in perfil
    assert "casadas são 27,1% em T=1 e 18,6% em T=0" in perfil


def test_serie_historica_notebook_04():
    nb = _nb(NB04)
    ato = next(t for t in _tracos(nb) if t.get("name") == "Diferença ATO (ajustada)")
    assert _vetor(ato["x"]).astype(int).tolist() == list(range(2014, 2025))
    assert np.round(_vetor(ato["y"]).astype(float), 2).tolist() == [
        -1.11, -0.99, -1.08, -1.57, -1.80, -1.19, -0.58, -1.73, -1.77, -1.90, -1.74]
    assert "error_y" not in ato or not ato["error_y"].get("array"), "série sem IC anual"
    grupos = next(t for t in _tracos(nb) if t.get("name") == "T=0 entre os elegíveis")
    contagens = _vetor(grupos["customdata"]).astype(float).reshape(11, 3)
    assert contagens[:, 0].astype(int).tolist() == [24348, 24345, 21102, 18959, 17814, 17581,
                                                    15443, 12705, 12370, 11470, 10118]
    assert contagens[:, 2].astype(int).tolist() == [164987, 165787, 158025, 160429, 156806, 150427,
                                                    139283, 129761, 125306, 122244, 114694]


def test_contagens_notebook_05():
    texto = _saidas_texto(_celula(_nb(NB05), "complemento-temporalidade-tabela"))
    assert "Fora de B: 2.728/117.422 (2,32%)" in texto
    assert "43 fora de B; 546 em B; 589 no total" in texto


def test_textos_corrigidos_nao_voltam():
    proibidos = {
        NB03: ["balanço é exato", "atenua, mas não elimina", "mesmo perfil de idade",
               "tende a superestimar", "cenário conservador", "substituto do IC principal"],
        NB04: ["estatisticamente significativa"],
        NB05: ["as faixas são confiáveis"],
        RAIZ / "docs/sp_capital_ato/RESUMO_PARA_REDACAO.md": ["atenua, mas não elimina", "mesmo perfil", "quase exato"],
    }
    for caminho, frases in proibidos.items():
        conteudo = caminho.read_text(encoding="utf-8")
        assert [f for f in frases if f in conteudo] == [], caminho.name


def test_secao_7_usa_referencias_da_execucao_corrente(monkeypatch):
    """Testa apenas a transferência de referências sintéticas, sem estimação ou bootstrap."""
    import numpy.testing  # Carrega a dependência antes de bloquear leituras de arquivos.
    import pandas as pd
    from src.graficos import fmt_br

    nb = _nb(NB03)
    codigo = compile(_texto(_celula(nb, "sens-conjugal-2")["source"]), str(NB03), "exec")

    def proibir_leitura(*args, **kwargs):
        pytest.fail("As referências da sensibilidade não devem ser recuperadas de arquivos.")

    # Duas entradas distintas detectam referências fixas ou arredondadas prematuramente.
    for risco1, risco0, tamanho in [(0.08681234, 0.10418654, 84995.4321), (0.12, 0.15, 123.4567)]:
        balanco = pd.DataFrame({
            "variavel": ["Idade materna (anos)", "Situação conjugal"],
            "nivel": ["média", "Casada"],
            "smd_depois": [-0.003123, 0.194512],
            "media_t1_pond": [27.64, 0.271], "media_t0_pond": [27.61, 0.186],
        })
        ambiente = {
            "__builtins__": {"float": float, "zip": zip, "print": print},
            "np": np, "pd": pd, "fmt": fmt_br,
            "risco_ato": {1: risco1, 0: risco0}, "dif_ato": 100 * (risco1 - risco0),
            "ess": pd.Series([tamanho, 10096.1234], index=[1, 0]), "balanco": balanco,
        }
        with monkeypatch.context() as bloqueio:
            bloqueio.setattr("builtins.open", proibir_leitura)
            bloqueio.setattr(Path, "open", proibir_leitura)
            exec(codigo, ambiente)
        np.testing.assert_allclose(ambiente["riscos_principal_sens"], [100 * risco1, 100 * risco0])
        assert ambiente["dif_principal_sens"] == ambiente["dif_ato"]
        assert ambiente["ess_principal_sens"] == [tamanho, 10096.1234]
        pd.testing.assert_series_equal(ambiente["smd_principal_sens"], pd.Series(
            [0.003123, 0.194512], index=["Idade materna (anos) — média", "Situação conjugal — Casada"],
            name="|SMD| principal"))
        assert ambiente["perfil_principal_sens"] == {
            ("Idade materna (anos)", "média"): ["27,6", "27,6"],
            ("Situação conjugal", "Casada"): ["27,1%", "18,6%"],
        }

    # Inspeção da especificação, sem executar a célula que ajusta o escore.
    arvore = ast.parse(_texto(_celula(nb, "sens-conjugal-4")["source"]))
    atribuicoes = {n.targets[0].id: n.value for n in arvore.body
                  if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    assert ast.literal_eval(atribuicoes["numericas_sens"]) == ["IDADEMAE_NUM", "IDADEMAE_QUAD"]
    assert ast.literal_eval(atribuicoes["categoricas_base_sens"]) == [
        "ESCOLARIDADE_MAE", "RACA_COR_MAE", "PARIDADE_CAT", "PERDAS_FETAIS_CAT"]
    for nome, expressao in {
        "categoricas_sens": 'categoricas_base_sens + ["SITUACAO_CONJUGAL"]',
        "modelo_sens": 'construir_pipeline_propensity(numericas_sens, categoricas_sens)',
    }.items():
        assert ast.dump(atribuicoes[nome]) == ast.dump(ast.parse(expressao, mode="eval").body)

    # Complementa os testes existentes do principal, da série anual e da temporalidade.
    comparacao = _saidas_texto(_celula(nb, "sens-conjugal-6"))
    linha = re.search(r"<th>Diferença de riscos T=1 − T=0 \(p.p.\)</th>(.*?)</tr>", comparacao, re.S)
    assert linha is not None
    assert re.findall(r"<td>([^<]*)</td>", linha.group(1)) == ["-1,74", "-1,63"]


# ------------------------------------------------------------ fórmulas ATO

@pytest.fixture(scope="module")
def medidas_ato():
    """Executa a função ``medidas_ato`` exatamente como está no notebook 04."""
    from src.diagnosticos import validar_colunas_propensity

    def exigir(condicao, mensagem):
        if not condicao:
            raise ValueError(mensagem)
    ambiente = {"np": np, "exigir": exigir, "validar_colunas_propensity": validar_colunas_propensity}
    exec(_texto(_celula(_nb(NB04), "5ab39758")["source"]), ambiente)   # inclui a checagem manual do notebook
    return ambiente["medidas_ato"]


def test_formulas_ato_contra_implementacao_independente(medidas_ato):
    rng = np.random.default_rng(20241024)
    t = rng.integers(0, 2, 5000)
    e = rng.uniform(0.05, 0.95, 5000)
    y = rng.integers(0, 2, 5000)
    m = medidas_ato(t, y, e)
    w = np.where(t == 1, 1 - e, e)
    r1 = (w * y)[t == 1].sum() / w[t == 1].sum()
    r0 = (w * y)[t == 0].sum() / w[t == 0].sum()
    np.testing.assert_allclose([m["r1"], m["r0"], m["dif_ato_pp"]], [r1, r0, 100 * (r1 - r0)])
    np.testing.assert_allclose(m["w"], w)
    for g in (1, 0):
        assert m[f"ess{g}"] <= (t == g).sum()
        np.testing.assert_allclose(m[f"ess{g}"], w[t == g].sum() ** 2 / (w[t == g] ** 2).sum())


def test_riscos_normalizados_nao_dependem_da_escala_dos_pesos(medidas_ato):
    t = np.array([0, 0, 0, 1, 1, 1])
    y = np.array([0, 1, 1, 0, 0, 1])
    e = np.array([0.3, 0.5, 0.7, 0.4, 0.6, 0.8])
    base = medidas_ato(t, y, e)
    assert 0 <= base["r1"] <= 1 and 0 <= base["r0"] <= 1
    # Grupo com desfecho constante tem risco ponderado igual a esse desfecho, quaisquer que sejam os pesos.
    constante = medidas_ato(t, np.array([1, 1, 1, 0, 0, 0]), e)
    assert constante["r0"] == 1 and constante["r1"] == 0
    with pytest.raises(ValueError):
        medidas_ato(t, y, np.array([0.3, 0.5, 1.2, 0.4, 0.6, 0.8]))


# ------------------------------------------------- apresentação e documentos

def test_figuras_plotly_incorporadas_nos_notebooks_principais():
    """Valida os artefatos; a interatividade visual requer um visualizador compatível com Plotly."""
    import plotly.io as pio

    esperados = {
        PRINCIPAL / "01_qualidade_geografica.ipynb": 2,
        PRINCIPAL / "02_comparabilidade.ipynb": 2,
        NB03: 3, NB04: 2, NB05: 2, NB06: 8,  # 06: OR, peso, ROC, precisão, calibração e três do SHAP
        NB07: 9,  # dois histogramas, lado a lado, sobreposto, boxplot, KDE, ECDF, percentis e cauda inferior
    }
    total = 0
    for caminho, quantidade in esperados.items():
        figuras = []
        for celula in _nb(caminho)["cells"]:
            for saida in celula.get("outputs", []):
                assert saida["output_type"] != "error", caminho.name
                dados = saida.get("data", {})
                if MIME_PLOTLY not in dados:
                    continue
                figura = dados[MIME_PLOTLY]
                assert isinstance(figura, dict), caminho.name
                assert isinstance(figura.get("data"), list) and figura["data"], caminho.name
                assert isinstance(figura.get("layout"), dict) and figura["layout"], caminho.name
                # O leitor Plotly valida também o schema, sem renderizar nem exportar.
                validada = pio.from_json(json.dumps(figura, allow_nan=False), skip_invalid=False)
                assert len(validada.data) == len(figura["data"]), caminho.name
                assert "image/png" in dados, caminho.name
                png = base64.b64decode(_texto(dados["image/png"]), validate=True)
                assert png.startswith(b"\x89PNG\r\n\x1a\n"), caminho.name
                figuras.append(figura)
        assert len(figuras) == quantidade, caminho.name
        total += len(figuras)
    assert total == 28


def test_links_relativos_e_ancoras(tmp_path):
    p = tmp_path / 'pagina.md'
    p.write_text('[ok](alvo.md#secao) [erro](ausente.md) [web](https://example.org)', encoding='utf-8')
    (tmp_path / 'alvo.md').write_text('# Seção\n', encoding='utf-8')
    assert links_quebrados(p) == ['ausente.md']


def test_detecta_ancora_inexistente(tmp_path):
    p = tmp_path / 'pagina.md'
    p.write_text('[ruim](alvo.md#nao-existe)', encoding='utf-8')
    (tmp_path / 'alvo.md').write_text('# Seção\n', encoding='utf-8')
    assert links_quebrados(p) == ['alvo.md#nao-existe']


def test_links_em_bloco_codigo_sao_dados_mas_links_renderizados_sao_validados(tmp_path):
    p = tmp_path / 'baseline.md'
    p.write_text('```json\n{"fonte": "[histórico](ausente.md)"}\n```\n'
                 '[navegável](tambem-ausente.md)\n', encoding='utf-8')
    assert links_quebrados(p) == ['tambem-ausente.md']


def test_links_relativos_da_documentacao_e_dos_notebooks():
    arquivos = [RAIZ / "README.md", *(RAIZ / "docs").rglob("*.md"), *(RAIZ / "notebooks").rglob("*.md"),
                *(RAIZ / "outputs").rglob("*.md")]
    erros = {str(p.relative_to(RAIZ)): links_quebrados(p) for p in arquivos}
    assert {k: v for k, v in erros.items() if v} == {}
    quebrados = []
    for caminho in (RAIZ / "notebooks").rglob("*.ipynb"):
        for c in _nb(caminho)["cells"]:
            textos = [_texto(c["source"])] if c["cell_type"] == "markdown" else []
            textos += [_texto(o["data"]["text/markdown"]) for o in c.get("outputs", []) if "text/markdown" in o.get("data", {})]
            for destino in re.findall(r"\]\(([^)\s#]+)", "\n".join(textos)):
                if not re.match(r"^[a-z]+:", destino) and not (caminho.parent / destino).exists():
                    quebrados.append((caminho.name, destino))
    assert quebrados == []


def test_modulo_graficos():
    import plotly.graph_objects as go
    from src.graficos import fmt_br, layout_academico
    assert fmt_br(114694) == "114.694" and fmt_br(-1.7374, 2) == "-1,74"
    fig = layout_academico(go.Figure(), "Título", "Subtítulo", notas=["Nota 1", "Fonte"], nome_arquivo="teste")
    assert fig.layout.separators == ",." and fig.layout.meta == {"nome_arquivo": "teste"}
    assert [a.text for a in fig.layout.annotations] == ["Nota 1", "Fonte"]


# ------------------------------------------- padrão de redação dos materiais científicos

INFORMAIS = re.compile(r"\b(mike|olga)\b|professor[a]?\b|orientador[a]?\b|sugest[ãa]o d[ao]\b|sugeriu|a pedido|"
                       r"pedid[oa] pel[ao]|conforme solicitado|solicitad[oa] pel[ao]|conversamos|reuni[ãa]o|decidimos|"
                       r"vers[ãa]o anterior|nota de revis[ãa]o|guia de revis[ãa]o", re.IGNORECASE)


def _materiais_cientificos_atuais():
    """Documentação pública, notebooks (Markdown, código e saídas de texto) e fonte do relatório atual.

    Ficam de fora os registros históricos separados (`docs/relatorio_analises_comentadas/historico/`) e o pacote
    acadêmico das Etapas 1 e 2 (`docs/sp_capital_ato/`), preservado como foi apresentado.
    """
    md = [RAIZ / "README.md", *(RAIZ / "docs").rglob("*.md"), *(RAIZ / "notebooks").rglob("*.md"),
          *(RAIZ / "outputs").rglob("*.md")]
    for p in md + [RAIZ / "docs/relatorio_analises_comentadas/main.tex"]:
        rel = p.relative_to(RAIZ).as_posix()
        if "/historico/" in rel or rel.startswith("docs/sp_capital_ato/") or not p.is_file():
            continue
        yield rel, p.read_text(encoding="utf-8")
    for caminho in sorted(PRINCIPAL.glob("*.ipynb")):
        for c in _nb(caminho)["cells"]:
            yield caminho.name, _texto(c["source"])
            for o in c.get("outputs", []):
                yield caminho.name, _texto(o.get("text", ""))
                for mime, valor in o.get("data", {}).items():
                    if not mime.startswith("image/"):
                        yield caminho.name, valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False)


def test_materiais_cientificos_sem_referencias_pessoais_ou_de_processo():
    achados = sorted({(nome, m.group(0)) for nome, texto in _materiais_cientificos_atuais()
                      for m in INFORMAIS.finditer(texto)})
    assert achados == []
    nomes = [p.relative_to(RAIZ).as_posix() for p in RAIZ.rglob("*")
             if not any(parte in p.parts for parte in (".venv", "data", "_arquivo_local", ".pytest_cache"))]
    assert [n for n in nomes if re.search(r"mike|olga|professor", n, re.IGNORECASE)] == []


def test_notebooks_usam_a_numeracao_atual():
    """Títulos sem a numeração anterior e referências entre notebooks pela numeração atual."""
    for caminho in sorted(PRINCIPAL.glob("*.ipynb")):
        titulo = _texto(_nb(caminho)["cells"][0]["source"]).splitlines()[0]
        assert not re.match(r"#\s*0\d\s*—", titulo), (caminho.name, titulo)
    for caminho in (NB03, NB04, NB05, PRINCIPAL / "02_comparabilidade.ipynb"):
        texto = caminho.read_text(encoding="utf-8")
        assert not re.search(r"notebook 0[78]\b|05a_qualidade|05b_comparabilidade", texto), caminho.name
