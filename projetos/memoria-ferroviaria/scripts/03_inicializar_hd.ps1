<#
.SYNOPSIS
    Passo 3: registra o HD externo e cria a pasta do projeto nele.
.DESCRIPTION
    Só cria pastas depois de validar o dispositivo e de você digitar SIM.
    Não formata, não apaga e não toca em outras pastas do HD.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\03_inicializar_hd.ps1
#>
[CmdletBinding()]
param()

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-Instalado
Write-Titulo 'Validando o dispositivo'
Invoke-Memoria @('doctor')

if ($script:Codigo -eq 0) {
    Write-Host ''
    Write-Sucesso 'O HD já está inicializado. Não há nada a fazer.'
    exit 0
}
if ($script:Codigo -ne $FaltaInicializar) {
    Stop-ComErro 'O dispositivo não passou na validação. Nenhuma pasta foi criada.'
}

Write-Titulo 'Inicialização'
Invoke-Memoria @('init-storage')
if ($script:Codigo -eq 1) {
    Write-Aviso 'Inicialização cancelada. Nada foi criado no HD.'
    exit 1
}
Assert-Sucesso 'A inicialização'

Write-Titulo 'Conferência final'
Invoke-Memoria @('doctor')
Assert-Sucesso 'A conferência'
Write-Host ''
Write-Sucesso 'HD pronto. Próximo passo: scripts\04_executar_piloto.ps1'
