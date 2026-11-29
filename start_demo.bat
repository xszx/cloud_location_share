@echo off
cd /d "%~dp0app"
echo ============================================================
echo  vivo Find Device - DEMO mode (no vivo server, local mock data)
echo  Mock devices: app\data\mock_devices.json
echo  Open: http://127.0.0.1:8099/
echo ============================================================
py -3 app.py --demo
pause
