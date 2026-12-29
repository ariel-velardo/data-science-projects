# Roadmap

Atualizado em 29/12/2026.

## Etapa 1: infraestrutura (concluída no código)

- [x] Validação de identidade do HD e gravação atômica
- [x] Banco de controle, retomada e checkpoints
- [x] Inventário com escopo, robots.txt e limite
- [x] Coleta integral implementada e bloqueada
- [x] Extração de metadados e piloto com 16 páginas
- [x] Silver, Gold, validação e relatórios
- [x] Importação de backup e exportação por estação
- [x] Testes e documentação

## Etapa 1b: revisão técnica (concluída no código)

- [x] Revisão crítica e correções (lista em `docs/QUALITY.md`)
- [x] WARC com deduplicação, volumes, índice e recuperação
- [x] Estimativa progressiva
- [x] Scripts numerados e guia para Windows

## Etapa 1c: uso efetivo (concluída no código)

- [x] Inventário contínuo, contagens, cenários e painel offline

## Etapa 2: ativação no computador de uso

- [x] Instalar no Windows 11 (script 01), com a suíte completa aprovada
- [x] Preencher `CONTACT` no `.env`
- [x] Executar `doctor` e `init-storage` com o HD real
- [x] Executar `pilot` e `validate` com gravação no HD
- [ ] Testar uma desconexão real durante um `inventory`
- [x] Testar a navegação offline com pywb no Windows (acervo sintético)

## Etapa 3: autorização

- [ ] Contatar o responsável pelo site e perguntar também se há um backup
- [ ] Registrar o escopo em `docs/SOURCE_AND_RIGHTS.md` e no `.env`
- [ ] Conferir `estimate` e confirmar `WARC_MODE` antes da coleta

## Etapa 4: inventário completo e coleta

- [x] Inventariar todas as páginas (concluído em 28/12/2026)
- [x] Isolar falhas por página e classificar imagens (0.3.1)
- [x] Reler as páginas da tabela `revisitas` (`reler`, 28 e 29/12/2026)
- [ ] Revisar as `divergencias` com situação "revisar"
- [x] Separar períodos e linhas lidos como companhia (parser 5; vale para as próximas leituras)
- [x] Medir mídias por amostra e estimar o tamanho do acervo (`amostrar`)
- [x] Auditar estações, companhias, imagens e links (`diagnostico`)
- [ ] Investigar companhias homônimas com grafia idêntica, hoje tratadas como a mesma empresa
- [ ] Revisar as companhias pendentes e aplicar a normalização na Gold
- [ ] Conferir as citações sem página que parecem estações
- [x] Sessões de coleta por tempo, espera sem internet e bloqueio da suspensão (0.4.0)
- [x] Reconstruir o banco pelos manifestos, menu do Windows e simulação completa (0.4.0)
- [ ] Coleta-piloto autorizada, pequena, com `validate`, `process` e consulta ao WARC
- [ ] Guardar uma segunda cópia do acervo em outro disco
- [ ] Rodar a coleta em sessões (`collect --max-horas`), com `validate` de tempos em tempos
- [ ] Revisar `campos_nao_reconhecidos` e ajustar o parser

## Etapa 5: plataforma (fora do escopo atual)

- [ ] Geocodificação com fonte e grau de confiança separados do dado original
- [ ] API, interface, mapas, pesquisa e recursos de IA
- [ ] Informações próprias, separadas do acervo original
