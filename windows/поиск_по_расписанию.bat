@echo off
chcp 65001 >nul
cd /d "%~dp0.."
rem Запуск планировщиком Windows. Журнал пишет сама программа:
rem «Документы\Радар молекул\журнал_поиска.log» (папка «Документы» находится и при переносе в OneDrive).
set "PY=python"
python --version >nul 2>nul
if errorlevel 1 set "PY=py"
%PY% -m molradar scan --scheduled
