<#
.SYNOPSIS
    Passo 4: lê 16 páginas do site e extrai só dados factuais, para conferência.
.DESCRIPTION
    Uma página por vez, com 3 segundos ou mais de intervalo. Textos e imagens não são gravados.
    O relatório vai para control\reports, no HD externo.
.PARAMETER SemGravar
    Mostra o resultado na tela, sem usar o HD.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\04_executar_piloto.ps1
#>
[CmdletBinding()]
param([switch]$SemGravar)

. (Join-Path $PSScriptRoot '_comum.ps1')
if ($SemGravar) { Assert-Instalado } else { Assert-HdPronto }

Write-Titulo 'Piloto: 16 páginas, cerca de 1 minuto'
$argumentos = @('pilot')
if ($SemGravar) { $argumentos += '--sem-gravar' }
Invoke-Memoria $argumentos
Assert-Sucesso 'O piloto'
Write-Host ''
Write-Sucesso 'Piloto concluído. Próximo passo: scripts\05_inventario.ps1'
