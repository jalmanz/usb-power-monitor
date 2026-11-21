#pragma once

// Line-oriented JSON command console on USB serial.
// Every response is exactly one JSON line. Lines starting with "# " are human-readable logs.
void consoleBegin();
void consolePoll();
void consoleLog(const char* fmt, ...);
