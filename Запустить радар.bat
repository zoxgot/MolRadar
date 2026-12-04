@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem Какой командой запускается Python: python или py
set "PY=python"
python --version >nul 2>nul
if errorlevel 1 set "PY=py"
%PY% --version >nul 2>nul
if errorlevel 1 goto nopython

rem Первый запуск: ставим openpyxl, если его нет
%PY% -c "import openpyxl" >nul 2>nul
if not errorlevel 1 goto run
echo Первый запуск: устанавливаю библиотеку openpyxl, это займёт около минуты...
%PY% -m pip install --user --disable-pip-version-check openpyxl
%PY% -c "import openpyxl" >nul 2>nul
if not errorlevel 1 goto run
echo.
echo Не удалось установить openpyxl. Проверьте интернет и выполните в командной строке:
echo     %PY% -m pip install openpyxl
pause
exit /b 1

:run
%PY% -m molradar.app
if errorlevel 1 (
  echo.
  echo Программа остановилась с ошибкой. Пришлите текст выше разработчику.
  pause
)
exit /b

:nopython
echo Python не найден. Установите Python 3.9 или новее с сайта python.org
echo и при установке отметьте пункт Add python.exe to PATH.
pause
exit /b 1
