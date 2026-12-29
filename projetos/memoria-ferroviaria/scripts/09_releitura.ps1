<#
.SYNOPSIS
    Passo 9: relê só as páginas anotadas para nova leitura. Não baixa o acervo.
.DESCRIPTION
    Lê uma página por vez, com 3 segundos ou mais de intervalo e pausas entre blocos. Cada página
    lida é gravada no HD antes da seguinte. Ctrl+C interrompe com segurança; depois de desligar o
    computador ou de ficar sem internet, execute de novo para continuar das páginas que faltam.
.PARAMETER MaxHoras
    Para depois deste número de horas. Sem ele, segue até o fim.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\09_releitura.ps1 -MaxHoras 2
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 240)][int]$MaxHoras
)

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-HdPronto

Write-Titulo 'Releitura das páginas anotadas'
$argumentos = @('reler')
if ($MaxHoras) { $argumentos += @('--max-horas', "$MaxHoras") }
Invoke-Memoria $argumentos
if ($script:Codigo -eq 4) {
    Write-Aviso 'Releitura pausada. Execute este mesmo script para continuar de onde parou.'
    exit 0
}
Assert-Sucesso 'A releitura'
Write-Sucesso 'Releitura concluída.'
