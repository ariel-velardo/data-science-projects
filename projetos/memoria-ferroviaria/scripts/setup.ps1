# Mantido por compatibilidade. Use scripts\01_instalar.ps1.
& (Join-Path $PSScriptRoot '01_instalar.ps1') @args
exit $LASTEXITCODE
