<#
.SYNOPSIS
    Passo 5: descobre endereços e tamanhos, em pequenas quantidades. Não baixa o acervo.
.DESCRIPTION
    Pode ser repetido: cada execução continua de onde a anterior parou. Ctrl+C interrompe com
    segurança. Este script nunca inicia a coleta integral.
.PARAMETER Limite
    Quantidade de acessos nesta execução, de 1 a 200. O padrão é 20.
.PARAMETER Sortear
    Sorteia os itens. Use depois de ler os índices, para alimentar a estimativa.
.PARAMETER MedirMidias
    Em vez de ler páginas, mede o tamanho de imagens e documentos já descobertos.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\05_inventario.ps1 -Limite 40 -Sortear
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 200)][int]$Limite = 20,
    [switch]$Sortear,
    [switch]$MedirMidias
)

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-HdPronto

$minutos = [math]::Max(1, [math]::Ceiling($Limite * 3.5 / 60))
Write-Titulo "Inventário: até $Limite acessos, cerca de $minutos minuto(s)"
$argumentos = @('inventory', '--limit', "$Limite")
if ($Sortear) { $argumentos += '--sortear' }
if ($MedirMidias) { $argumentos += '--medir-midias' }
Invoke-Memoria $argumentos
Assert-Sucesso 'O inventário'

Write-Titulo 'Estimativa atual do acervo'
Invoke-Memoria @('estimate')
Assert-Sucesso 'A estimativa'
Write-Host ''
Write-Sucesso 'Inventário concluído.'
