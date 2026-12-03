#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wiringPi.h>
#include <atomic>
#include <algorithm>
#include <chrono>
#include <time.h>
#include <string>
#include "Hardware.h"
#include "CartridgePort.h"
#include "CartridgeHardware.h"
#include "ProgrammerHardware.h"
#include <sys/stat.h>
#include <sys/wait.h>
#include <dirent.h>
#include <unistd.h>
#include <signal.h>
#include <functional>
#include <vector>
#include "Help.h"

// The version: the build script gives it, for example "C64MegaCart 0c751e7 + patches 0001-0012 (cartridge 5f0272d)",
// with git describe: -DPICARTTOOL_VERSION="\"$(git describe --always --dirty)\"". Without it only the build time says
// which program it is.
#ifndef PICARTTOOL_VERSION
#define PICARTTOOL_VERSION "(no version given at the build)"
#endif

void PrintVersion(void)
{
	printf("PiCartTool %s, built %s %s\n", PICARTTOOL_VERSION, __DATE__, __TIME__);
}

// --help: the lists of the options from ReadMe.md next to the program (sections "Command line arguments" and
// "Advanced configuration options"), so the help and the ReadMe can not differ
void PrintHelp(const char* program)
{
	PrintVersion();
	printf("\n");
	std::string path;
	char exe[4096];
	ssize_t length = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
	if (length > 0)
	{
		exe[length] = 0;
		path = exe;
	}
	else
	{
		path = program;
	}
	size_t slash = path.find_last_of('/');
	path = (slash == std::string::npos ? std::string(".") : path.substr(0, slash)) + "/ReadMe.md";
	FILE* readMe = fopen(path.c_str(), "r");
#ifdef PICARTTOOL_README
	// A build somewhere else (the simulator) can give the path
	if (!readMe)
	{
		path = PICARTTOOL_README;
		readMe = fopen(path.c_str(), "r");
	}
#endif
	if (!readMe)
	{
		printf("Usage: PiCartTool <options>, executed in order. The options are in ReadMe.md, not found at %s:\n", path.c_str());
		printf("https://github.com/martinpiper/C64MegaCart/blob/main/PiCartTool/ReadMe.md\n");
		return;
	}
	printf("Usage: PiCartTool <options>, executed in order (from %s)\n\n", path.c_str());
	char line[4096];
	bool inside = false;
	while (fgets(line, sizeof(line), readMe))
	{
		if (line[0] == '#')
		{
			inside = strstr(line, "Command line arguments") != NULL || strstr(line, "Advanced configuration options") != NULL;
			if (inside)
			{
				printf("%s", line + strspn(line, "# "));
			}
			continue;
		}
		if (inside)
		{
			printf("%s", line);
		}
	}
	fclose(readMe);
}
