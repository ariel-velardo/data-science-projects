# CLAUDE.md: Memória Ferroviária

Contexto permanente para sessões do Claude Code. Leia também `ROADMAP.md` e `docs/ARCHITECTURE.md`.
As regras do `AGENTS.md` da raiz continuam valendo.

## O que é

Projeto pessoal para preservar e organizar dados do site Estações Ferroviárias do Brasil, de Ralph
Mennucci Giesbrecht. Etapa atual: infraestrutura de dados. Não criar frontend, API, RAG ou IA sem
pedido.

## Regras que não podem ser quebradas

1. **Dados só no HD externo.** Toda gravação passa por `storage.Storage`. Sem alternativa no SSD,
   sem escolha automática de unidade.
2. **Coleta em massa bloqueada.** Não ligar `BULK_DOWNLOAD_ENABLED`, não preencher
   `AUTHORIZATION_*` nem enfraquecer `require_bulk()`. Só o responsável pelo projeto decide, com
   autorização real.
3. **Acesso educado.** Uma requisição por vez, mínimo de 3 s, robots.txt, `Retry-After`. Nada de
   proxies, troca de User-Agent ou outra forma de contornar bloqueios.
4. **Não inventar.** Campo ausente fica vazio; data aproximada nunca vira exata; o texto original é
   sempre guardado.
5. **Bronze é imutável.** Nada é apagado porque sumiu do site.
6. **Nada do acervo no Git**, nem em fixtures: páginas de teste são sintéticas.
7. Sem commit, push ou publicação automáticos. Não mexer em outros projetos do repositório.

## Decisões tomadas

- `httpx` no lugar do Scrapy; SQLite e Polars; sem PyArrow e sem DuckDB (ARCHITECTURE, D1, D5, D6).
- Bronze por SHA-256 (D2). ID da estação é UUIDv5 da URL (D3).
- Volume reconhecido pelo número de série. Marcador no HD e cópia local em `.storage-identity.json`.
- WARC em paralelo à Bronze, com `revisit` para repetições (docs/WARC.md). O registro só vale depois
  de confirmado na mesma transação da versão. Não usar `tempfile`: iria para o SSD.
- O inventário guarda só `station.factual()` em `fatos_estacao`. Nunca grave textos autorais ali.
- Falha de extração é isolada por página (`falhas_extracao`); só `is_infrastructure()` interrompe.
- Imagem sem indício suficiente é `desconhecida`. Nunca presuma fotografia.
- Linhas são contadas com a primeira companhia da ficha, porque "Linha-tronco" se repete.
- `estimate` só extrapola de amostra sorteada; sem amostra, o valor é "desconhecido".
- Coleta real só por `crawler/session.collect_session`: confere, respeita os limites e fecha o WARC. O
  prazo é um `Budget` compartilhado pelo motor, pelo `Fetcher` e por `ContinuousInventory`.
- Ordem de gravação: Bronze, manifesto, WARC, banco e links. `reconcile` depende dela. Mais de uma captura
  sem registro significa banco antigo, e não queda.
- `rebuild-db` nunca abre o banco em uso para escrita. Mudou o que o banco guarda sobre a coleta? Atualize o
  manifesto, `database/recovery.py` e o teste de fidelidade em `test_recovery.py`.
- A simulação só fala com 127.0.0.1 e tem `Settings` próprio. Nunca a ligue ao `.env` nem ao site real.
- SQLite com `journal_mode=DELETE` e `synchronous=EXTRA`. Não trocar para WAL.

## Como trabalhar

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest
ruff check .
ruff format --check .
```

- Código com identificadores em inglês; comentários, mensagens e documentação em português do Brasil.
- Ao mudar a extração, aumente `PARSER_VERSION` em `parsers/station.py`: isso reprocessa a Silver.
  Aumente também `READING_VERSION` só se a mudança exigir nova leitura das páginas no site.
- Ao mudar tabelas do controle, aumente `SCHEMA_VERSION` e escreva a migração.
- Layout novo: reproduza a estrutura em uma página sintética em `tests/helpers.py`.
- Enquanto o inventário roda, os outros comandos são recusados pela trava. O andamento está em
  `E:\MemoriaFerroviaria\control\reports\dashboard.html`, atualizado a cada bloco, e em `logs\`.
- `qualidade` gera o relatório de pendências; `reclassificar` refaz as classes sem acessar o site.
- `reler` lê de novo só as páginas de `revisitas`; `revision.merge_facts` nunca troca valor por vazio.
  Diferenças vão para `divergencias`. Não rode outra releitura sem pedido do responsável.
- `amostrar` mede a amostra estratificada com HEAD. `diagnostico` gera relatórios, CSV, planilha e
  painel sem acessar o site e sem alterar fichas.
- `classificacao_imagens` é inferência: nunca copie para `recursos.classe`. A proposta de companhias
  também não é aplicada sem decisão do responsável.
- Decisão histórica sobre companhia: `inventory/company_decisions.py`, com contexto, fontes e teste. Não
  estenda uma decisão a outros nomes, e não use só o estado para unir ou separar.
- `pilot --sem-gravar` confere o parser com páginas reais sem usar o HD.
- Mudou coleta, WARC ou banco: rode também `simular` no HD (cerca de 2 minutos).
- Arquivos `.ps1` em UTF-8 com BOM e CRLF, por causa do PowerShell 5.1. Não filtre a saída do Python
  (`| Out-Host`): a pergunta do `init-storage` deixaria de aparecer.
- O Kaspersky deste computador reassina parte das conexões HTTPS. Por isso o cliente usa
  `fetcher.tls_context()` (certifi e certificados do Windows). Nunca desligue a verificação.
- Atualize `ROADMAP.md` e `CHANGELOG.md` ao terminar.

## O que se sabe do site (28/12/2026)

- HTML estático, Apache, sem robots.txt e sem sitemap.xml (404 nos dois), páginas em iso-8859-1 lidas
  como windows-1252. O servidor informa `Last-Modified`.
- SP: índices `/<letra>/est-<letra>.htm`. Outros estados: `/index_<uf>.htm` leva a páginas por linha
  (`/efcb_mg_linhacentro/...`).
- Ficha em tabela com rótulos; código `UF-0000`; imagens em `fotos/`, miniaturas em
  `fotos/fotospeq/`, mapas em `/ramais/`.
- Legendas: "ACIMA:" e "AO LADO:" descrevem as imagens anteriores; "ABAIXO:", a próxima. Várias
  imagens seguidas podem dividir uma legenda.
- Páginas têm links vazios para fotos de outras estações, sobras do modelo (`exibida=false`).
- Links relativos quebrados existem, como `amapa/indice.htm` dentro de `/f/`.
