// Sump pump controller power-loss monitor — heartbeat sender
//
// The XIAO is powered from the sump pump controller's USB port. While the controller
// has power, this firmware broadcasts a signed UDP heartbeat on the local WiFi network.
// When the controller loses power, the heartbeats stop and the desktop app alerts.
//
// Heartbeat datagram:   <compact JSON> "." <64 hex chars HMAC-SHA256(key, JSON bytes)>

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ArduinoJson.h>
#include <esp_mac.h>
#include <esp_timer.h>
#include "config.h"
#include "settings.h"
#include "crypto.h"
#include "console.h"
#include "device.h"
#include "cloud.h"

static char     s_mac[18];
static uint32_t s_bootCount = 0;
static uint32_t s_seq = 0;
static uint32_t s_sent = 0;

static bool     s_wifiRestart = false;
static uint32_t s_rebootAt = 0;

static WiFiUDP  s_udp;

// ---------------------------------------------------------------- device.h

const char* deviceMac()        { return s_mac; }
uint32_t    deviceBootCount()  { return s_bootCount; }
uint64_t    deviceUptimeMs()   { return (uint64_t)(esp_timer_get_time() / 1000); }
uint32_t    heartbeatsSent()   { return s_sent; }
void        requestWifiRestart() { s_wifiRestart = true; }
void        requestReboot(uint32_t delayMs) { s_rebootAt = millis() + delayMs; if (!s_rebootAt) s_rebootAt = 1; }

void applyAntenna() {
#if HAS_ANTENNA_SWITCH
    // The board's startup code already powers the RF switch and selects the built-in antenna.
    pinMode(WIFI_ENABLE, OUTPUT);
    digitalWrite(WIFI_ENABLE, LOW);
    pinMode(WIFI_ANT_CONFIG, OUTPUT);
    digitalWrite(WIFI_ANT_CONFIG, g_settings.antenna == ANTENNA_EXTERNAL ? HIGH : LOW);
#endif
}

const char* wifiStateName() {
    if (!settingsConfigured()) return "unconfigured";
    return WiFi.status() == WL_CONNECTED ? "connected" : "connecting";
}

// ---------------------------------------------------------------- WiFi

static uint32_t s_lastAttempt = 0;
static uint32_t s_downSince = 0;
static uint32_t s_retryMs = WIFI_RETRY_MIN_MS;
static bool     s_wasConnected = false;

static void wifiBegin() {
    WiFi.disconnect();
    if (!settingsConfigured()) return;
    consoleLog("WiFi: connecting to \"%s\"", g_settings.ssid.c_str());
    WiFi.begin(g_settings.ssid.c_str(), g_settings.pass.c_str());
    s_lastAttempt = millis();
}

static void wifiService() {
    uint32_t now = millis();

    if (s_wifiRestart) {
        s_wifiRestart = false;
        s_retryMs = WIFI_RETRY_MIN_MS;
        s_downSince = now;
        s_wasConnected = false;
        wifiBegin();
        return;
    }
    if (!settingsConfigured()) return;

    if (WiFi.status() == WL_CONNECTED) {
        if (!s_wasConnected) {
            consoleLog("WiFi: connected, IP %s, RSSI %d dBm", WiFi.localIP().toString().c_str(), WiFi.RSSI());
            s_wasConnected = true;
        }
        s_downSince = 0;
        s_retryMs = WIFI_RETRY_MIN_MS;
        return;
    }

    if (s_wasConnected) {
        consoleLog("WiFi: connection lost");
        s_wasConnected = false;
    }
    if (s_downSince == 0) s_downSince = now;

    // Auto-reconnect usually handles drops; this is the backstop with backoff.
    if (now - s_lastAttempt >= s_retryMs) {
        wifiBegin();
        s_retryMs = min(s_retryMs * 2, WIFI_RETRY_MAX_MS);
    }
    // Last resort: a full reboot clears any stuck radio/driver state.
    if (now - s_downSince >= WIFI_REBOOT_AFTER_MS) {
        consoleLog("WiFi: down for 10 min, rebooting");
        delay(100);
        ESP.restart();
    }
}

// ---------------------------------------------------------------- Heartbeat

static uint32_t s_lastBeat = 0;
static bool     s_beatPending = true;
static uint32_t s_ledFlashUntil = 0;

static void sendHeartbeat() {
    JsonDocument doc;
    doc["v"]    = SUMPMON_PROTO_VERSION;
    doc["mac"]  = s_mac;
    doc["name"] = g_settings.name;
    doc["up"]   = deviceUptimeMs();
    doc["rssi"] = WiFi.RSSI();
    doc["boot"] = s_bootCount;
    doc["seq"]  = s_seq;
    doc["int"]  = g_settings.intervalS;
    doc["thr"]  = g_settings.thresholdS;

    char payload[320];
    size_t n = serializeJson(doc, payload, sizeof(payload));
    if (n == 0 || n >= sizeof(payload)) return;

    uint8_t mac[32];
    hmacSha256(g_settings.key, PAIRING_KEY_LEN, (const uint8_t*)payload, n, mac);
    String sig = toHex(mac, sizeof(mac));

    IPAddress dest = WiFi.broadcastIP();
    if (dest == IPAddress(0, 0, 0, 0)) dest = IPAddress(255, 255, 255, 255);

    if (s_udp.beginPacket(dest, SUMPMON_UDP_PORT)) {
        s_udp.write((const uint8_t*)payload, n);
        s_udp.write((const uint8_t*)".", 1);
        s_udp.write((const uint8_t*)sig.c_str(), sig.length());
        if (s_udp.endPacket()) {
            s_sent++;
            s_ledFlashUntil = millis() + 60;
        }
    }
    s_seq++;
}

static void heartbeatService() {
    if (!settingsConfigured() || WiFi.status() != WL_CONNECTED) {
        s_beatPending = true;            // send one immediately after (re)connecting
        return;
    }
    uint32_t now = millis();
    if (s_beatPending || now - s_lastBeat >= (uint32_t)g_settings.intervalS * 1000UL) {
        s_beatPending = false;
        s_lastBeat = now;
        sendHeartbeat();
    }
}

// ---------------------------------------------------------------- LED
//  unconfigured: double blink every 2 s
//  connecting:   slow 1 Hz blink
//  connected:    short flash on each heartbeat

static void ledService() {
    uint32_t now = millis();
    bool on;
    if (!settingsConfigured()) {
        uint32_t t = now % 2000;
        on = t < 80 || (t >= 200 && t < 280);
    } else if (WiFi.status() != WL_CONNECTED) {
        on = (now % 1000) < 500;
    } else {
        on = (int32_t)(s_ledFlashUntil - now) > 0;
    }
    digitalWrite(STATUS_LED_PIN, on ? STATUS_LED_ON : STATUS_LED_OFF);
}

// ---------------------------------------------------------------- setup/loop

void setup() {
    pinMode(STATUS_LED_PIN, OUTPUT);
    digitalWrite(STATUS_LED_PIN, STATUS_LED_OFF);
    consoleBegin();

    cloudBegin();
    settingsLoad();
    cloudSetUrl(g_settings.pingUrl);
    applyAntenna();
    s_bootCount = settingsBumpBootCount();

    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(s_mac, sizeof(s_mac), "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);

    char host[24];
    snprintf(host, sizeof(host), "sumpmon-%02x%02x%02x", mac[3], mac[4], mac[5]);
    WiFi.setHostname(host);
    WiFi.persistent(false);              // credentials live in our own NVS namespace
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);                // reliability over power; we're on USB power
    WiFi.setAutoReconnect(true);

    consoleLog("sumpmon v%d (%s)  MAC %s  boot #%u  %s", SUMPMON_FW_VERSION, SUMPMON_CHIP, s_mac, s_bootCount,
               settingsConfigured() ? "configured" : "NOT CONFIGURED - connect the desktop app");
    s_downSince = millis();
    wifiBegin();
}

void loop() {
    consolePoll();
    wifiService();
    heartbeatService();
    ledService();

    if (s_rebootAt && (int32_t)(millis() - s_rebootAt) >= 0) {
        Serial.flush();
        ESP.restart();
    }
    delay(5);
}
