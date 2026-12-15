@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo LEX is not installed yet. Run install.bat first.
  pause
  exit /b 1
)
if not exist ".env" (
  copy ".env.example" ".env" >nul
  notepad ".env"
  echo Save your Groq key, then run run_lex.bat again.
  pause
  exit /b 0
)
call ".venv\Scripts\activate.bat"
python main.py
if errorlevel 1 pause
