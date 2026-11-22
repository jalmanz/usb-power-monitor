#pragma once
#include <Arduino.h>
#include "config.h"

struct Settings {
    String   ssid;
    String   pass;
    String   name;
    String   pingUrl;      // cloud check-in URL (e.g. https://hc-ping.com/<uuid>), empty = off
    uint8_t  antenna;      // ANTENNA_BUILTIN / ANTENNA_EXTERNAL (boards with an antenna switch)
    uint16_t intervalS;
    uint16_t thresholdS;
    uint8_t  key[PAIRING_KEY_LEN];
    bool     hasKey;
};

extern Settings g_settings;

void     settingsLoad();
bool     settingsSave();
void     settingsErase();
uint32_t settingsBumpBootCount();   // increments the persisted boot counter, returns new value
bool     settingsConfigured();      // WiFi SSID + pairing key present
