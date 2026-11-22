#include "settings.h"
#include <Preferences.h>

Settings g_settings;

static const char* NS = "sumpmon";

static void applyDefaults() {
    g_settings.ssid       = "";
    g_settings.pass       = "";
    g_settings.name       = DEFAULT_DEVICE_NAME;
    g_settings.pingUrl    = "";
    g_settings.antenna    = ANTENNA_BUILTIN;
    g_settings.intervalS  = DEFAULT_INTERVAL_S;
    g_settings.thresholdS = DEFAULT_THRESHOLD_S;
    memset(g_settings.key, 0, sizeof(g_settings.key));
    g_settings.hasKey = false;
}

void settingsLoad() {
    applyDefaults();
    Preferences p;
    if (!p.begin(NS, true)) return;   // namespace doesn't exist yet → defaults
    g_settings.ssid       = p.getString("ssid", "");
    g_settings.pass       = p.getString("pass", "");
    g_settings.name       = p.getString("name", DEFAULT_DEVICE_NAME);
    g_settings.pingUrl    = p.getString("ping", "");
    g_settings.antenna    = p.getUChar("ant", ANTENNA_BUILTIN) ? ANTENNA_EXTERNAL : ANTENNA_BUILTIN;
    g_settings.intervalS  = p.getUShort("int", DEFAULT_INTERVAL_S);
    g_settings.thresholdS = p.getUShort("thr", DEFAULT_THRESHOLD_S);
    if (p.getBytesLength("key") == PAIRING_KEY_LEN) {
        p.getBytes("key", g_settings.key, PAIRING_KEY_LEN);
        g_settings.hasKey = true;
    }
    p.end();
}

bool settingsSave() {
    Preferences p;
    if (!p.begin(NS, false)) return false;
    bool ok = true;
    // putString returns bytes written, which is 0 for an empty string (still a success)
    auto putStr = [&](const char* k, const String& v) {
        size_t n = p.putString(k, v);
        return v.length() == 0 || n == v.length();
    };
    ok &= putStr("ssid", g_settings.ssid);
    ok &= putStr("pass", g_settings.pass);
    ok &= putStr("name", g_settings.name);
    ok &= putStr("ping", g_settings.pingUrl);
    ok &= p.putUChar("ant", g_settings.antenna) == 1;
    ok &= p.putUShort("int", g_settings.intervalS) == 2;
    ok &= p.putUShort("thr", g_settings.thresholdS) == 2;
    if (g_settings.hasKey) {
        ok &= p.putBytes("key", g_settings.key, PAIRING_KEY_LEN) == PAIRING_KEY_LEN;
    }
    p.end();
    return ok;
}

void settingsErase() {
    Preferences p;
    if (p.begin(NS, false)) {
        uint32_t boots = p.getUInt("boots", 0);   // keep boot counter monotonic
        p.clear();
        p.putUInt("boots", boots);
        p.end();
    }
    applyDefaults();
}

uint32_t settingsBumpBootCount() {
    Preferences p;
    if (!p.begin(NS, false)) return 0;
    uint32_t boots = p.getUInt("boots", 0) + 1;
    p.putUInt("boots", boots);
    p.end();
    return boots;
}

bool settingsConfigured() {
    return g_settings.ssid.length() > 0 && g_settings.hasKey;
}
