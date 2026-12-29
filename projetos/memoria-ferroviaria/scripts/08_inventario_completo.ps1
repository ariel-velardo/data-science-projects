<#
.SYNOPSIS
    Passo 8: inventário completo, em blocos com pausas. Não baixa o acervo.
.DESCRIPTION
    Lê uma página por vez, com 3 segundos ou mais de intervalo, até terminar. Pode levar várias
    horas. Ctrl+C interrompe com segurança: ao executar de novo, continua do mesmo ponto.
    No fim, abre o painel E:\MemoriaFerroviaria\control\reports\dashboard.html.
.PARAMETER MaxHoras
    Para depois deste número de horas. Sem ele, segue até o fim.
.PARAMETER SemAbrir
    Não abre o painel no navegador.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\08_inventario_completo.ps1 -MaxHoras 4
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 240)][int]$MaxHoras,
    [switch]$SemAbrir
)

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-HdPronto

Write-Titulo 'Inventário completo'
$argumentos = @('inventory', '--continuo')
if ($MaxHoras) { $argumentos += @('--max-horas', "$MaxHoras") }
Invoke-Memoria $argumentos
$resultado = $script:Codigo
if ($resultado -ne 0 -and $resultado -ne 4) { Assert-Sucesso 'O inventário' }

$linha = Get-Content $EnvFile -Encoding UTF8 | Where-Object { $_ -match '^DATA_ROOT=' } | Select-Object -Last 1
if ($linha -and -not $SemAbrir) {
    $painel = Join-Path (($linha -split '=', 2)[1].Trim().Trim('"')) 'control\reports\dashboard.html'
    if (Test-Path $painel) { Invoke-Item $painel }
}
if ($resultado -eq 4) {
    Write-Aviso 'Inventário pausado. Execute este mesmo script para continuar de onde parou.'
    exit 0
}
Write-Sucesso 'Inventário completo.'
