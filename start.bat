@echo off
setlocal
cd /d "%~dp0"

rem Run each candidate rather than just looking for it: on Windows, "python" may
rem be a Microsoft Store shortcut that exists but isn't Python.
set "PY="
call :try py -3
call :try python
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*") do call :try "%%~D\python.exe"
for %%R in ("%USERPROFILE%" "%LOCALAPPDATA%" "%ProgramData%") do (
  for %%N in (anaconda3 miniconda3 miniforge3) do call :try "%%~R\%%N\python.exe"
)
if not defined PY goto nopython

%PY% dashboard.py %*
if errorlevel 1 pause
exit /b

:nopython
echo Python 3.8 or later was not found. Install it from https://www.python.org/downloads/
pause
exit /b 1

:try
if defined PY exit /b
%* -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>nul
if not errorlevel 1 set PY=%*
exit /b
