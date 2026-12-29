<#
.SYNOPSIS
    Mostra o andamento do projeto, o espaço em disco e a estimativa. Não acessa o site.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\06_status.ps1
#>
[CmdletBinding()]
param()

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-Instalado
Write-Titulo 'Situação do acervo'
Invoke-Memoria @('status')
Assert-Sucesso 'A consulta'
Invoke-Memoria @('estimate')
Assert-Sucesso 'A estimativa'
