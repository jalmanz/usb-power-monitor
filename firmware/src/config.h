#pragma once

// ---- Protocol constants (must match app/sump_monitor/protocol.py) ----
#define SUMPMON_FW_NAME        "sumpmon"
#define SUMPMON_FW_VERSION     1
#define SUMPMON_PROTO_VERSION  1
#define SUMPMON_UDP_PORT       47268

// ---- Defaults used until the app writes settings ----
#define DEFAULT_DEVICE_NAME    "Sump pump controller"
#define DEFAULT_INTERVAL_S     10
#define DEFAULT_THRESHOLD_S    90

// ---- Limits (validated on "set") ----
#define MIN_INTERVAL_S         2
#define MAX_INTERVAL_S         300
#define MIN_THRESHOLD_S        10
#define MAX_THRESHOLD_S        3600
#define MAX_NAME_LEN           32
#define MAX_SSID_LEN           32
#define MAX_PASS_LEN           63
#define PAIRING_KEY_LEN        32
#define MAX_PING_URL_LEN       200

// ---- Cloud check-in (healthchecks.io-style dead man's switch) ----
#define CLOUD_PING_INTERVAL_MS 60000UL
#define CLOUD_HTTP_TIMEOUT_MS  15000

// ---- WiFi recovery ----
#define WIFI_RETRY_MIN_MS      15000UL
#define WIFI_RETRY_MAX_MS      60000UL
#define WIFI_REBOOT_AFTER_MS   (10UL * 60UL * 1000UL)   // reboot if WiFi down 10 min

// ---- Status LED (XIAO ESP32-S3 user LED, active LOW) ----
#define STATUS_LED_PIN         21
#define STATUS_LED_ON          LOW
#define STATUS_LED_OFF         HIGH
