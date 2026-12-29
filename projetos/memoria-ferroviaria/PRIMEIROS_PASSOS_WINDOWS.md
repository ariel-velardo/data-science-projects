# Primeiros passos no Windows

Siga os passos na ordem. Leva cerca de 15 minutos. Nenhum deles baixa o acervo.

## Antes de começar

- Conecte o HD externo **Seagate Portable Drive** e confira se ele aparece como `E:`.
- Tenha o Python 3.11 ou mais novo instalado.
- Fique conectado à internet nos passos 1, 4 e 5.

## Abrir o PowerShell na pasta do projeto

1. No Explorador de Arquivos, abra a pasta do repositório e, dentro dela,
   `projetos\memoria-ferroviaria`.
2. Clique na barra de endereço, digite `powershell` e pressione Enter.

A janela já abre na pasta certa. Se você mudar o projeto de lugar, os scripts encontram o resto
sozinhos.

> Os comandos usam `-ExecutionPolicy Bypass`. Isso vale só para aquele comando: a configuração do
> seu Windows não muda.

## Passo 1: instalar

```powershell
powershell -ExecutionPolicy Bypass -File scripts\01_instalar.ps1
```

**O que faz:** cria um Python separado para o projeto, baixa as bibliotecas e roda os testes. Não
usa o HD.

**Resultado esperado:** `361 passed` e, no fim, `Instalação concluída.` Leva alguns minutos.

**Depois:** abra o arquivo `.env` com `notepad .env` e preencha o seu e-mail em `CONTACT=`. Ele é
enviado ao site, para o responsável saber quem está acessando.

## Passo 2: verificar

```powershell
powershell -ExecutionPolicy Bypass -File scripts\02_verificar_ambiente.ps1
```

**Resultado esperado na primeira vez:** a linha "Identidade registrada" aparece como `falha`. É
normal, porque o HD ainda não foi preparado. O texto final deve ser `Tudo certo até aqui.`

**Se o nome do HD for diferente:** a mensagem mostra o nome que o Windows informa. Confira se é mesmo
o seu HD e copie esse nome para `EXPECTED_VOLUME_LABEL` no `.env`.

## Passo 3: preparar o HD

```powershell
powershell -ExecutionPolicy Bypass -File scripts\03_inicializar_hd.ps1
```

**O que faz:** mostra o disco encontrado e pergunta se é o correto. Confira o nome e o espaço livre,
digite `SIM` e pressione Enter. Só a pasta `E:\MemoriaFerroviaria` é criada.

**Resultado esperado:** `HD pronto.` Qualquer resposta diferente de `SIM` cancela sem criar nada.

## Passo 4: piloto

```powershell
powershell -ExecutionPolicy Bypass -File scripts\04_executar_piloto.ps1
```

**O que faz:** lê 16 páginas, uma a cada 3 segundos, e confere os dados extraídos. Não grava textos
nem fotos.

**Resultado esperado:** 16 linhas começando com `ok` e o endereço do relatório. Linhas amarelas são
pontos para conferir, como "imagem sem legenda associada"; não são erros.

## Passo 5: inventário

```powershell
powershell -ExecutionPolicy Bypass -File scripts\05_inventario.ps1
```

**O que faz:** descobre 20 endereços e mostra a estimativa. Pode ser repetido.

**Resultado esperado:** uma tabela em que quase tudo está `desconhecido`. É o correto com poucos
dados. Para a estimativa ganhar números:

```powershell
# 1. Leia os índices primeiro
powershell -ExecutionPolicy Bypass -File scripts\05_inventario.ps1 -Limite 150
# 2. Depois, páginas sorteadas
powershell -ExecutionPolicy Bypass -File scripts\05_inventario.ps1 -Limite 100 -Sortear
# 3. E tamanhos de imagens sorteadas
powershell -ExecutionPolicy Bypass -File scripts\05_inventario.ps1 -Limite 100 -Sortear -MedirMidias
```

Esses três acessos somam cerca de 20 minutos e 350 visitas ao site. O ideal é fazê-los depois de
falar com o responsável.

## Passo 6: inventário completo

```powershell
powershell -ExecutionPolicy Bypass -File scripts\08_inventario_completo.ps1
```

**O que faz:** lê todas as páginas, uma a cada 3 segundos, e registra endereços, contagens e dados
factuais. Não grava textos nem fotos. Leva várias horas e pode ser interrompido com `Ctrl+C`: o mesmo
comando continua de onde parou. O notebook não suspende sozinho enquanto ele roda, mas fechar a
tampa pode suspender.

**Resultado esperado:** o painel `E:\MemoriaFerroviaria\control\reports\dashboard.html`, atualizado a
cada bloco de 200 acessos.

## No dia a dia: o menu

Dê dois cliques em **`INICIAR_MEMORIA_FERROVIARIA.bat`**, na pasta do projeto. O menu mostra o HD, o
andamento e o tempo restante, e executa as tarefas pelo número. As opções 5 a 9, da coleta, aparecem como
`[BLOQUEADA]` enquanto não houver autorização registrada.

Para parar uma sessão antes da hora, tecle `Ctrl+C` **uma vez** e espere o menu voltar. Para continuar em
outro dia, abra o menu e escolha a opção 10.

## A qualquer momento

| Para | Execute |
|---|---|
| Ver o andamento | `scripts\06_status.ps1` |
| Conferir se os arquivos estão íntegros | `scripts\07_validar_integridade.ps1` |

Use sempre no formato `powershell -ExecutionPolicy Bypass -File scripts\...`.

## Se algo der errado

| Mensagem | O que fazer |
|---|---|
| HD externo não encontrado | Conecte o HD, espere aparecer no Explorador e repita. |
| O HD do projeto está conectado em F: | Mude a letra para E: no Gerenciamento de Disco ou ajuste `DATA_ROOT` no `.env`. |
| Não encontrei o Python 3.11 | Instale pelo site python.org e repita o passo 1. |
| Falha ao baixar as dependências | Confira a internet e repita o passo 1. O que já foi baixado é aproveitado. |
| A pasta .venv existe, mas não funciona | Renomeie `.venv` para `.venv_antiga` e repita o passo 1. |
| Já existe uma execução usando este armazenamento | Feche a outra janela do projeto. |

Para interromper, pressione `Ctrl+C`. Antes de tirar o cabo do HD, use **Remover hardware com
segurança**.

A coleta do acervo **não** faz parte destes passos e está bloqueada até haver autorização. Veja
`docs\SOURCE_AND_RIGHTS.md`.
