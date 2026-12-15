@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Dastyar Moamelat
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 ya 3.12 install nist. Az https://www.python.org/downloads/ nasb konid va Add Python to PATH ra faal konid.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  echo Dar hale amade-sazi mohit Python...
  py -3 -m venv .venv
  if errorlevel 1 goto failed
)
call .venv\Scripts\activate.bat
if not exist .env copy .env.example .env >nul
echo Dar hale nasb pishniazha (baraye ejraye aval momken ast chand daghighe tool bekeshad)...
python -m pip install --upgrade pip
pip install -r requirements.txt
if errorlevel 1 goto failed
start "" http://127.0.0.1:8000
echo.
echo Samane dar hale ejra ast. Baraye khoroj, in panjere ra ببندید.
echo Address: http://127.0.0.1:8000
echo Username: admin
echo Password: Moamelat@1405!
echo.
python -m uvicorn main:app --host 127.0.0.1 --port 8000
pause
:failed
echo Eror dar nasb ya ejra. Matn khata ra bala ببینید.
pause
