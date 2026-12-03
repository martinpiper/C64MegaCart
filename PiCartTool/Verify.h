#pragma once

std::vector<int> VerifySlots(void);

bool LoadVerifyFile(const char* filename, size_t size, std::vector<unsigned char>& image);

void PrintVerifyResult(const char* what, int slot, size_t wrong, size_t first, size_t secondReads);
