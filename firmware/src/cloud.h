#pragma once
#include <Arduino.h>

// Cloud check-in ("dead man's switch"): while powered and online, the device pings a URL
// (healthchecks.io) every minute. If the pings stop — sump controller power lost, whole-house
// power outage, or home internet down — the cloud service sends the alert, with no PC involved.
void cloudBegin();                     // start the background task
void cloudSetUrl(const String& url);   // empty = disabled; safe to call from any task

struct CloudStatus {
    bool     enabled;
    bool     everPinged;
    bool     lastOk;
    int      lastHttpCode;   // HTTP status, or negative HTTPClient error
    uint32_t lastPingAgeS;   // seconds since the last attempt
};
CloudStatus cloudStatus();
