#include "console.h"
#include <Arduino.h>
#include <WiFi.h>
#include <ArduinoJson.h>
#include <stdarg.h>
#include "config.h"
#include "settings.h"
#include "crypto.h"
#include "device.h"
#include "cloud.h"

static char   s_line[1024];
static size_t s_len = 0;
static bool   s_overflow = false;
static SemaphoreHandle_t s_outLock;   // log lines (any task) must not split JSON replies

static void writeLine(const char* prefix, const char* text) {
    xSemaphoreTake(s_outLock, portMAX_DELAY);
    Serial.print(prefix);
    Serial.println(text);
    xSemaphoreGive(s_outLock);
}

void consoleBegin() {
    s_outLock = xSemaphoreCreateMutex();
#if ARDUINO_USB_CDC_ON_BOOT && ARDUINO_USB_MODE
    // Never block when no USB host is attached (the sump controller port is power-only).
    Serial.setTxTimeoutMs(0);
#endif
    Serial.begin(115200);
}

void consoleLog(const char* fmt, ...) {
    char buf[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    writeLine("# ", buf);
}

static void reply(JsonDocument& resp, const JsonDocument& req) {
    if (req["id"].is<int>()) resp["id"] = req["id"].as<int>();
    String out;
    serializeJson(resp, out);
    writeLine("", out.c_str());
}

static void replyError(const JsonDocument& req, const char* err) {
    JsonDocument resp;
    resp["ok"]  = false;
    resp["err"] = err;
    reply(resp, req);
}

static void fillIdentity(JsonDocument& r) {
    r["ok"]  = true;
    r["fw"]  = SUMPMON_FW_NAME;
    r["ver"] = SUMPMON_FW_VERSION;
    r["mac"] = deviceMac();
    r["chip"] = SUMPMON_CHIP;
    r["ant_ctl"] = (bool)HAS_ANTENNA_SWITCH;
}

static void cmdHello(const JsonDocument& req) {
    JsonDocument r;
    fillIdentity(r);
    r["configured"] = settingsConfigured();
    r["ping_fp"]    = fingerprint((const uint8_t*)g_settings.pingUrl.c_str(), g_settings.pingUrl.length());
    reply(r, req);
}

static void cmdGet(const JsonDocument& req) {
    JsonDocument r;
    fillIdentity(r);
    r["ssid"]     = g_settings.ssid;
    r["name"]     = g_settings.name;
    r["int"]      = g_settings.intervalS;
    r["thr"]      = g_settings.thresholdS;
    r["ant"]      = g_settings.antenna;
    r["pass_set"] = g_settings.pass.length() > 0;
    r["pass_fp"]  = fingerprint((const uint8_t*)g_settings.pass.c_str(), g_settings.pass.length());
    r["key_set"]  = g_settings.hasKey;
    r["key_fp"]   = g_settings.hasKey ? fingerprint(g_settings.key, PAIRING_KEY_LEN) : String("");
    r["wifi"]     = wifiStateName();
    r["ip"]       = WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString() : String("");
    r["rssi"]     = WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0;
    r["boot"]     = deviceBootCount();
    r["up"]       = deviceUptimeMs();
    r["sent"]     = heartbeatsSent();
    r["ping_set"] = g_settings.pingUrl.length() > 0;
    r["ping_fp"]  = fingerprint((const uint8_t*)g_settings.pingUrl.c_str(), g_settings.pingUrl.length());
    CloudStatus cs = cloudStatus();
    if (cs.everPinged) {
        r["cloud_ok"]   = cs.lastOk;
        r["cloud_code"] = cs.lastHttpCode;
        r["cloud_age"]  = cs.lastPingAgeS;
    }
    reply(r, req);
}

static bool printableAscii(const char* s) {
    for (; *s; s++) if (*s < 0x20 || *s > 0x7e) return false;
    return true;
}

static void cmdSet(const JsonDocument& req) {
    // Validate everything first; apply only if all fields are good.
    Settings next = g_settings;
    bool wifiChanged = false;

    if (req["ssid"].is<const char*>()) {
        const char* v = req["ssid"];
        size_t n = strlen(v);
        if (n == 0 || n > MAX_SSID_LEN) return replyError(req, "ssid must be 1-32 characters");
        wifiChanged |= next.ssid != v;
        next.ssid = v;
    }
    if (req["pass"].is<const char*>()) {
        const char* v = req["pass"];
        size_t n = strlen(v);
        if (n != 0 && (n < 8 || n > MAX_PASS_LEN)) return replyError(req, "password must be empty (open network) or 8-63 characters");
        wifiChanged |= next.pass != v;
        next.pass = v;
    }
    if (req["name"].is<const char*>()) {
        const char* v = req["name"];
        size_t n = strlen(v);
        if (n == 0 || n > MAX_NAME_LEN || !printableAscii(v)) return replyError(req, "name must be 1-32 printable ASCII characters");
        next.name = v;
    }
    if (!req["int"].isNull()) {
        if (!req["int"].is<int>()) return replyError(req, "int must be an integer");
        int v = req["int"];
        if (v < MIN_INTERVAL_S || v > MAX_INTERVAL_S) return replyError(req, "int out of range (2-300)");
        next.intervalS = (uint16_t)v;
    }
    if (!req["thr"].isNull()) {
        if (!req["thr"].is<int>()) return replyError(req, "thr must be an integer");
        int v = req["thr"];
        if (v < MIN_THRESHOLD_S || v > MAX_THRESHOLD_S) return replyError(req, "thr out of range (10-3600)");
        next.thresholdS = (uint16_t)v;
    }
    if (req["ping"].is<const char*>()) {
        const char* v = req["ping"];
        size_t n = strlen(v);
        if (n > MAX_PING_URL_LEN || (n && strncmp(v, "https://", 8) != 0) || !printableAscii(v))
            return replyError(req, "ping must be empty or an https:// URL up to 200 characters");
        next.pingUrl = v;
    }
    bool antennaChanged = false;
    if (!req["ant"].isNull()) {
        if (!req["ant"].is<int>()) return replyError(req, "ant must be 0 (built-in) or 1 (external)");
        int v = req["ant"];
        if (v != ANTENNA_BUILTIN && v != ANTENNA_EXTERNAL) return replyError(req, "ant must be 0 (built-in) or 1 (external)");
        if (v == ANTENNA_EXTERNAL && !HAS_ANTENNA_SWITCH) return replyError(req, "this board has no antenna switch");
        antennaChanged = next.antenna != v;
        next.antenna = (uint8_t)v;
    }
    if (req["key"].is<const char*>()) {
        if (!fromHex(req["key"], next.key, PAIRING_KEY_LEN)) return replyError(req, "key must be 64 hex characters");
        next.hasKey = true;
    }

    g_settings = next;
    if (!settingsSave()) return replyError(req, "NVS write failed");

    JsonDocument r;
    r["ok"] = true;
    reply(r, req);
    cloudSetUrl(g_settings.pingUrl);
    if (antennaChanged) applyAntenna();
    if (wifiChanged) requestWifiRestart();
}

static void cmdReset(const JsonDocument& req) {
    settingsErase();
    cloudSetUrl("");
    JsonDocument r;
    r["ok"] = true;
    reply(r, req);
    requestWifiRestart();
}

static void cmdReboot(const JsonDocument& req) {
    JsonDocument r;
    r["ok"] = true;
    reply(r, req);
    requestReboot(300);
}

static void handleLine(const char* line) {
    while (*line == ' ' || *line == '\t') line++;
    if (*line == '\0') return;

    JsonDocument req;
    DeserializationError e = deserializeJson(req, line);
    if (e) return replyError(req, "invalid JSON");

    const char* cmd = req["cmd"] | "";
    if      (!strcmp(cmd, "hello"))  cmdHello(req);
    else if (!strcmp(cmd, "get"))    cmdGet(req);
    else if (!strcmp(cmd, "set"))    cmdSet(req);
    else if (!strcmp(cmd, "reset"))  cmdReset(req);
    else if (!strcmp(cmd, "reboot")) cmdReboot(req);
    else                             replyError(req, "unknown cmd");
}

void consolePoll() {
    while (Serial.available() > 0) {
        int c = Serial.read();
        if (c < 0) break;
        if (c == '\r') continue;
        if (c == '\n') {
            if (s_overflow) {
                JsonDocument empty;
                replyError(empty, "line too long");
            } else {
                s_line[s_len] = '\0';
                handleLine(s_line);
            }
            s_len = 0;
            s_overflow = false;
            continue;
        }
        if (s_len < sizeof(s_line) - 1) s_line[s_len++] = (char)c;
        else s_overflow = true;
    }
}
