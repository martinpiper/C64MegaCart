#!/bin/bash
# Starts the PiCartTool GUI on Linux or macOS. The first start creates .venv and installs PySide6, Paramiko and keyring.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
	python3 -m venv .venv
	.venv/bin/pip install -r requirements.txt
fi
# PySide6 brings its own Qt: an LD_LIBRARY_PATH with the Qt of the system (for example /lib/x86_64-linux-gnu/) would load
# that one instead and fail with "undefined symbol ... Qt_6_PRIVATE_API"
exec env -u LD_LIBRARY_PATH .venv/bin/python -m picartgui "$@"
