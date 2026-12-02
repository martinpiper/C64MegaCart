@echo off
rem Starts the PiCartTool GUI on Windows. The first start creates .venv and installs PySide6, Paramiko and keyring.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv
  .venv\Scripts\pip install -r requirements.txt
)
.venv\Scripts\python -m picartgui %*
