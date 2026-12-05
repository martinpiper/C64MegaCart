#!/bin/bash
# Runs ef3cpld.py with pyftdi from a virtual environment in .venv/ next to it (not in git). It is made at the first
# run, as the user who owns this folder also when it runs as root (PiCartTool --run under sudo), so the files in the
# repository do not belong to root. Arguments go to ef3cpld.py.
here="$(cd "$(dirname "$0")" && pwd)"
venv="$here/.venv"
owner="$(stat -c %U "$here")"
as_owner() {
	if [ "$(id -un)" != "$owner" ] && [ "$(id -u)" = 0 ]; then
		sudo -u "$owner" "$@"
	else
		"$@"
	fi
}
if [ ! -x "$venv/bin/python" ] || ! "$venv/bin/python" -c "import pyftdi" 2>/dev/null; then
	echo "Making the virtual environment with pyftdi in $venv (once, needs the internet)"
	as_owner python3 -m venv "$venv" && as_owner "$venv/bin/pip" install -q pyftdi || {
		echo "Could not install pyftdi: python3-venv missing (sudo apt install python3-venv) or no internet"
		exit 3
	}
fi
exec "$venv/bin/python" -u "$here/ef3cpld.py" "$@"
