@echo off
cd /d "%~dp0"
python -m pip install -q -r requirements.txt pyinstaller
pyinstaller --noconfirm ZapretManager.spec
echo.
echo Done: dist\ZapretManager.exe  (put the zapret folder next to it)
pause
