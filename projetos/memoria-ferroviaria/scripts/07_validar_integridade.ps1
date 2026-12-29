<#
.SYNOPSIS
    Confere os arquivos preservados, os volumes WARC e os bancos de dados. Não corrige nem apaga.
.DESCRIPTION
    Lê o acervo inteiro. Com muitos dados, pode levar horas; prefira rodar à noite.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\07_validar_integridade.ps1
#>
[CmdletBinding()]
param()

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-Instalado
Write-Titulo 'Validação do acervo'
Invoke-Memoria @('validate')
if ($script:Codigo -eq 1) {
    Stop-ComErro 'Foram encontrados problemas, listados acima. Veja docs\RECOVERY.md antes de agir.'
}
Assert-Sucesso 'A validação'
Write-Host ''
Write-Sucesso 'Nenhum problema de integridade.'
