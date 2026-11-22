#pragma once
#include <Arduino.h>

// Shared runtime state/actions implemented in main.cpp, used by console.cpp.
const char* deviceMac();          // "AA:BB:CC:DD:EE:FF"
uint32_t    deviceBootCount();
uint64_t    deviceUptimeMs();
uint32_t    heartbeatsSent();
const char* wifiStateName();      // "unconfigured" | "connecting" | "connected"
void        requestWifiRestart(); // apply new SSID/password
void        requestReboot(uint32_t delayMs);
void        applyAntenna();     // route the radio to the antenna chosen in g_settings
