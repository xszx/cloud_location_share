@echo off
cd /d "%~dp0app"
echo ============================================================
echo  vivo Find Device - REAL mode
echo  After start, click "Login" at the top right of the page.
echo  Open: http://127.0.0.1:8099/
echo ============================================================
py -3 app.py
pause
