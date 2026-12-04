@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "Радар молекул.exe" (
  "Радар молекул.exe" --check-sources
) else (
  set "PY=python"
  python --version >nul 2>nul || set "PY=py"
  call %%PY%% -m molradar check-sources
)
echo.
echo Итог записан в «Документы\Радар молекул\проверка_источников.txt».
pause
