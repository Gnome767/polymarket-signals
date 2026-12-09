@echo off
cd /d "%~dp0"
python -m PyInstaller --noconfirm --onefile --windowed --name PolymarketSignals --add-data "%~dp0ui.html;." --distpath . --workpath "%TEMP%\pmsig-build" --specpath "%TEMP%\pmsig-build" app.py
