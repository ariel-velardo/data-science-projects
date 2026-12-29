@echo off
rem Abre o menu da Memoria Ferroviaria. A politica de execucao muda so nesta janela.
if not "%~1"=="" goto opcao
start "Memoria Ferroviaria" cmd.exe /c "powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0INICIAR_MEMORIA_FERROVIARIA.ps1" || pause"
exit /b 0

:opcao
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0INICIAR_MEMORIA_FERROVIARIA.ps1" %*
exit /b %errorlevel%
