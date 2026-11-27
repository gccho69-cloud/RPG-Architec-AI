@echo off
rem Build a single-file Windows executable. Run once on a Windows PC with Python 3.9+.
rem Result: dist\rpg2design.exe (runs on PCs without Python).
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --name rpg2design --collect-data docx rpg2design_app.py
echo.
echo Done: dist\rpg2design.exe   (no arguments = GUI, with arguments = command line)
pause
