# Memória Ferroviária

Ferramenta pessoal para inventariar, preservar, organizar e validar dados sobre a história das
estações ferroviárias brasileiras. A fonte é o site
[Estações Ferroviárias do Brasil](https://www.estacoesferroviarias.com.br/), resultado de décadas
de pesquisa de Ralph Mennucci Giesbrecht.

> **Situação (versão 0.4.0):** a infraestrutura está pronta e testada, e o inventário foi concluído.
> A coleta em massa está **bloqueada** até haver um escopo de autorização. Veja
> [docs/SOURCE_AND_RIGHTS.md](docs/SOURCE_AND_RIGHTS.md).

## Objetivos

- Preservar os arquivos originais com hash, data, URL e procedência.
- Extrair dados estruturados sem inventar informação nem precisão.
- Permitir interrupção e retomada sem baixar de novo o que está íntegro.
- Deixar uma base reutilizável para análises, mapas e aplicações futuras.

Fora desta etapa: frontend, backend web, RAG e recursos de IA. O uso é pessoal, sem fim comercial.

## Arquitetura em resumo

```text
site ou backup ──> BRONZE ──────> SILVER ─────────> GOLD
                   originais e    uma pasta por     SQLite e
                   WARC           estação, UTF-8    Parquet
                        └──── controle.sqlite3 ────┘
                         fila, versões, execuções
```

- **Código, `.venv`, configuração e testes** ficam no SSD (esta pasta).
- **Todo o acervo**, bancos, logs, temporários e relatórios ficam em `E:\MemoriaFerroviaria`.
- Sem o HD correto, os comandos que gravam dados param. Não existe alternativa no `C:`.

Detalhes em [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Estrutura do código

```text
src/memoria_ferroviaria/
    config/       configuração central (.env)
    storage/      identidade do HD e gravação segura
    crawler/      URLs, links, HTTP, fila e preservação
    inventory/    inventário, piloto, diagnóstico e relatórios
    parsers/      codificação, datas, números e páginas de estação
    processing/   Silver, Gold, exportação e importação de backup
    models/       modelos Pydantic
    database/     banco de controle
    validation/   conteúdo recebido e integridade do acervo
    simulation/   site inventado para ensaiar a coleta inteira
    cli.py        comandos
tests/            testes com HD simulado e páginas sintéticas
docs/             documentação técnica
```

## Requisitos

- Windows 11, PowerShell e Python 3.11 ou superior.
- HD externo com o nome configurado em `EXPECTED_VOLUME_LABEL`.
- Internet somente para instalar dependências e para os comandos que acessam o site, indicados na
  tabela de [comandos](#comandos).

## Instalação

Depois de instalado, o uso diário é pelo menu: dois cliques em
**`INICIAR_MEMORIA_FERROVIARIA.bat`**, nesta pasta.

O caminho mais simples é o guia [PRIMEIROS_PASSOS_WINDOWS.md](PRIMEIROS_PASSOS_WINDOWS.md), com os
scripts numerados:

| Script | O que faz |
|---|---|
| `01_instalar.ps1` | Cria a `.venv`, instala as versões travadas, cria o `.env` e testa |
| `02_verificar_ambiente.ps1` | Verifica ambiente e HD |
| `03_inicializar_hd.ps1` | Registra o HD e cria a pasta, após confirmação |
| `04_executar_piloto.ps1` | Piloto com 16 páginas |
| `05_inventario.ps1` | Inventário em pequenas quantidades e estimativa |
| `08_inventario_completo.ps1` | Inventário até o fim, com painel. Continua de onde parou |
| `09_releitura.ps1` | Relê só as páginas anotadas. Aceita `-MaxHoras` e continua de onde parou |
| `06_status.ps1` | Andamento |
| `07_validar_integridade.ps1` | Confere o acervo |

```powershell
cd <pasta-do-repositório>\projetos\memoria-ferroviaria
powershell -ExecutionPolicy Bypass -File scripts\01_instalar.ps1
```

O equivalente manual:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --require-hashes -r requirements-lock.txt
python -m pip install --no-deps -e .
Copy-Item .env.example .env
python -m pytest
```

### Ativar a .venv

```powershell
.\.venv\Scripts\Activate.ps1
```

Se o PowerShell recusar o script, libere apenas a janela atual:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### Selecionar o interpretador no VS Code

1. Abra a pasta `memoria-ferroviaria`.
2. `Ctrl+Shift+P` e escolha **Python: Select Interpreter**.
3. Selecione `.\.venv\Scripts\python.exe`.

## Configuração do HD externo

1. Conecte o HD e confira a letra e o nome no Explorador de Arquivos.
2. Ajuste o `.env`, se necessário:

   ```dotenv
   DATA_ROOT=E:\MemoriaFerroviaria
   EXPECTED_VOLUME_LABEL=Seagate Portable Drive
   EXPECTED_CAPACITY_TB=3.63
   CONTACT=seu-email@exemplo.org
   ```

3. Verifique e inicialize:

   ```powershell
   python -m memoria_ferroviaria doctor
   python -m memoria_ferroviaria init-storage
   ```

Antes do `init-storage`, o `doctor` termina com falha em "Identidade registrada". É o esperado.
O `init-storage` mostra o volume, pede que você digite `SIM`, cria a pasta do projeto e registra o
número de série do volume. Nada fora de `E:\MemoriaFerroviaria` é alterado.
Mais em [docs/STORAGE.md](docs/STORAGE.md).

## Comandos

Todos começam com `python -m memoria_ferroviaria`.

| Comando | O que faz | Acessa o site | Usa o HD |
|---|---|---|---|
| `doctor` | Verifica ambiente, configuração e HD | não | sim |
| `init-storage` | Registra o HD e cria as pastas | não | sim |
| `inventory --limit 20` | Descobre URLs e metadados, sem gravar conteúdo | sim | sim |
| `inventory --medir-midias` | Mede mídias já descobertas (HEAD) | sim | sim |
| `inventory --sortear` | Sorteia os itens, para alimentar a estimativa | sim | sim |
| `inventory --continuo` | Inventário até o fim, em blocos com pausas | sim | sim |
| `amostrar` | Mede uma amostra sorteada por tipo e região (HEAD) | sim | sim |
| `reler` | Lê de novo só as páginas anotadas, sem gravar o conteúdo | sim | sim |
| `diagnostico` | Audita o inventário: relatórios, CSV, planilha e painel | não | sim |
| `qualidade` | Grava o relatório de qualidade dos dados | não | sim |
| `reclassificar` | Reaplica o parser aos campos guardados e anota o que reler | não | sim |
| `dashboard` | Gera o painel offline em `control\reports\dashboard.html` | não | sim |
| `estimate` | Estima o acervo: medido, estimado e desconhecido | não | sim |
| `pilot` | Extrai dados factuais de 16 estações e gera relatório | sim | sim |
| `pilot --sem-gravar` | O mesmo, só na tela | sim | não |
| `collect --dry-run` | Mostra o plano da coleta | não | sim |
| `collect` | Preserva os originais (exige autorização) | sim | sim |
| `collect --max-horas 2` | O mesmo, em uma sessão com prazo. Aceita também `--limit` | sim | sim |
| `collect --update` | Reverifica o que já foi coletado | sim | sim |
| `resume` | Retoma a última coleta ou inventário. Aceita `--max-horas` e `--limit` | sim | sim |
| `simular` | Ensaia a coleta inteira com um site inventado | não | sim |
| `panorama` / `espaco` / `pendencias` / `prontidao` | Consultas usadas pelo menu | não | sim |
| `reconciliar` | Confere e corrige todo o acervo depois de uma queda | não | sim |
| `backup-db` / `restore-db ARQUIVO` | Copia ou ativa uma cópia do banco | não | sim |
| `rebuild-db --dry-run` / `--output NOME` | Refaz o banco pelos arquivos ([RECOVERY](docs/RECOVERY.md)) | não | sim |
| `process` | Gera Silver e Gold | não | sim |
| `validate` | Confere hashes, bancos e JSONs | não | sim |
| `status` | Mostra o andamento | não | sim |
| `report` | Grava relatório em `control\reports` | não | sim |
| `import-backup PASTA --autorizacao "..."` | Importa cópia entregue pelo responsável | não | sim |
| `warc fechar` / `indexar` / `conferir` / `extrair URL` | Volumes WARC ([docs/WARC.md](docs/WARC.md)) | não | sim |
| `export-station SP-0839` | Exporta uma pasta autossuficiente | não | sim |

Códigos de saída: `0` sucesso, `1` verificação com problemas, `2` erro previsto, `3` falta só o
`init-storage`, `4` pausado por um limite ou por `Ctrl+C`, sem erro, `130` interrupção.

## Interrupção e retomada

`Ctrl+C` encerra com segurança. O recurso em andamento volta para a fila. Depois:

```powershell
python -m memoria_ferroviaria resume
```

Cada sessão começa conferindo o que a anterior deixou e segue do ponto em que parou. Com `--max-horas`,
nenhum acesso começa depois do prazo; a atualização dos relatórios leva cerca de 1 minuto a mais. Sem
internet, a sessão espera e continua sozinha, dentro do prazo. Se o HD for desconectado, a
execução para com uma mensagem; reconecte e use o mesmo comando.

## Tratamento de erros

| Mensagem | O que fazer |
|---|---|
| HD externo não encontrado | Conecte o HD. Confira se está ligado e com letra. |
| O HD do projeto está conectado em F: | Restaure a letra no Windows ou edite `DATA_ROOT`. |
| A unidade se chama '...' | Confira se é o HD certo e corrija `EXPECTED_VOLUME_LABEL`. |
| Identificador diferente do HD registrado | É outro disco, ou o HD foi formatado. Veja RECOVERY. |
| Coleta em massa desabilitada | Defina a autorização. Veja SOURCE_AND_RIGHTS. |
| O site recusou acessos / HTTP 429 | Pare. Tente em outro dia e não contorne o bloqueio. |
| Falha no banco de controle | Siga [docs/RECOVERY.md](docs/RECOVERY.md). |

## Estratégia de backup

Um HD é uma cópia só. Se ele falhar, o acervo se perde. Recomendação 3-2-1: três cópias, em dois
tipos de mídia, uma fora de casa.

```powershell
# Com nenhum comando do projeto em execução. F:\ é um segundo disco.
robocopy E:\MemoriaFerroviaria F:\Backup\MemoriaFerroviaria /E /XD temp /R:2 /W:5
```

`/E` copia sem apagar nada no destino. Evite `/MIR`, que replica exclusões. A cópia não pode ser
usada como armazenamento ativo por engano: o número de série do disco não confere.

## Dicionário de dados

Resumo das tabelas em `gold\sqlite\acervo.sqlite3` e `gold\parquet`:

| Tabela | Uma linha por |
|---|---|
| `estacoes` | página de estação |
| `datas` | data de inauguração, prédio etc., com precisão e ressalvas |
| `companhias` | companhia e período |
| `municipios_anteriores` | município anterior e período |
| `vizinhas` | estação anterior ou próxima |
| `midias` | imagem, mapa, recorte ou documento |
| `entradas_indice` | estação citada em um índice, mesmo sem página própria |
| `paginas` | página processada, com categoria |

Campos completos em [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md).

## Limitações conhecidas

- A coleta integral nunca foi executada contra o site real; foi testada com um site sintético.
- Links quebrados de mídias são conferidos por amostra.
- O piloto cobriu 16 páginas de 4 estados. Outros layouts podem exigir ajustes no parser.
- Créditos e tipos de mídia são heurísticos. A legenda original é sempre guardada.
- "Uso atual" é a situação na data da página e pode não valer hoje.
- Desconexão abrupta pode corromper o sistema de arquivos do HD, algo fora do controle do projeto.
- A navegação offline com pywb foi testada só com dados sintéticos.

Lista completa em [docs/QUALITY.md](docs/QUALITY.md).

## Direitos autorais

O acesso público não autoriza a cópia. Textos, fotografias e recortes têm titulares diferentes, e o
site credita muitos colaboradores. Este projeto preserva créditos e procedência e só libera a
coleta com autorização registrada. Nada do acervo deve ir para o Git ou ser publicado.

## Próximas etapas

Veja [ROADMAP.md](ROADMAP.md). A próxima é obter a autorização ou um backup do responsável.
