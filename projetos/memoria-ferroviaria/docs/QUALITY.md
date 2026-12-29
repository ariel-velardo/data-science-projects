# Qualidade

## Testes

`python -m pytest` executa 439 testes sem internet e sem HD, com volume simulado e páginas
sintéticas. Em 28/12/2026 todos passaram no Windows 11 com Python 3.11.9. As versões anteriores da
suíte também passaram em Linux (Python 3.11.18) e sob Wine. Um deles mata o processo de verdade, duas vezes, e confere a retomada.

As travas principais foram testadas ao contrário: removidas do código uma a uma (bloqueio da coleta,
recusa do `C:`, corte da sobra do WARC, deduplicação, transação única), algum teste falhou em todas.

| Exigência | Onde |
|---|---|
| HD ausente, unidade incorreta, letra alterada, espaço, escrita, desconexão | `test_storage.py`, `test_engine.py` |
| Duplicados, download interrompido, retomada, integridade, idempotência | `test_engine.py`, `test_fetcher.py` |
| HTML malformado, caracteres especiais, codificações, URLs relativas | `test_urls_text.py` |
| Redirecionamentos, links quebrados, robots.txt, bloqueios | `test_fetcher.py`, `test_engine.py` |
| Homônimas, datas aproximadas, dados ausentes | `test_parsers.py` |
| WARC, volumes, quedas e ausência de temporários no SSD | `test_warc.py` |
| Encerramento forçado do processo | `test_process_kill.py` |
| Campos vazios, falha isolada por página, parada preventiva, classificação | `test_robustness.py` |
| Estimativa contra um site de tamanho conhecido | `test_estimate.py` |
| Amostra, bootstrap, cenários e classe provável das imagens | `test_sizing.py` |
| Normalização de companhias e decisões históricas | `test_companies.py` |
| Auditorias, CSV, planilha e painel do diagnóstico | `test_diagnosis.py` |
| Coleta em massa bloqueada | `test_engine.py`, `test_processing_cli.py` |

O código que consulta o Windows (`WindowsVolumeProbe`) foi exercitado sob Wine com uma unidade `E:`
de teste: inicialização, letra trocada, disco errado, unidade ausente e recusa do `C:`. No Windows 11,
com o HD real, foram confirmados em 28/12/2026 a identificação do volume, a inicialização, a escrita
e o piloto. **Desconexão, letra trocada e disco errado continuam validados só por simulação.**

## Piloto de 28/12/2026

16 páginas reais de SP, MG, RJ e RS, lidas em memória. Nenhum texto ou imagem foi gravado.

- 16 de 16 páginas extraídas.
- Todos os valores extraídos aparecem literalmente na página de origem.

| Campos | Páginas com o campo |
|---|---|
| código, nome, UF, município, companhias, km, altitude, inauguração, prédio, uso, trilhos | 16 |
| histórias, referências, mídias, atualização da página, próxima estação | 16 |
| linha / ramal | 15 / 1 |
| estação anterior | 15 (Praia Formosa é início de linha) |
| depoimentos | 8 |
| nomes anteriores / municípios anteriores / conservação | 3 / 2 / 1 |
| fechamento, demolição, coordenadas | 0 |

"Com o campo" inclui valores que a própria página deixa em aberto, como "n/d", "-" e "com? trilhos".

A conferência automática prova que o valor existe na página. Ela **não prova que foi parar no campo
certo**: a primeira versão juntava a sequência de municípios de Caieiras e Franco da Rocha em um só
valor, sem nenhuma divergência apontada. O erro foi achado na leitura do relatório. Revise uma
amostra manualmente ao ampliar o piloto.

### Revisão de legendas nas mesmas 16 páginas

Todas as imagens exibidas foram conferidas por uma lista de casos suspeitos. Problemas da versão
0.1.0, já corrigidos:

- Cotegipe: a legenda "ABAIXO:" ia para a foto errada, e a certa ficava sem.
- Bagé, Jundiaí e Guaranésia: fotos em conjunto, com uma só legenda; só a última a recebia.
- Francisco Morato, Perus e Guaranésia: miniaturas que apontam para a ampliação de outra imagem. A foto
  exibida se perdia.

Continua possível haver legenda errada em layouts não vistos. Imagem sem legenda gera alerta.

## Revisão técnica de 28/12/2026

| Risco encontrado | Correção |
|---|---|
| Quarentena e erros esgotados nunca eram tentados de novo | `collect --update` volta a eles |
| Fotos abertas por JavaScript não eram descobertas | endereços em `onclick` e `javascript:` |
| Endereços repetitivos eram descartados sem registro | ficam no banco como `ignorado`, com motivo |
| Páginas sem ficha paravam na Bronze | vão para `silver/pages` |
| Miniaturas coletadas não apareciam nos metadados | caminho e SHA-256 próprios |
| Original ausente interrompia o `process` inteiro | a falha é listada, e o resultado anterior continua |
| Banco Gold podia usar temporários no SSD | temporários em memória |
| Banco corrompido só apareceria no meio do uso | conferência ao abrir |
| Aviso do servidor no lugar de páginas passaria por conteúdo novo | `validate` aponta conteúdo idêntico em várias páginas |

### Diferenças de layout encontradas

- Título lateral "Siga a linha" ou "Estações da linha".
- Rótulo com e sem negrito ("Altitude:").
- "Município de", "Município do" e "Municípios de A (1883-1889); B (1889-)".
- Vários valores em um campo: "c.1902 (antiga); 10/5/2014 (nova)".
- Legendas em tabela ao lado, abaixo da imagem ou em galeria.
- Páginas simples, só com fotos e sem ficha (túneis). São classificadas como "outra".
- Links vazios para fotos de outras estações, sobras do modelo de página.

## Inventário de amostra de 28/12/2026

23 recursos acessados (20 páginas e 3 imagens medidas com HEAD): 1.378 URLs internas descobertas e
nenhum erro. A amostra é composta de índices, então **não serve para estimar o tamanho do acervo**.
Estimativas exigem 30 ou mais itens sorteados por grupo.

## Como ler o `estimate`

- **Medido:** contado ou lido.
- **Estimado:** média de itens sorteados x quantidade, com intervalo de 95%.
- **Desconhecido:** amostra insuficiente. Nenhum número é mostrado.

O sorteio só alcança o que já foi descoberto. Leia primeiro os índices, senão a amostra ignora partes
do site que ainda não apareceram. O intervalo cobre o acaso do sorteio, não esse tipo de lacuna.
Fotografias, mapas e recortes são contados juntos: só o processamento da página os separa.

## Limitações conhecidas

- Créditos: extração por padrões de texto. Pode faltar ou sobrar nome.
- Tipo de mídia: um recorte de jornal sem data entre parênteses pode ser marcado como fotografia.
- Depoimentos: só citações que abrem a linha e terminam em "(autor, data)".
- Fechamento e demolição citados no meio do texto não são extraídos.
- Índices sem as classes CSS usuais geram links, mas não entradas de índice.
- Nomes de índice em maiúsculas, sem link, companhia ou linha são tratados como título.
- `estimate` supõe 1.000 bytes de cabeçalhos por item no WARC e nenhuma compressão em imagens.
- A coleta integral nunca foi executada contra o site.
- Importar um backup com nomes de arquivo em outra codificação pode exigir ajuste.

## Contagens do inventário

- Companhias: grafias equivalentes são unidas ("Estrada de Ferro" e "E. F."). Nomes diferentes da
  mesma empresa em épocas diferentes contam separados.
- Linhas e ramais: nome da linha mais a primeira companhia da ficha. É uma aproximação.
- Links quebrados: todas as páginas são verificadas; imagens e documentos, só os sorteados.
- Banco de dados na estimativa: tamanho atual por item registrado, com 5 cópias de segurança.

## Relatório `qualidade`

Lista campos ausentes, datas que não puderam ser interpretadas, companhias suspeitas, falhas de extração
e imagens sem classe. "n/d", "s/d" e "desconhecido" contam como data ausente, não como inválida.
Nada é corrigido automaticamente.

O inventário não guarda legendas. Por isso, a classe das imagens lidas antes da versão 0.3.1 só pode ser
definida relendo as páginas da tabela `revisitas`, com `reler`. Os mapas foram reconhecidos pelo endereço.
Imagens citadas só por páginas que não são ficha (pontes, túneis, textos gerais) continuam sem classe.

## Dimensionamento e `diagnostico`

- `amostrar` ordena cada categoria pelo SHA-256 de `semente:URL`. A mesma semente dá a mesma amostra.
- Item inexistente (404) conta como zero no total. Item sem tamanho fica fora da média, aparece na
  tabela e pesa como o percentil 95 no cenário conservador.
- Situação dos campos: interpretada; ausente na fonte; presente, não interpretada; inválida; não
  aplicável; depende de revisão; não armazenada nesta etapa.
- Classe provável das imagens: nível "alta" quando o limite inferior de 95% da precisão do grupo é de
  0,95 ou mais; "baixa", de 0,60 ou mais. Testada em São Paulo com a regra aprendida nos outros
  estados, "alta" acertou 163 de 165 imagens e "baixa", 120 de 180. Um nível intermediário acertou só
  21 de 34 e foi retirado.
- Companhias: grafias diferentes só entram na mesma entidade com evidência de contexto (linha ou ramal,
  estações vizinhas, antecessora ou sucessora). Período e estado são registrados, mas sozinhos não unem
  nem separam. Sem evidência, o nome fica pendente. A expansão de siglas é conhecimento geral.
- Decisões históricas ficam em `inventory/company_decisions.py`, com contexto, justificativa e fontes.
  Valem só para a linha e o trecho informados. Cada uma tem teste em `test_companies.py`.
- "Nome" ausente como "presente, não interpretada" e "município" ausente como "ausente na fonte" se
  baseiam na releitura de uma pequena amostra de páginas.

## Revisão recomendada

1. `campos_nao_reconhecidos` e `alertas` nos metadados.
2. Datas com `aproximada`, `incerta` ou `observacao`.
3. Estações com código repetido (pastas com sufixo).
