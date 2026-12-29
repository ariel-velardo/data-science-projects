# Preservação em WARC

WARC (ISO 28500) é o formato usado por arquivos da web, como o Internet Archive. Cada registro
guarda a requisição, a resposta com os cabeçalhos, a data, a URL e resumos de integridade.

## Estratégia adotada

| Questão | Decisão |
|---|---|
| Biblioteca | `warcio` 1.8, a referência em Python, com WARC 1.1 |
| Quando | no momento da captura; depois não dá para reconstruir cabeçalhos fielmente |
| Compressão | gzip por registro, o que permite ler um item sem abrir o resto |
| Duplicação | conteúdo repetido vira `revisit`, que só aponta para a primeira captura |
| Reverificação (304) | `revisit` com perfil `server-not-modified`, sem corpo |
| Volumes | `WARC_VOLUME_MB=1000`; ao encher, o volume fecha e recebe SHA-256 |
| Teto | `WARC_MAX_GB=300`; ao atingir, a coleta para antes do próximo acesso |
| Escopo | `WARC_MODE`: `off`, `html` ou `full` |
| Integridade | SHA-256 do bloco e do conteúdo em cada registro |

`fastwarc` foi considerado. É mais rápido na leitura de coleções enormes, o que não faz diferença a
uma requisição a cada 3 segundos, e exige binário compilado.

## Por que manter também os arquivos da Bronze

O mesmo conteúdo fica em dois lugares: aberto em `bronze\images` e dentro do WARC. O custo é de
quase o dobro nas imagens, porque JPEG não comprime; o HTML costuma ocupar um terço. Em troca, os
arquivos abertos servem ao uso diário, e o WARC guarda contexto e uma segunda cópia recuperável com
`warc extrair`. As duas cópias estão no **mesmo HD**: isso não substitui backup.

Se o espaço ficar apertado, `WARC_MODE=html` preserva o contexto das páginas por uma fração do
custo, mas a navegação offline fica sem imagens. Veja o custo antes de decidir, com `estimate`.

## O que cada volume contém

`bronze\warc\memoria-00001-<data>.warc.gz`

- `warcinfo`: programa, User-Agent e referência da autorização.
- `response` e `request`, ligados entre si.
- `revisit`: conteúdo repetido ou sem alteração.
- Redirecionamentos e páginas 404, só com cabeçalhos (`WARC-Truncated`), porque o corpo não é lido.

O projeto pede resposta sem compressão de transporte. Se o servidor comprimir mesmo assim, o corpo é
guardado aberto e o cabeçalho original vira `X-Archive-Orig-Content-Encoding`.

Um backup importado não gera WARC: não houve troca HTTP para registrar.

## Queda durante a gravação

O banco guarda a posição confirmada de cada registro, na mesma transação da versão do arquivo.

- **Sobra no fim do volume:** é uma gravação incompleta. É cortada antes do registro seguinte. Se a sobra
  tiver mais de uma captura, o banco é que está atrasado: a coleta para sem cortar nada
  ([RECOVERY.md](RECOVERY.md)).
- **Volume menor que o confirmado:** o disco perdeu dados. O volume é marcado como `danificado`,
  fica intacto para recuperação, e um novo é aberto. O `validate` avisa.

## Comandos

```powershell
python -m memoria_ferroviaria warc fechar
python -m memoria_ferroviaria warc indexar
python -m memoria_ferroviaria warc conferir
python -m memoria_ferroviaria warc extrair https://www.estacoesferroviarias.com.br/f/francmorato.htm
```

Cada sessão de coleta fecha o próprio volume e refaz o índice ao terminar. `warc conferir` abre todas as
capturas usando só o índice e os volumes, confere os resumos e segue os links das páginas.

## Navegação offline

Com o [pywb](https://pywb.readthedocs.io), sem copiar os volumes. Instale-o em um ambiente separado
do projeto. Depois de `warc indexar`, crie em uma pasta qualquer um `config.yaml`:

```yaml
collections:
  acervo:
    index_paths: E:/MemoriaFerroviaria/control/inventory/acervo.cdxj
    archive_paths: E:/MemoriaFerroviaria/bronze/warc/
```

Execute `wayback -p 8080` nessa pasta e abra `http://localhost:8080/acervo/` seguido da URL. Páginas,
imagens repetidas, redirecionamentos e páginas ausentes foram testados com o pywb em Linux e, em
29/12/2026, no Windows 11 (pywb 2.12, Python 3.11): as 145 capturas do acervo sintético voltaram
idênticas, e os links funcionaram a partir da página inicial. No Windows, cada página demora cerca de 2 s
para abrir.
