# Arquitetura

## Princípios

1. O original é imutável. Tudo o mais pode ser reconstruído a partir dele.
2. Nenhum módulo grava dados sem passar por `storage.Storage`.
3. Cada recurso está sempre em um estado recuperável.
4. O que não foi reconhecido fica visível, em vez de ser descartado ou adivinhado.

## Fluxo

| Etapa | Módulo | Saída |
|---|---|---|
| Descoberta | `crawler/links.py`, `crawler/urls.py` | `recursos`, `vinculos`, `entradas_indice` |
| Acesso HTTP | `crawler/fetcher.py` | bytes em streaming |
| Preservação | `crawler/preserve.py`, `crawler/warc.py` | `bronze/`, `quarantine/`, manifesto |
| Fila | `crawler/engine.py`, `database/control.py` | estados e versões |
| Extração | `parsers/` | modelo `Station` |
| Estimativa | `inventory/estimate.py` | medido, estimado e desconhecido |
| Silver | `processing/silver.py` | uma pasta por estação |
| Gold | `processing/gold.py` | SQLite e Parquet |

## Estados de um recurso

```text
descoberto ─> inventariado ─> em_coleta ─> coletado
     └──────────────────────────┘ ├─> erro          (repetido até RETRY_TIMES execuções)
                                  ├─> inexistente   (404/410; versões antigas permanecem)
                                  ├─> quarentena    (conteúdo inválido)
                                  └─> redirecionado
externo, proibido_robots e ignorado: registrados, nunca coletados
```

## Decisões

### D1. `httpx` no lugar do Scrapy

O Scrapy era a preferência inicial. Com uma requisição a cada 3 segundos, o que ele tem de melhor
(concorrência) não é usado, e três requisitos teriam de ser construídos por fora dele:

- a retomada do Scrapy usa um diretório próprio, separado do SQLite transacional pedido aqui;
- a gravação em streaming para `.part`, com SHA-256, exige substituir o caminho padrão, que entrega
  a resposta já em memória;
- a parada imediata quando o HD some precisa atravessar o reator assíncrono.

O custo da escolha é manter cerca de 300 linhas em `fetcher.py`: ritmo adaptativo, `Retry-After`,
espera progressiva e robots.txt, todas cobertas por testes. Se um dia houver várias fontes ou
concorrência, vale reavaliar. A troca ficaria restrita a `fetcher.py` e `engine.py`.

### D2. Arquivos da Bronze nomeados pelo SHA-256

`bronze/images/ab/ab12....jpg`. O mesmo conteúdo em várias URLs ocupa um arquivo, uma versão nova
nunca sobrescreve a antiga e a integridade se verifica pelo próprio nome. O custo é o nome pouco
amigável, resolvido por `midias.json`, pelo manifesto e por `export-station`.

### D3. Identidade da estação pela URL

`id_interno` é um UUIDv5 da URL canônica. Nome e código são atributos: há homônimas, e um código
pode se repetir por erro de digitação. A pasta na Silver usa `UF/código-nome` e recebe um sufixo se
houver colisão.

### D4. Domínio com e sem `www`

As duas variantes e `http/https` viram `https://www.estacoesferroviarias.com.br`. Redirecionamentos
são seguidos um a um, e um destino externo é registrado sem ser acessado.

### D5. SQLite e Polars, sem DuckDB

O `AGENTS.md` do repositório indica DuckDB como padrão analítico. A especificação deste projeto pede
SQLite e Polars, e ela prevalece aqui. Os Parquet da Gold podem ser lidos com DuckDB.

### D6. PyArrow dispensado

O Polars grava Parquet sozinho.

### D7. Três travas para a coleta

`BULK_DOWNLOAD_ENABLED`, `AUTHORIZATION_SCOPE` e `AUTHORIZATION_REFERENCE`. Uma chave ligada por
engano não basta, e a referência documenta a base da autorização.

### D8. WARC em paralelo à Bronze

Gravado no momento da captura, com deduplicação, volumes e teto. Estratégia em [WARC.md](WARC.md).

### D9. Estimativa só com amostra sorteada

A visita normal começa pelos índices, que são páginas grandes e cheias de links. Extrapolar daí daria
números errados. `estimate` só usa itens sorteados, exige 30 por grupo e mostra intervalo de 95%.

### D10. Toda página processada chega à Silver

Páginas sem ficha (túneis, índices, textos avulsos) vão para `silver/pages`, para que nada fique só
na Bronze sem ninguém perceber.

### D11. Sessões curtas em vez de uma execução longa

A coleta leva dezenas de horas, e o computador não precisa ficar ligado. Cada sessão confere o que a
anterior deixou, trabalha até o prazo e fecha o próprio volume WARC. O prazo inclui pausas e quedas de
internet, para que "2 horas" sejam 2 horas de relógio. O mesmo laço do inventário é usado.

### D12. Sem internet não é site fora do ar

Depois de uma falha de rede, o programa tenta abrir uma conexão com serviços públicos de DNS (1.1.1.1,
8.8.8.8 e 9.9.9.9), sem enviar dados. Se nenhum responde, o problema é local: a sessão espera de 15 s a
5 min entre as sondas e só volta após duas respostas seguidas. Se respondem, o problema é do site: três
recursos seguidos sem resposta levam a esperas de 2 a 30 min e, por fim, ao encerramento.

## Dependências

| Pacote | Uso |
|---|---|
| beautifulsoup4, lxml | leitura tolerante de HTML antigo |
| httpx | HTTP com streaming |
| pydantic, pydantic-settings | modelos e configuração validada |
| polars | tabelas e Parquet |
| warcio | arquivos WARC |
| typer, rich | linha de comando |
| pytest, ruff | testes e estilo (desenvolvimento) |

As versões exatas e seus hashes estão em `requirements-lock.txt`. Para atualizar:

```powershell
uv pip compile pyproject.toml --extra dev --universal --python-version 3.11 --generate-hashes -o requirements-lock.txt
```
