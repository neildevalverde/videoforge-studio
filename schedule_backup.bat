@echo off
title VideoForge Backup Manager
cd /d "%~dp0"

echo ==============================================
echo       VideoForge Studio - Backup Manager
echo ==============================================
echo.
echo [1] Executar Backup Agora (Manual)
echo [2] Agendar Backup Diario no Windows (12:00)
echo [3] Remover Agendamento de Backup
echo [4] Sair
echo.
set /p opt="Escolha uma opcao: "

if "%opt%"=="1" goto RUN_NOW
if "%opt%"=="2" goto SCHEDULE
if "%opt%"=="3" goto REMOVE
if "%opt%"=="4" goto END
goto END

:RUN_NOW
echo.
echo [*] Executando script de backup...
python backup_project.py
echo.
pause
goto END

:SCHEDULE
echo.
echo [*] Registrando tarefa agendada no Windows...
echo [*] A tarefa rodara todos os dias as 12:00.
schtasks /create /tn "VideoForge_AutoBackup" /tr "cmd.exe /c cd /d \"%CD%\" && python backup_project.py" /sc daily /st 12:00 /f
if %errorlevel% equ 0 (
    echo.
    echo [OK] Backup automatico agendado com sucesso no Windows Task Scheduler!
) else (
    echo.
    echo [ERRO] Falha ao agendar. Tente executar este arquivo como Administrador.
)
echo.
pause
goto END

:REMOVE
echo.
echo [*] Removendo tarefa agendada...
schtasks /delete /tn "VideoForge_AutoBackup" /f
if %errorlevel% equ 0 (
    echo.
    echo [OK] Agendamento removido com sucesso!
) else (
    echo.
    echo [ERRO] Falha ao remover ou a tarefa nao existia.
)
echo.
pause
goto END

:END
