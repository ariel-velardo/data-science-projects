# Dicionário de dados

## Convenções

- `original`: texto como está na página. Nunca é alterado.
- `normalizado`: interpretação. Vazio quando não há leitura segura.
- Ausência é `null` ou lista vazia. Não há valores presumidos.
- Situações como uso e trilhos valem para a data da página.

## Datas (`HistoricalDate`)

| Campo | Significado |
|---|---|
| `original` | "c.1902 (antiga)" |
| `normalizado` | `AAAA`, `AAAA-MM` ou `AAAA-MM-DD`; vazio em intervalos |
| `inicio`, `fim` | limites do período; vazios quando a data é aproximada ou incerta |
| `precisao` | dia, mes, ano, intervalo, decada, desconhecida |
| `aproximada` | a página usa "c.", "cerca de" ou década |
| `incerta` | a página usa "?", "provavelmente", "prov." ou "possivelmente" |
| `qualificador` | texto entre parênteses, como "antiga" |
| `observacao` | ressalva da interpretação |

Exemplos: `1977-9` é o intervalo 1977 a 1979. `1909/1911` é intervalo com a ressalva de que podem
ser datas alternativas. `01.01.1881` fica com precisão de dia e a ressalva de que pode ser convenção.

**Nunca use `normalizado` sem olhar `aproximada` e `incerta`.**

## Valores (`HistoricalValue`)

`original`, `normalizado`, `ano_referencia` ("km 117,450 (1935)" → 1935) e `observacao`. Números
como `1.023`, em que o ponto pode ser milhar ou decimal, ficam sem valor normalizado. A exceção é a
altitude: o site usa vírgula nos decimais, então `1.043 m` é lido como 1.043 metros, com a ressalva em
`observacao`.

## Estação (`metadados.json` na Silver)

| Campo | Tipo | Observação |
|---|---|---|
| `id_interno` | UUID | derivado da URL; chave primária |
| `codigo` | texto | como SP-0839 |
| `nome`, `nomes_anteriores` | valor, lista | |
| `uf`, `municipio` | texto, valor | município mais recente informado |
| `municipios_anteriores` | lista | nome, ano inicial e final |
| `companhias` | lista | nome, período, `em_aberto` |
| `linha`, `ramal` | valor | em geral, um dos dois; os dois quando a ficha cita uma linha e um ramal |
| `quilometragem`, `altitude_m` | valor | km e metros |
| `inauguracao`, `construcao_predio` | datas | podem ter mais de uma. Se a página traz "Data de abertura do prédio atual", o valor fica em `construcao_predio` e um alerta informa isso |
| `fechamento`, `demolicao` | datas | só se houver campo próprio; ausentes nas 16 páginas do piloto |
| `uso_informado` | valor | |
| `trilhos` | valor | com_trilhos, sem_trilhos, incerto |
| `conservacao` | valor | palavra explícita no campo de uso, como "demolida" |
| `coordenadas` | valor | ausente nas 16 páginas do piloto |
| `estacoes_anteriores`, `proximas_estacoes` | listas | ordem da página, sem indicar sentido do trem |
| `autor_pagina`, `atualizacao_pagina` | texto, data | |
| `url_original`, `coletado_em`, `sha256_origem`, `codificacao` | texto | procedência |
| `alertas`, `campos_nao_reconhecidos` | listas | itens para revisão humana |
| `contagens` | objeto | quantidade de mídias, referências e caracteres |

Textos ficam em arquivos separados: `conteudo_completo.txt`, `historia_estacao.txt`,
`historia_linha.txt`, `depoimentos.txt`, `referencias.txt`. `midias.json` e `creditos.json` trazem
URL, miniatura, legenda original, créditos, SHA-256 e caminho relativo à raiz do HD.

### Mídias (`midias.json`)

| Campo | Significado |
|---|---|
| `url` | maior versão publicada: a ampliada, se existir |
| `url_miniatura` | versão exibida na página, quando há ampliação |
| `url_vinculada` | destino do clique quando ele leva a **outra** imagem, um erro do site |
| `capa` | foto ao lado do nome da estação |
| `exibida` | falso para links sem miniatura; costumam ser sobras copiadas de outra página |
| `legenda` | texto como publicado |
| `legenda_compartilhada` | uma legenda vale para várias imagens; veja "esquerda" e "direita" no texto |
| `creditos` | nomes extraídos da legenda, que prevalece em caso de dúvida |
| `sha256`, `caminho` | arquivo preservado; vazios se ainda não foi coletado |
| `largura`, `altura` | medidas do arquivo preservado, em pixels |
| `sha256_miniatura`, `caminho_miniatura` | o mesmo, para a miniatura |

"Maior versão publicada" é a maior que o site oferece. O original em alta resolução pode existir só
com o autor da foto.

## Gold

`estacoes` (chave `id_interno`) e, ligadas a ela, `datas`, `companhias`, `municipios_anteriores`,
`vizinhas` e `midias`. À parte, `entradas_indice` e `paginas`. As colunas `*_original` guardam o texto da página. Listas curtas estão em
JSON. `vizinhas.id_vizinha` é preenchida quando a outra página também foi processada.

A `classe` de uma imagem é fotografia, mapa, recorte ou `desconhecida`, quando a página não traz
indício suficiente.

## Controle (`control/inventory/controle.sqlite3`)

| Tabela | Conteúdo |
|---|---|
| `recursos` | URL, tipo, estado, HTTP, tamanho, tentativas, último erro, datas; `papel` e `classe` das imagens; `sha256_lido` da página |
| `fatos_estacao` | dados factuais da ficha lida no inventário (JSON, sem textos autorais), variação de estrutura, tempo de leitura |
| `midias_pagina` | imagens de cada página: classe e indicadores de legenda, legenda compartilhada e créditos, sem os textos |
| `falhas_extracao` | página, etapa, erro e datas das falhas de extração |
| `revisitas` | páginas que precisam ser relidas e o motivo |
| `divergencias` | diferenças entre a ficha guardada e uma nova leitura: campo, valores e tipo (recuperado, reinterpretado, corrigido, alterado, mantido). "alterado" e "mantido" ficam com situação "revisar" |
| `amostra_estratos` | população e tamanho da amostra de cada categoria, por semente |
| `amostras` | itens sorteados e a ordem do sorteio |
| `classificacao_imagens` | classe confirmada ou provável de cada imagem, com confiança, precisão medida e evidência. É inferência: não substitui `recursos.classe` |
| `vinculos` | página de origem, destino e relação (link, imagem ampliada etc.) |
| `versoes` | cada conteúdo preservado, com SHA-256, caminho, origem e cabeçalhos |
| `entradas_indice` | estações citadas nos índices, inclusive as que não têm página |
| `warc_volumes`, `warc_registros` | volumes e posição de cada registro WARC |
| `processados` | versão do parser e pasta na Silver |
| `execucoes` | histórico de comandos, duração e resultado, um por bloco |
| `sessoes` | sessões de coleta: limites, recursos, bytes, tempo total, tempo sem internet e motivo do fim |
