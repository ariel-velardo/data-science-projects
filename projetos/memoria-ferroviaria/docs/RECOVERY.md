# Recuperação

Antes de qualquer correção manual, copie `E:\MemoriaFerroviaria\control` para outro lugar.
`simular` ensaia todos os casos desta página com um acervo inventado.

## Interrupção ou desconexão

```powershell
python -m memoria_ferroviaria doctor
python -m memoria_ferroviaria resume
python -m memoria_ferroviaria validate
```

| Momento da queda | Consequência | Como se resolve |
|---|---|---|
| Durante o download | `.part` incompleto | descartado; o recurso volta à fila |
| Entre o arquivo e o banco | arquivo sem registro, sobra no WARC | a sobra é cortada; o recurso é baixado de novo e reconhecido pelo SHA-256 |
| Entre o banco e a leitura dos links | página sem os links dela | relida da Bronze, sem acessar o site |
| Durante a gravação do manifesto | última linha cortada | a linha seguinte começa em outra; `rebuild-db` avisa |
| Durante uma transação | journal pendente | o SQLite desfaz ao abrir |
| Durante `process` | pasta parcial na Silver | refeita na próxima execução |

A conferência é feita no início de cada sessão de coleta e cobre os 300 últimos arquivos. Para conferir
e corrigir todos, use `reconciliar`. Um arquivo ausente ou corrompido é refeito a partir do WARC; sem
WARC, volta para a fila. O corrompido vai para `quarantine\`.

### O que o projeto não garante

`fsync` pede a gravação física, mas alguns gabinetes USB confirmam antes de concluir. Uma queda
nesse instante pode perder os últimos arquivos ou danificar o sistema de arquivos. Use sempre
**Remover hardware com segurança** e mantenha um backup.

## Inventário parado por falhas de extração

Com 5 falhas seguidas, ou 10 nas últimas 50 páginas, o inventário para sozinho: o site pode ter
mudado de estrutura. Rode `qualidade`, veja as falhas e o traceback em `logs\`, corrija o parser e
retome pelo script 08. Falhas isoladas não param o inventário.

## Releitura interrompida

Desligou o computador, faltou energia ou a internet caiu: execute de novo `scripts\09_releitura.ps1`.
Cada página é confirmada no HD antes da seguinte, e só as que faltam são lidas.

## Banco de controle corrompido ou perdido

Há até 5 cópias automáticas em `control\checkpoints` e as suas, feitas com `backup-db`, em
`control\backups`. As de `backups` nunca são apagadas pelo programa.

```powershell
python -m memoria_ferroviaria restore-db <nome-do-arquivo>
```

O comando confere a cópia, pergunta, guarda o banco atual como `controle-substituido-<data>.sqlite3` e
só então ativa a escolhida. Se ela for mais antiga que o acervo, a coleta seguinte para com um aviso, sem
alterar nada. Complete a cópia com o que os arquivos registram:

```powershell
python -m memoria_ferroviaria rebuild-db --dry-run --base <nome-do-arquivo>
python -m memoria_ferroviaria rebuild-db --output novo.sqlite3 --base <nome-do-arquivo>
python -m memoria_ferroviaria restore-db novo.sqlite3
python -m memoria_ferroviaria validate
```

## Reconstruir o banco pelos arquivos

`rebuild-db` monta outro banco a partir do manifesto, da Bronze e do WARC, conferindo o SHA-256 de cada
arquivo. Não acessa o site. `--dry-run` só compara; `--output` grava em `control\backups`, com nome novo.
O banco em uso nunca é alterado.

| Volta só com os arquivos | Depende de `--base` (um backup) |
|---|---|
| URL, tipo, versões, SHA-256, datas e cabeçalhos do que foi coletado | tamanhos medidos no inventário do que ainda não foi coletado |
| Links, fichas e mídias das páginas preservadas | páginas inventariadas a que nenhuma página preservada leva |
| Volumes e registros WARC, com as posições | amostras, classificação das imagens e divergências |
| Páginas inexistentes, redirecionamentos e quarentena vistos na coleta | histórico de execuções e sessões, tentativas e revisitas |
| Silver e Gold, com `process` | páginas inexistentes vistas só no inventário |

As decisões sobre companhias (DH-001 a DH-003) ficam no código. Enquanto não houver coleta, não existe
manifesto: o banco do inventário só se recupera dos backups. Por isso, use sempre `--base` quando houver
uma cópia, e faça `backup-db` com frequência.

## Arquivo corrompido na Bronze

`validate` aponta "SHA-256 não confere". Restaure o arquivo do backup. Para obtê-lo de novo do site,
com a coleta autorizada, use `collect --update`: se o servidor responder que nada mudou (304), o
arquivo não é baixado. Se houver WARC, `warc extrair <URL>` recupera a cópia e confere o SHA-256; copie-a
para o caminho apontado pelo `validate`.

## Volume WARC danificado

Veja [WARC.md](WARC.md). O volume marcado como `danificado` não é apagado. Os arquivos abertos na
Bronze continuam valendo, e novas capturas vão para outro volume.

## Marcador ou identidade com problema

- **`.storage-identity.json` perdido:** execute `init-storage`.
- **`.memoria-ferroviaria.json` perdido, dados intactos:** se a mesma identidade ainda está no
  projeto, copie-a de volta:

  ```powershell
  Copy-Item .storage-identity.json E:\MemoriaFerroviaria\.memoria-ferroviaria.json
  ```

- **HD formatado ou substituído:** restaure o backup no disco novo. Confirme que é o disco certo,
  renomeie os dois arquivos de identidade e, no marcador do HD, troque `serial`, `label` e `guid`
  pelos valores que o `doctor` informar. Essa edição é manual de propósito: é ela que autoriza
  gravar em outro disco.
