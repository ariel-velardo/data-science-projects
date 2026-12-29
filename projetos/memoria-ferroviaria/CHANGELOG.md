# Changelog

## 0.4.0 (29/12/2026)

- **Sessões de coleta:** `collect --max-horas` e `resume --max-horas`, combináveis com `--limit`. O tempo
  inclui pausas e quedas de internet. No prazo, nada novo começa, o recurso em andamento termina, o
  volume WARC é fechado com SHA-256 e os relatórios são atualizados.
- **Queda de internet:** uma sonda distingue a falha deste computador da falha do site. Sem internet, a
  coleta espera de forma progressiva e nenhum recurso é dado como indisponível nem gasta tentativa.
- **Conferência no início de cada sessão:** parciais, recursos em processamento, sobra do WARC, SHA-256
  dos 300 últimos arquivos e páginas preservadas cujos links não chegaram a ser registrados. Arquivo
  corrompido vai para a quarentena e volta do WARC. `reconciliar` confere o acervo inteiro.
- **Banco mais antigo que o acervo é recusado:** antes, continuar com um backup antigo cortaria capturas
  válidas do WARC.
- **Recuperação:** `backup-db`, `restore-db` e `rebuild-db --dry-run | --output [--base]`. O banco em uso
  nunca é sobrescrito, e o substituído é guardado. Banco sumido não vira mais banco vazio.
- **Menu** `INICIAR_MEMORIA_FERROVIARIA.bat`, com a coleta bloqueada enquanto não houver autorização.
- **`simular`:** ensaio completo com um site inventado, em processos separados e pasta isolada.
- Novos comandos de consulta: `panorama`, `espaco`, `pendencias`, `prontidao` e `warc conferir`.
- O arquivo recebido é relido do disco e conferido antes de valer. O manifesto passa a guardar tipo,
  profundidade, cabeçalhos HTTP e a URL pedida, e uma linha cortada por queda não estraga a seguinte.
- Redirecionamentos vistos só no inventário também entram no WARC.
- Navegação offline com o pywb testada no Windows, com dados sintéticos.
- Banco de controle na versão 7 (tabela `sessoes`), com migração automática.
- Preparação para o Git: `.gitignore` reforçado, README com todos os comandos e guias sem caminhos ou
  dados pessoais.

## 0.3.3 (29/12/2026)

- `reler` e `09_releitura.ps1`: nova leitura só das páginas anotadas em `revisitas`, em blocos, com
  pausas, limite de tempo opcional, espera sem internet e retomada das páginas que faltam.
- Uma nova leitura não apaga o que era válido: a comparação é feita campo a campo, e as diferenças ficam
  em `divergencias`. O mesmo vale para as mídias associadas e para a classe das imagens. Página que
  deixa de parecer ficha não substitui a anterior.
- Parser na versão 6: "Data de abertura do prédio atual", datas com "provavelmente", "prov.", "entre
  X e Y" e "anos 1920-30", altitude "1.043 m", códigos "SPP-0980" e "SP--0896", e a segunda linha ou
  ramal da ficha.
- Parser na versão 7: "Município de ?", "de -" e "de xx" ficam sem município, com o texto no alerta, e
  "Município de X (1960-)" sem UF não vira companhia. Vale para os textos guardados, sem nova leitura:
  `READING_VERSION` diz a partir de qual versão uma página não precisa ser relida.
- `reclassificar` aplica o parser atual aos textos originais guardados, sem acessar o site.
- `diagnostico --comparar` compara o banco com um backup e gera `comparativo_releitura.md` e `.csv`. A
  planilha ganha as abas "Antes e depois", "Divergências" e "Por categoria".
- Relatório de dimensionamento com a composição por categoria e por parcela de tempo, e com o mesmo
  total repartido pela classe atual das imagens.
- Releitura concluída em 29/12/2026: 2.282 páginas, sem falhas e sem mudanças no site. Os resultados e o
  que falta para a coleta estão em `control/reports/comparativo_releitura.md` e
  `prontidao_preservacao.md`, no HD.
- Banco de controle na versão 6, com migração automática.

## 0.3.2 (28/12/2026)

- `amostrar`: amostra aleatória estratificada, com semente, medida por HEAD. Estatísticas por categoria,
  intervalos por bootstrap e três cenários por camada.
- `diagnostico`: auditoria de campos, estações, índices, companhias, imagens e links. Grava dois
  relatórios em Markdown, dez CSV, a planilha `inventario_ferroviario_diagnostico.xlsx` e o painel.
- Tabela de correspondência entre o nome original e a companhia normalizada, por contexto e não só por
  estado. Decisões DH-001 (E. F. Norte, do Rio de Janeiro, distinta da paulista) e DH-002 (E. F.
  Minas-Rio, variação de E. F. Minas e Rio entre Cruzeiro e Três Corações), com fontes.
  DH-003 associa E. F. Sul de Minas e Rede Sul-Mineira sem unir os identificadores, com o Decreto 7.704/1909
  e o artigo de Paulo Paranhos (Revista da ASBRAP nº 21, p. 933) entre as fontes.
- `reclassificar` também registra a classe provável das imagens, com evidência e confiança, em tabela
  separada. A classe oficial só muda por legenda, capa ou endereço de mapa.
- Parser na versão 5:
  - "Município de" sem UF derrubava o nome e as companhias, e a linha virava companhia.
  - Companhia sem período ou com "(n/d)" era perdida.
  - "(anos 1960-1975)" e semelhantes saem do nome da companhia; os anos ficam vazios.
  - Código com dois hifens e rótulo "Altitude" com erro de digitação são aceitos.
  - Um título com link ("Estações da linha") era tomado pela lista de estações vizinhas, que ficavam
    sem separar.
- As fichas já lidas não foram alteradas: as páginas afetadas estão em `revisitas`.
- Página com erro definitivo não deixa mais "Documentos" como desconhecido no `estimate`.
- Banco de controle na versão 5, com migração automática. Nova dependência: XlsxWriter.

## 0.3.1 (28/12/2026)

- Correção da queda do inventário em páginas com o nome do município vazio ("Município de , RO"). O
  campo fica vazio e a ficha recebe um alerta.
- Falha ao extrair uma página não encerra mais o inventário: ela é registrada em `falhas_extracao`, e
  as demais etapas da página e as outras páginas continuam. Erros de disco, banco e memória ainda param
  tudo.
- Parada preventiva com 5 falhas de extração seguidas ou 10 nas últimas 50 páginas.
- Classificação das imagens: a classe era gravada antes de a imagem existir no banco e se perdia. Sem
  indício suficiente, a imagem fica como "desconhecida".
- Comandos `reclassificar` (corrige o que já foi lido, sem acessar o site) e `qualidade` (relatório em
  JSON e CSV).
- Banco de controle na versão 4, com migração automática. Parser na versão 4.
- Conexões HTTPS confiam também nos certificados do Windows, no instalador (`truststore` do pip) e no
  acesso ao site. Antivírus que inspecionam o HTTPS, como o Kaspersky, faziam a instalação falhar. A
  verificação dos certificados e os hashes das dependências continuam obrigatórios.
- Tempo limite do pip de 120 s: o antivírus segura o fim dos downloads grandes.
- Testes da codificação dos scripts `.ps1` e do instalador.

## 0.3.0 (28/12/2026)

- `inventory --continuo`: inventário até o fim, em blocos com pausas, com retomada, espera quando a
  internet cai e bloqueio da suspensão automática do Windows só enquanto roda.
- O inventário registra os dados factuais de cada estação. Históricos, depoimentos e legendas são
  descartados.
- Contagem de estados, municípios, companhias, linhas, mídias, links quebrados e páginas idênticas.
- `estimate` com cenários mínimo, provável e máximo, por tipo de conteúdo, e percentual do HD.
- `dashboard`: painel offline em `control/reports/dashboard.html` (Plotly).
- `EXPECTED_CAPACITY_TB`: confere também a capacidade do HD antes de gravar.
- Correção dos períodos de companhias com "c.", "n/d", "?" e "1966/7".
- Banco de controle na versão 3, com migração automática.
- Script `08_inventario_completo.ps1`.

## 0.2.0 (28/12/2026)

- WARC 1.1 com deduplicação, volumes, teto, índice CDXJ e extração.
- `estimate` e `inventory --sortear`.
- Scripts PowerShell 01 a 07 e `PRIMEIROS_PASSOS_WINDOWS.md`.
- Correção da associação de legendas ("ABAIXO:", legendas compartilhadas, grades de imagens).
- Ampliações que apontam para outra imagem são sinalizadas, e a foto exibida é preservada.
- `collect --update` reverifica também erros, quarentena e redirecionamentos.
- Fotos abertas por JavaScript, endereços descartados e páginas sem ficha deixam de sumir.
- Banco de controle na versão 2, com migração automática.

## 0.1.0 (28/12/2026)

- Primeira versão da infraestrutura: armazenamento, inventário, coleta bloqueada, extração, camadas
  Silver e Gold, validação, relatórios e linha de comando.
- Ajustes do parser a partir de páginas reais: sequência de municípios ("Municípios de A; B"),
  título lateral "Estações da linha", depoimentos com aspas internas e créditos com iniciais.
