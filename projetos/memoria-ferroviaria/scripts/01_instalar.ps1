<#
.SYNOPSIS
    Passo 1: instala o projeto neste computador.
.DESCRIPTION
    Cria a .venv dentro do projeto, instala as versões travadas, cria o .env se ele não existir
    e roda os testes. Não acessa o HD externo nem o site do acervo.
    Pode ser executado de novo: o que já existe é aproveitado.
.PARAMETER SemTestes
    Pula os testes automatizados.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\01_instalar.ps1
#>
[CmdletBinding()]
param([switch]$SemTestes)

. (Join-Path $PSScriptRoot '_comum.ps1')
Assert-Projeto

function Test-PythonAdequado([string]$Caminho) {
    & $Caminho -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
    return ($LASTEXITCODE -eq 0)
}

function Find-Python {
    $candidatos = @()
    foreach ($versao in '311', '312', '313') {
        if ($env:LOCALAPPDATA) {
            $candidatos += Join-Path $env:LOCALAPPDATA "Programs\Python\Python$versao\python.exe"
        }
    }
    foreach ($comando in @(Get-Command python -All -ErrorAction SilentlyContinue)) {
        # O atalho da Microsoft Store não é um Python de verdade.
        if ($comando.Source -and $comando.Source -notlike '*WindowsApps*') { $candidatos += $comando.Source }
    }
    foreach ($candidato in $candidatos) {
        if ((Test-Path $candidato) -and (Test-PythonAdequado $candidato)) { return $candidato }
    }
    return $null
}

Write-Titulo 'Python e ambiente virtual'
if (Test-Path $VenvPython) {
    if (-not (Test-PythonAdequado $VenvPython)) {
        Stop-ComErro ('A pasta .venv existe, mas não funciona (Python antigo ou projeto movido). ' +
            'Renomeie a pasta .venv para .venv_antiga e execute este script de novo.')
    }
    Write-Host 'A .venv já existe e será aproveitada.'
}
else {
    $python = Find-Python
    if (-not $python) {
        Stop-ComErro 'Não encontrei o Python 3.11 ou superior. Instale em https://www.python.org/downloads/ e repita.'
    }
    Write-Host "Criando a .venv com $python"
    & $python -m venv (Join-Path $ProjectRoot '.venv')
    if ($LASTEXITCODE -ne 0) { Stop-ComErro 'Não foi possível criar a .venv.' }
}

Write-Titulo 'Dependências'
# Antivírus como o Kaspersky inspecionam o HTTPS com um certificado próprio, aceito pelo Windows, mas
# desconhecido do pip antigo. O truststore faz o pip usar os certificados do Windows. A verificação
# continua ligada. A variável vale só para este script.
$usoAnterior = $env:PIP_USE_FEATURE
& $VenvPython -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('pip._vendor.truststore') else 1)"
if ($LASTEXITCODE -eq 0) { $env:PIP_USE_FEATURE = 'truststore' }
Push-Location $ProjectRoot
try {
    & $VenvPython -m pip install --disable-pip-version-check --timeout 120 --require-hashes -r requirements-lock.txt
    if ($LASTEXITCODE -ne 0) { Stop-ComErro 'Falha ao baixar as dependências. Confira a internet e repita.' }
    & $VenvPython -m pip install --disable-pip-version-check --timeout 120 --no-deps -e .
    if ($LASTEXITCODE -ne 0) { Stop-ComErro 'Falha ao instalar o projeto na .venv.' }
}
finally {
    $env:PIP_USE_FEATURE = $usoAnterior
    Pop-Location
}
Write-Host 'Dependências instaladas somente dentro da .venv.'

Write-Titulo 'Configuração'
$modelo = Join-Path $ProjectRoot '.env.example'
if (Test-Path $EnvFile) {
    Write-Host 'O arquivo .env já existe e não foi alterado.'
    $chaves = { param($arquivo) Get-Content $arquivo -Encoding UTF8 |
        Where-Object { $_ -match '^[A-Z_]+=' } | ForEach-Object { ($_ -split '=', 2)[0] } }
    $atuais = @(& $chaves $EnvFile)
    $faltando = @(& $chaves $modelo | Where-Object { $atuais -notcontains $_ })
    if ($faltando.Count -gt 0) {
        Write-Aviso "Opções novas que usarão o valor padrão: $($faltando -join ', '). Veja .env.example."
    }
}
else {
    Copy-Item $modelo $EnvFile
    Write-Host 'Arquivo .env criado a partir do modelo.'
    Write-Aviso 'Abra o .env e preencha CONTACT com o seu e-mail antes do passo 4.'
}

if (-not $SemTestes) {
    Write-Titulo 'Testes automáticos (sem HD e sem internet)'
    Push-Location $ProjectRoot
    try { & $VenvPython -m pytest } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { Stop-ComErro 'Algum teste falhou. Guarde a mensagem acima.' }
}

Write-Host ''
Write-Sucesso 'Instalação concluída. Próximo passo: scripts\02_verificar_ambiente.ps1'
