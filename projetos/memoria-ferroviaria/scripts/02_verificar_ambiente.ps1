<#
.SYNOPSIS
    Passo 2: verifica Python, dependências, configuração e HD externo. Não altera o acervo.
.DESCRIPTION
    Se o HD já estiver inicializado, um arquivo de teste minúsculo é gravado e removido na pasta
    temporária do projeto para confirmar a permissão de escrita.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\02_verificar_ambiente.ps1
#>
[CmdletBinding()]
param()

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-Instalado
Write-Titulo 'Verificação do ambiente'
Invoke-Memoria @('doctor')

if ($script:Codigo -eq $FaltaInicializar) {
    Write-Host ''
    Write-Sucesso 'Tudo certo até aqui. Próximo passo: scripts\03_inicializar_hd.ps1'
    exit 0
}
if ($script:Codigo -ne 0) {
    Stop-ComErro 'Há um problema na linha marcada como "falha" acima. Corrija e execute de novo.'
}
Write-Host ''
Write-Sucesso 'Ambiente e HD prontos.'
