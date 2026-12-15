@echo off
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel%==0 (
    py -3.11 -c "import sys" >nul 2>&1
    if %errorlevel%==0 (
        py -3.11 -c "import customtkinter, playwright, openpyxl" >nul 2>&1
        if not %errorlevel%==0 (
            echo Installazione dipendenze in corso...
            py -3.11 -m pip install -r requirements.txt
        )
        py -3.11 app.py
        goto :end
    )
)
python -c "import customtkinter, playwright, openpyxl" >nul 2>&1
if not %errorlevel%==0 (
    echo Installazione dipendenze in corso...
    python -m pip install -r requirements.txt
)
python app.py
:end
if not %errorlevel%==0 pause
