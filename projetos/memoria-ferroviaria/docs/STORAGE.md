# Armazenamento

## Verificações antes de gravar

`StorageManager.open()` roda em todo comando que usa dados e para na primeira falha:

1. A unidade de `DATA_ROOT` existe.
2. O HD registrado não está em outra letra.
3. O destino não é o disco do sistema nem `C:`. Junções são resolvidas antes da comparação.
4. O número de série é o registrado neste computador.
5. O nome do volume é o de `EXPECTED_VOLUME_LABEL`.
6. O marcador `.memoria-ferroviaria.json` existe e foi criado neste volume.
7. O espaço livre é maior que `MIN_FREE_SPACE_GB`.
8. Um arquivo de teste é gravado, lido e removido em `temp`.

Durante a execução, a presença e o número de série são conferidos antes das gravações, no máximo
uma vez por segundo. Um erro de escrita dispara nova conferência, o que separa desconexão, disco
cheio e falta de permissão.

## Identidade do volume

| Arquivo | Onde fica | Função |
|---|---|---|
| `.memoria-ferroviaria.json` | raiz dos dados, no HD | liga a pasta ao volume |
| `.storage-identity.json` | raiz do projeto, no SSD | reconhece o HD mesmo com outra letra |

O critério é o **número de série do volume**, que acompanha o disco em qualquer computador e muda se
ele for formatado. O GUID também é registrado, só para consulta. Uma clonagem setor a setor copia o
número de série e não é detectada.

## Sistema de arquivos

NTFS é o recomendado. exFAT funciona, mas não tem journaling: o risco em uma desconexão é maior. O
`doctor` mostra um aviso. O projeto nunca formata nem altera configurações do disco.

## Estrutura

```text
E:\MemoriaFerroviaria\
    .memoria-ferroviaria.json
    bronze\      html, images, documents, maps, newspapers, warc
    silver\      stations, railways, lines, municipalities, media, pages
    gold\        parquet, sqlite, exports
    control\     inventory, manifests, checkpoints, checksums, reports
    logs\        um arquivo JSONL por dia
    temp\        somente .part, descartados na retomada
    quarantine\  conteúdo inválido, com o motivo em .json
    personal\    seus arquivos; o projeto nunca escreve aqui
```

`bronze\maps` e `bronze\newspapers` estão reservadas. Na coleta não há como separar com segurança
mapa, recorte e fotografia, então as imagens vão para `bronze\images` e a classificação fica nos
metadados, onde pode ser corrigida sem mover o original.

## Gravação

Dados vão para `temp\<uuid>.part`, são sincronizados com `fsync` e renomeados no mesmo volume. O
destino tem sempre o arquivo antigo ou o novo completo. A ordem é arquivo primeiro, banco depois:
uma queda entre os dois deixa um arquivo sem registro, que o `validate` aponta e a próxima coleta
reaproveita.

Nenhuma etapa usa a pasta temporária do Windows. Um teste bloqueia a criação de temporários fora do
HD e percorre coleta, WARC, Silver, Gold e validação. No SSD ficam só `.env` e a identidade do HD.

## SQLite em disco removível

`journal_mode=DELETE`, porque o WAL depende de memória compartilhada e de arquivos auxiliares, e
`synchronous=EXTRA`, que sincroniza também o diretório. É mais lento, o que não pesa com um recurso
a cada 3 segundos. Ao abrir, o banco passa por `quick_check`: se estiver
corrompido, nada é gravado. Não abra `controle.sqlite3` em outro programa durante uma execução.

## Usar em outro computador

Conecte o HD, ajuste `DATA_ROOT` no `.env` e execute `init-storage`. Como o marcador já existe, o
comando só registra a identidade no computador novo.
