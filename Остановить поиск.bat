@echo off
chcp 65001 >nul
rem Останавливает поиск молекул полностью: задача планировщика Windows, процессы, расписание.
rem Работает и после удаления программы (нужен только этот файл и папка windows рядом, либо
rem просто скопируйте команды из windows\stop_search.ps1 в PowerShell).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\stop_search.ps1"
pause
