#!/bin/bash
# Builds PiCartTool from the C64MegaCart submodule against the programmer simulator (sim/Sim.cpp) instead of wiringPi.
# Runs on the development machine, the cartridges are set with PICARTSIM_SLOTS (see sim/Sim.cpp).
set -e
cd "$(dirname "$0")"
# In the cartridge repository: the submodule with the patches; in the GUI folder of C64MegaCart (PiCartToolGUI/sim/):
# ../../PiCartTool as it is
if [ -d ../C64MegaCart ]; then
	../apply_patches.sh --allow-local-changes > /dev/null
	src=../C64MegaCart/PiCartTool
	version="$(../picarttool_version.sh), simulator"
else
	src=../../PiCartTool
	version="C64MegaCart $(git -C "$src" describe --always --dirty 2>/dev/null || echo unknown), simulator"
fi
# All .cpp files of PiCartTool, a patch can add a file of its own
# The version and the ReadMe.md for --version and --help (the simulator is not next to the ReadMe.md)
g++ -std=c++17 -O2 -Wall -Wno-unused-variable -Wno-unused-but-set-variable -Wno-format \
	-DPICARTTOOL_VERSION="\"$version\"" -DPICARTTOOL_README="\"$(cd "$src" && pwd)/ReadMe.md\"" \
	-I. "$src"/*.cpp \
	Sim.cpp -o PiCartToolSim
echo "Built $(pwd)/PiCartToolSim"
