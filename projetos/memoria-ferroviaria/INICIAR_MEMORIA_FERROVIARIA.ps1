<#
.SYNOPSIS
    Menu da Memória Ferroviária. Abra com dois cliques em INICIAR_MEMORIA_FERROVIARIA.bat.
.DESCRIPTION
    Mostra o andamento e executa as tarefas do dia a dia. A coleta do site real só funciona com
    a autorização registrada no .env; sem ela, as opções 5 a 9 ficam bloqueadas aqui e no programa.
.PARAMETER Opcao
    Executa uma opção e sai, sem mostrar o menu. Serve para atalhos e testes.
.PARAMETER Horas
    Duração usada pelas opções 9 e 10 quando vierem com -Opcao.
#>
[CmdletBinding()]
param(
    [ValidateRange(0, 15)][int]$Opcao = 0,
    [ValidateRange(0, 240)][double]$Horas = 0
)

. (Join-Path $PSScriptRoot 'scripts\_comum.ps1')
Assert-Instalado
$interativo = $Opcao -eq 0
$invariante = [System.Globalization.CultureInfo]::InvariantCulture

# Ctrl+C chega a todos os programas da janela. Durante uma opção, só o Python o atende: ele termina
# o recurso atual e grava tudo; o menu espera e volta.
Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class SinalDoMenu {
    private delegate bool Tratador(uint tipo);
    [DllImport("kernel32.dll")] private static extern bool SetConsoleCtrlHandler(Tratador t, bool incluir);
    private static readonly Tratador ignorar = tipo => tipo == 0;
    public static void Ignorar() { SetConsoleCtrlHandler(ignorar, true); }
    public static void Restaurar() { SetConsoleCtrlHandler(ignorar, false); }
}
'@

function Get-Panorama {
    Push-Location $ProjectRoot
    try {
        $texto = & $VenvPython -m memoria_ferroviaria panorama --json
        if ($LASTEXITCODE -ne 0) { return $null }
        return ($texto | Select-Object -Last 1 | ConvertFrom-Json)
    }
    catch { return $null }
    finally { Pop-Location }
}

function Format-Tamanho($Bytes) {
    if ($null -eq $Bytes) { return '-' }
    if ($Bytes -ge 1TB) { return '{0:N2} TB' -f ($Bytes / 1TB) }
    if ($Bytes -ge 1GB) { return '{0:N1} GB' -f ($Bytes / 1GB) }
    return '{0:N1} MB' -f ($Bytes / 1MB)
}

function Format-Horas($Segundos) {
    if ($null -eq $Segundos) { return 'sem medida ainda' }
    if ($Segundos -lt 3600) { return '{0:N0} min' -f ($Segundos / 60) }
    return '{0:N0} h' -f ($Segundos / 3600)
}

function Format-Parte($Feito, $Total) {
    if (-not $Total) { return '-' }
    # Trunca: "100%" só aparece quando não falta nada.
    $parte = [math]::Floor(1000 * $Feito / $Total) / 10
    return '{0:N1}% ({1:N0} de {2:N0})' -f $parte, $Feito, $Total
}

function Write-Linha([string]$Nome, $Valor, [string]$Cor = 'Gray') {
    Write-Host ('  {0,-24}' -f $Nome) -NoNewline
    Write-Host $Valor -ForegroundColor $Cor
}

function Show-Cabecalho($p) {
    Write-Host ''
    Write-Host '==================== MEMÓRIA FERROVIÁRIA ====================' -ForegroundColor Cyan
    if ($null -eq $p) {
        Write-Aviso '  Não consegui ler o andamento. Use a opção 11 ou scripts\02_verificar_ambiente.ps1.'
        return
    }
    if ($p.hd_conectado) { Write-Linha 'HD externo' "conectado ($($p.pasta))" 'Green' }
    else { Write-Linha 'HD externo' 'NÃO CONECTADO' 'Red' }
    if ($p.mensagem) { Write-Aviso "  $($p.mensagem)" }
    Write-Linha 'Versão' $p.versao
    if ($p.em_execucao) { Write-Linha 'Agora' 'há uma execução em curso; números do último registro' 'Yellow' }
    if ($null -ne $p.preservaveis) {
        Write-Linha 'Espaço livre' (Format-Tamanho $p.bytes_livres)
        $u = $p.ultima_sessao
        if ($u) {
            $quando = ([datetime]$u.inicio).ToLocalTime().ToString('dd/MM/yyyy HH:mm')
            Write-Linha 'Última sessão' "$quando, $($u.comando), $($u.situacao)"
        }
        else { Write-Linha 'Última sessão' 'nenhuma' }
        Write-Linha 'Inventário' (Format-Parte $p.paginas_lidas $p.paginas_total)
        Write-Linha 'Preservação' (Format-Parte $p.preservados $p.preservaveis)
        Write-Linha 'Arquivos armazenados' ('{0:N0} ({1})' -f $p.arquivos, (Format-Tamanho $p.bytes_arquivos))
        Write-Linha 'Recursos pendentes' ('{0:N0}' -f $p.pendentes)
        Write-Linha 'Tempo acumulado' ('{0} em {1} sessões de coleta' -f (Format-Horas $p.segundos_acumulados), $p.sessoes)
        Write-Linha 'Tempo restante' "$(Format-Horas $p.segundos_restantes) (estimativa: $($p.base_do_restante))"
    }
    if ($p.coleta_liberada) { Write-Linha 'Coleta do site' 'LIBERADA' 'Green' }
    else { Write-Linha 'Coleta do site' 'BLOQUEADA: falta registrar a autorização' 'Yellow' }
}

function Show-Opcoes($p) {
    $livre = $null -ne $p -and $p.coleta_liberada
    $itens = @(
        'Consultar progresso geral', 'Verificar espaço no HD', 'Abrir o painel (dashboard)',
        'Executar coleta simulada (não usa a internet)',
        'Coleta autorizada por 1 hora', 'Coleta autorizada por 2 horas',
        'Coleta autorizada por 4 horas', 'Coleta autorizada por 8 horas',
        'Coleta autorizada com duração personalizada', 'Retomar o processamento interrompido',
        'Verificar integridade', 'Criar backup do banco', 'Visualizar erros e pendências',
        'Abrir relatório de prontidão', 'Sair'
    )
    Write-Host ''
    for ($i = 1; $i -le $itens.Count; $i++) {
        $texto = '  {0,2}. {1}' -f $i, $itens[$i - 1]
        if ($i -ge 5 -and $i -le 9 -and -not $livre) { Write-Host "$texto  [BLOQUEADA]" -ForegroundColor DarkGray }
        else { Write-Host $texto }
    }
}

function Read-Horas([string]$Pergunta) {
    if (-not $interativo) { return $Horas }
    $texto = (Read-Host $Pergunta).Trim().Replace(',', '.')
    $valor = 0.0
    if ($texto -and -not [double]::TryParse($texto, 'Float', $invariante, [ref]$valor)) { return -1 }
    return $valor
}

function Start-Coleta($p, [double]$Duracao) {
    # Primeira barreira. A segunda é o próprio programa, que recusa a coleta sem autorização.
    if ($null -eq $p -or -not $p.coleta_liberada) {
        Write-Aviso 'Opção bloqueada: a coleta do site real depende da autorização do responsável por ele.'
        Write-Host 'Quando ela existir, registre-a no .env, como explica docs\SOURCE_AND_RIGHTS.md.'
        $script:Codigo = 2
        return
    }
    if ($Duracao -le 0 -or $Duracao -gt 240) {
        Write-Aviso 'Duração inválida. Use um número de horas, como 1,5.'
        $script:Codigo = 2
        return
    }
    Write-Host 'Para parar antes, tecle Ctrl+C uma vez e espere a mensagem de encerramento.'
    Invoke-Memoria @('collect', '--max-horas', $Duracao.ToString($invariante))
}

function Resume-Processamento($p) {
    $argumentos = @('resume')
    if ($null -ne $p -and $p.coleta_liberada) {
        $duracao = Read-Horas 'Por quantas horas? (Enter: até o fim)'
        if ($duracao -lt 0) { Write-Aviso 'Duração inválida.'; $script:Codigo = 2; return }
        if ($duracao -gt 0) { $argumentos += @('--max-horas', $duracao.ToString($invariante)) }
    }
    Invoke-Memoria $argumentos
    $retomada = $script:Codigo
    $depois = Get-Panorama
    if ($null -ne $depois -and $depois.paginas_a_processar -gt 0) {
        Write-Titulo 'Processando as páginas já preservadas'
        Invoke-Memoria @('process')
    }
    if ($retomada -ne 0) { $script:Codigo = $retomada }
}

function Open-Painel($p) {
    if ($null -eq $p -or -not $p.pasta) { Write-Aviso 'O HD não está disponível.'; $script:Codigo = 1; return }
    $painel = Join-Path $p.pasta 'control\reports\dashboard.html'
    if (-not (Test-Path $painel)) { Invoke-Memoria @('dashboard') }
    if (Test-Path $painel) { Invoke-Item $painel; Write-Sucesso "Painel aberto: $painel" }
}

function Invoke-Opcao([int]$Numero, $p) {
    [SinalDoMenu]::Ignorar()
    try { Invoke-Escolha $Numero $p }
    finally { [SinalDoMenu]::Restaurar() }
}

function Invoke-Escolha([int]$Numero, $p) {
    $script:Codigo = 0
    switch ($Numero) {
        1 { Invoke-Memoria @('panorama') }
        2 { Invoke-Memoria @('espaco') }
        3 { Open-Painel $p }
        4 {
            Invoke-Memoria @('collect', '--dry-run')
            Write-Titulo 'Simulação com um site inventado, só neste computador'
            Invoke-Memoria @('simular')
        }
        5 { Start-Coleta $p 1 }
        6 { Start-Coleta $p 2 }
        7 { Start-Coleta $p 4 }
        8 { Start-Coleta $p 8 }
        9 {
            if ($null -ne $p -and $p.coleta_liberada) { Start-Coleta $p (Read-Horas 'Quantas horas?') }
            else { Start-Coleta $p 0 }
        }
        10 { Resume-Processamento $p }
        11 { Invoke-Memoria @('validate') }
        12 { Invoke-Memoria @('backup-db') }
        13 { Invoke-Memoria @('pendencias') }
        14 {
            Invoke-Memoria @('prontidao')
            if ($interativo -and $null -ne $p -and $p.pasta) {
                $relatorio = Join-Path $p.pasta 'control\reports\prontidao_preservacao.md'
                if (Test-Path $relatorio) { Start-Process notepad.exe -ArgumentList "`"$relatorio`"" }
            }
        }
    }
}

function Write-Resultado {
    switch ($script:Codigo) {
        0 { }
        4 { Write-Aviso 'Sessão pausada, sem erro. Para continuar, use a opção 10.' }
        130 { Write-Aviso 'Interrompido por você. O que já foi gravado está seguro.' }
        default { Write-Aviso "A opção terminou com o código $script:Codigo. Leia a mensagem acima." }
    }
}

if (-not $interativo) {
    if ($Opcao -eq 15) { exit 0 }
    Invoke-Opcao $Opcao (Get-Panorama)
    Write-Resultado
    exit $script:Codigo
}

while ($true) {
    Write-Host 'Lendo o andamento...' -ForegroundColor DarkGray
    $panorama = Get-Panorama
    Show-Cabecalho $panorama
    Show-Opcoes $panorama
    Write-Host ''
    $escolha = (Read-Host 'Digite o número da opção').Trim()
    $numero = 0
    if (-not [int]::TryParse($escolha, [ref]$numero) -or $numero -lt 1 -or $numero -gt 15) {
        Write-Aviso 'Opção desconhecida. Digite um número de 1 a 15.'
        continue
    }
    if ($numero -eq 15) { exit 0 }
    Invoke-Opcao $numero $panorama
    Write-Resultado
    Write-Host ''
    [void](Read-Host 'Tecle Enter para voltar ao menu')
}
