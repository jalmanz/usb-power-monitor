#include "cloud.h"
#include <WiFi.h>
#include <HTTPClient.h>
#include <NetworkClientSecure.h>
#include "config.h"
#include "console.h"
#include "device.h"
#include "root_cas.h"

static SemaphoreHandle_t s_lock;
static String   s_url;
static bool     s_urlChanged = false;
static volatile bool     s_everPinged = false;
static volatile bool     s_lastOk = false;
static volatile int      s_lastCode = 0;
static volatile uint32_t s_lastAttemptMs = 0;

void cloudSetUrl(const String& url) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_url = url;
    s_urlChanged = true;
    xSemaphoreGive(s_lock);
}

CloudStatus cloudStatus() {
    CloudStatus st;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    st.enabled = s_url.length() > 0;
    xSemaphoreGive(s_lock);
    st.everPinged   = s_everPinged;
    st.lastOk       = s_lastOk;
    st.lastHttpCode = s_lastCode;
    st.lastPingAgeS = s_everPinged ? (millis() - s_lastAttemptMs) / 1000 : 0;
    return st;
}

static void pingOnce(const String& url) {
    NetworkClientSecure tls;
    tls.setCACert(CLOUD_ROOT_CAS);
    tls.setTimeout(CLOUD_HTTP_TIMEOUT_MS / 1000);
    HTTPClient http;
    http.setTimeout(CLOUD_HTTP_TIMEOUT_MS);
    http.setConnectTimeout(CLOUD_HTTP_TIMEOUT_MS);
    int code;
    if (!http.begin(tls, url)) {
        code = -100;
    } else {
        // The body shows up in the healthchecks.io event log, handy for diagnosis.
        char body[96];
        snprintf(body, sizeof(body), "uptime_s=%llu rssi=%d boot=%u",
                 (unsigned long long)(deviceUptimeMs() / 1000), WiFi.RSSI(), deviceBootCount());
        http.addHeader("Content-Type", "text/plain");
        code = http.POST((uint8_t*)body, strlen(body));
        http.end();
    }
    bool ok = code >= 200 && code < 300;
    if (ok != s_lastOk || !s_everPinged) {
        consoleLog("Cloud check-in %s (HTTP %d)", ok ? "OK" : "FAILED", code);
    }
    s_lastCode = code;
    s_lastOk = ok;
    s_lastAttemptMs = millis();
    s_everPinged = true;
}

static void cloudTask(void*) {
    uint32_t lastPing = 0;
    bool     pending = true;          // ping promptly after boot / reconnect / URL change
    bool     wasConnected = false;
    for (;;) {
        bool connected = WiFi.status() == WL_CONNECTED;
        if (connected && !wasConnected) pending = true;
        wasConnected = connected;

        xSemaphoreTake(s_lock, portMAX_DELAY);
        String url = s_url;
        if (s_urlChanged) { pending = true; s_urlChanged = false; }
        xSemaphoreGive(s_lock);

        if (connected && url.length() &&
            (pending || millis() - lastPing >= CLOUD_PING_INTERVAL_MS)) {
            pending = false;
            lastPing = millis();
            pingOnce(url);
        }
        vTaskDelay(pdMS_TO_TICKS(500));
    }
}

void cloudBegin() {
    s_lock = xSemaphoreCreateMutex();
    // TLS needs a generous stack; runs separately so heartbeats/serial never wait on HTTPS.
    xTaskCreatePinnedToCore(cloudTask, "cloud", 12288, nullptr, 1, nullptr, 0);
}
