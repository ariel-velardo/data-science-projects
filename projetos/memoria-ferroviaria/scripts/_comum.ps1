# Funções usadas pelos scripts 01 a 07. Não execute este arquivo diretamente.
# Compatível com o Windows PowerShell 5.1, que já vem no Windows 11.

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$EnvFile = Join-Path $ProjectRoot '.env'
$FaltaInicializar = 3   # código do "doctor" quando só falta o init-storage

# Mostra acentos corretamente. Vale só para esta janela.
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

function Write-Titulo([string]$Texto) {
    Write-Host ''
    Write-Host "=== $Texto ===" -ForegroundColor Cyan
}

function Write-Sucesso([string]$Texto) { Write-Host $Texto -ForegroundColor Green }

function Write-Aviso([string]$Texto) { Write-Host $Texto -ForegroundColor Yellow }

# Encerra o script com mensagem e código de erro.
function Stop-ComErro([string]$Texto, [int]$Codigo = 1) {
    Write-Host ''
    Write-Host "ERRO: $Texto" -ForegroundColor Red
    Write-Host 'O script parou aqui. Nada mais foi executado.' -ForegroundColor Red
    exit $Codigo
}

function Assert-Projeto {
    if (-not (Test-Path (Join-Path $ProjectRoot 'pyproject.toml'))) {
        Stop-ComErro "Não encontrei o projeto em $ProjectRoot. Mantenha a pasta scripts dentro dele."
    }
}

# Confere o que os scripts 02 a 07 precisam para funcionar.
function Assert-Instalado {
    Assert-Projeto
    if (-not (Test-Path $VenvPython)) {
        Stop-ComErro 'O ambiente ainda não foi instalado. Execute antes: scripts\01_instalar.ps1'
    }
    if (-not (Test-Path $EnvFile)) {
        Stop-ComErro 'Falta o arquivo .env. Execute antes: scripts\01_instalar.ps1'
    }
}

# Executa um comando do projeto com o Python da .venv. O resultado fica em $script:Codigo.
# A saída não passa por nenhum filtro: com um filtro, a pergunta do init-storage não apareceria.
function Invoke-Memoria([string[]]$Argumentos) {
    Push-Location $ProjectRoot
    try {
        & $VenvPython -m memoria_ferroviaria @Argumentos
        $script:Codigo = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
}

# Exige ambiente, configuração e HD corretos antes de qualquer operação com dados.
function Assert-HdPronto {
    Assert-Instalado
    Write-Titulo 'Conferindo o ambiente e o HD externo'
    Invoke-Memoria @('doctor')
    if ($script:Codigo -eq $FaltaInicializar) {
        Stop-ComErro 'O HD está correto, mas não foi inicializado. Execute: scripts\03_inicializar_hd.ps1'
    }
    if ($script:Codigo -ne 0) {
        Stop-ComErro 'O ambiente ou o HD têm um problema. Leia a linha marcada como "falha" acima.'
    }
}

# Interrompe se o último comando do projeto falhou.
function Assert-Sucesso([string]$Etapa) {
    if ($script:Codigo -eq 130) { Stop-ComErro "$Etapa interrompido por você." 130 }
    if ($script:Codigo -ne 0) { Stop-ComErro "$Etapa terminou com problemas (código $script:Codigo)." $script:Codigo }
}
