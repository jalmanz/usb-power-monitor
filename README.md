# Wattchdog

Get an email (or a phone notification) when equipment with a USB port loses power, including during a
whole-house power outage. It was built for sump pump controllers, and works with anything whose USB port
is powered when the equipment is on.

A small **Seeed XIAO ESP32-S3 or ESP32-C6** board plugs into the equipment's USB port (for example a
sump pump controller) and connects to your home WiFi. Every minute it **checks in** with
**healthchecks.io**, a free monitoring service, or with [your own alert server](docs/self-hosting.md).
If the check-ins stop, the service emails you, and it emails you again when they resume. Check-ins
stop when:
- the equipment (for example the sump pump controller) loses power,
- the whole house loses power, or
- the home internet goes down.

The **Wattchdog** desktop app is only for **setup, control, and troubleshooting**:
- install the software on the XIAO,
- give it your WiFi details,
- connect the alert service (healthchecks.io or your own server),
- arm and disarm,
- check each device's status.

Your computer does **not** need to stay on for alerts to work.

```
 Basement                                        Internet
┌───────────────────────────┐   check-in    ┌─────────────────┐   no check-in   ┌───────────┐
│ Sump pump controller      │   every 60 s  │ healthchecks.io │   for ~3 min?   │ Your email│
│   USB port ── XIAO ESP32  │ ────────────▶ │  (or your own   │ ──────────────▶ │ / phone   │
└───────────────────────────┘   over WiFi   │   server)       │   DOWN / UP     └───────────┘
            ▲ USB (setup only)              └─────────────────┘
   ┌────────┴────────┐
   │ Wattchdog app   │  install firmware · WiFi setup · connect alerts
   │                 │  arm / disarm · status · test alert
   └─────────────────┘
```

A step-by-step user manual for households (Mac and Windows, from scratch) is in
[`MANUAL.txt`](MANUAL.txt).

## Contents

- [What you need](#what-you-need)
- [1. Install the app](#1-install-the-app)
- [2. Set up alerts (healthchecks.io)](#2-set-up-alerts-healthchecksio)
  - [Using a custom server instead](#using-a-custom-server-instead)
- [3. Add a device](#3-add-a-device)
- [4. Test it](#4-test-it)
- [Using the app](#using-the-app)
- [What causes an alert](#what-causes-an-alert)
- [Power outages and battery backup](#power-outages-and-battery-backup)
- [Troubleshooting](#troubleshooting)
- [For developers](#for-developers)
- [How it works (technical)](#how-it-works-technical)

## What you need

- A **Seeed Studio XIAO ESP32-S3** or **XIAO ESP32-C6**. The app recognises which board you plug in.
  - **ESP32-S3** (plain or "Sense"): attach its small external antenna; basements often have weak WiFi.
  - **ESP32-C6**: has a built-in antenna, plus a U.FL connector for an optional external one. Choose
    which one to use in device setup.
- A **USB-C data cable**. Some cables only charge and carry no data, and those won't work for setup.
- A **2.4 GHz WiFi network** with internet access. The ESP32 can't join 5 GHz-only networks. Most home
  routers broadcast both bands under one name, which is fine.
- A **Mac (macOS 12 or newer) or Windows 10/11 PC** for setup. It doesn't need to stay on afterwards.
- An **email address** for the alerts. You'll create a free healthchecks.io account with it.

## 1. Install the app

### macOS

**Prebuilt app:** copy `Wattchdog.app` into your **Applications** folder. The first time you open
it, macOS may say the developer can't be verified. Right-click the app, choose **Open**, then click
**Open**. You can also build the app yourself; see [For developers](#for-developers).

Answer these prompts when they appear:

- **"Find devices on your local network"**: click **Allow**. The app uses this only for the live status
  column.
- **Keychain**: the app keeps one secret, your healthchecks.io API key, in the macOS keychain. macOS asks
  before letting the app read it. Click **Always Allow**, which asks for your keychain password. That's
  normally the password you use to log in to your Mac. If you don't know it, click **Deny**. Alerts keep
  working either way; the app just can't show alert status or change alert settings until you reconnect
  with **Alerts…**. After you install a new version of the app, macOS asks once more.

### Windows

1. Install Python 3.10 or newer from **https://www.python.org/downloads/**. On the installer's first
   screen, **tick "Add python.exe to PATH"**.
2. In the `sump-monitor\app` folder, double-click **`setup-windows.bat`** (one time, a few minutes).
3. Start the app by double-clicking **`run-windows.bat`**. You can also build a
standalone `.exe`; see [For developers](#for-developers).

## 2. Set up alerts (healthchecks.io)

In the app, click **Set up alerts…** and follow the three steps:

1. **Create a free account.** Click **Open healthchecks.io**, then **Sign Up** at the top right. Enter
   the email address that should receive the alerts, then open the sign-in link they email you.
2. **Copy an API key.** On healthchecks.io:
   - Open your project (called *My First Project* unless you renamed it).
   - Click **Settings** at the top.
   - Under **API Access**, click **Create API key**.
   - Copy the **regular** key, *not* the read-only one.
3. **Paste the key** into the app and click **Connect**. The app checks the key and shows where alerts
   will be sent.

**More people, or phone push notifications.** Alerts go to your account's email address by default.
On healthchecks.io, open **Integrations** to add:
- more email addresses,
- the free [ntfy](https://ntfy.sh) phone app (instant push notifications),
- Telegram, Pushover, and others.

Text messages and phone calls need a paid healthchecks.io plan.

### Using a custom server instead

Wattchdog also works with a self-hosted copy of
[Healthchecks](https://github.com/healthchecks/healthchecks), the open-source software behind
healthchecks.io: your own, or one someone runs for you. In **Alerts…**, choose **A custom server**,
enter its address (for example `https://alerts.example.com`), and paste an API key from that server's
website. The app checks that the device will trust the server's HTTPS certificate.

To run one yourself, see [docs/self-hosting.md](docs/self-hosting.md).

To switch services later, click **Alerts… → Turn off alerts**, connect the other one, then plug each
device in by USB once so it gets its new check-in address.

## 3. Add a device

Plug the XIAO into your computer with the USB data cable. The app takes you through everything:

1. **Install the software.** A new XIAO, or one running other software, gets *"An ESP32 board was
   connected… install the software on it now?"*. Click **Yes**, then **Install**. It takes about
   30 seconds, and anything already on that board is erased.
   - A XIAO with an older power monitor version is offered an **update** instead, which keeps its
     settings.
   - You can always use **Install firmware…** in the main window.
2. **Set it up.** The app asks *"Set it up now?"*. Enter:
   - **WiFi network and password:** the network the XIAO will use in the basement.
   - **Device name**, for example *Basement sump pump*. This name appears in the alerts.
   - **Alert after no check-in for:** 3 minutes is the default, and 2 is the minimum. A shorter delay
     alerts sooner. A longer one avoids alerts from brief WiFi or internet glitches.
   - **Antenna** (XIAO ESP32-C6 only): **Built-in**, or **External** if an antenna is attached to its
     U.FL connector. External with nothing attached leaves almost no WiFi range.

   Click **Save to device**. The app saves the settings, reads them back to check them, creates the
   device's healthchecks.io check, and waits for the XIAO to join WiFi. You should see **"✅ Connected to
   WiFi"** and **"✅ Alerts are set up for this device"**.
3. **Put it in place.** Unplug the XIAO and plug it into the **sump pump controller's USB port**.
   Within a couple of minutes the **Alerts** column should show **✔ Checking in**.

For more devices (more pumps, or other houses), repeat these steps. The free healthchecks.io plan allows
**20** devices.

**If you set up alerts after adding a device:** plug the device into the computer once more. The app
asks *"Turn on alerts for it now?"*; click **Yes**.

### The XIAO's LED

| LED pattern | Meaning |
|---|---|
| Double blink every 2 s | Not set up yet. Plug it into the app. |
| Slow blink (1 per second) | Connecting to WiFi |
| Short flash every 10 s | Connected and running |

## 4. Test it

- **Send test alert** (select a device first) makes healthchecks.io send a real **DOWN** alert straight
  away. An **UP** alert follows within about a minute, at the device's next check-in. This checks that
  the emails or notifications actually reach you. Look in your spam folder the first time.
- **Real test:** unplug the XIAO from the controller and wait. After your alert delay plus up to a
  minute, you get the DOWN email. Plug it back in to get UP.

## Using the app

**Arming and disarming.** Each device has its own **Armed / Disarmed** button in the device list.
Disarming a device pauses its check on healthchecks.io, so no alerts are sent for it; other devices are
unaffected. Use it during maintenance. The big button at the top left arms or disarms **all** devices at
once: green **ALL ARMED**, orange **N OF M DISARMED**, or grey **ALL DISARMED**. Your computer needs
internet access when you switch.

**Device list.** Each device has these columns:

| Column | What it shows |
|---|---|
| **Armed** | Green **Armed** = alerts on, grey **Disarmed** = paused. Click to switch. |
| **Alerts** | The status that matters, refreshed every minute: **✔ Checking in**, **Waiting for first check-in**, **⚠ DOWN — alert sent**, **Paused (disarmed)**, or **Plug in by USB to finish setup** |
| **Seen on this network** | Live heartbeats the device sends every 10 s on your local network. For troubleshooting only: if a device shows here but isn't checking in, the problem is the internet connection, not the device. |
| **WiFi signal** | Orange below −80 dBm. Move the router, add a mesh node or extender, or check the antenna. |
| **Device uptime** | Time since the device last restarted. A low number after an outage means it lost power. |

**Edit…** changes a device's name or alert delay. **Remove device** stops monitoring it and deletes its
healthchecks.io check.

**Activity log.** While the app is open, it records arming and disarming, devices added and removed,
test alerts, and alert status changes it sees (DOWN, and UP again). **Open log folder** shows where the
log is kept. healthchecks.io keeps its own history of every check-in and alert, which you can see by
clicking the check on its website.

## What causes an alert

| What happens | Alert? |
|---|---|
| **Sump pump controller loses power** | ✅ DOWN after your alert delay (3 min by default) plus up to 1 min; UP when power returns |
| **Whole house loses power** | ✅ Same. Your phone gets it over cellular data. |
| **Home internet goes down** | ✅ DOWN. healthchecks.io can't tell this from a power loss. |
| **WiFi router down longer than the alert delay** | ✅ DOWN |
| **Brief WiFi or internet glitch** (shorter than the alert delay) | ❌ Ignored |
| **This computer off, or the app closed** | ❌ Not needed; alerts don't depend on it |
| **Disarmed** | ❌ Paused |
| **Send test alert** | ✅ A real DOWN, then UP within about a minute |

To tell a power outage from an internet outage, look at **Device uptime** in the app afterwards. If the
device restarted around the time of the alert, it lost power. healthchecks.io's event log for the check
shows the uptime too.

## Power outages and battery backup

Alerts work during a whole-house outage without extra hardware. The device stops checking in, and
healthchecks.io's servers notice and email you. You don't need a UPS.

**Optional:** put your **internet modem and WiFi router on a small UPS** (battery backup, about
US$60–100). The internet then stays up during an outage, so a DOWN alert really means the sump pump
controller lost power, not just the internet.

A monitor only tells you about a problem. Sump pumps matter most during storms, which is also when power
fails, so consider a **battery-backup or water-powered backup sump pump** to protect the basement itself.

## Troubleshooting

| Problem | What to check |
|---|---|
| App never detects the XIAO on USB | Use a data cable, not a charge-only one. Close any other program using the device (a serial monitor, the Arduino IDE). Unplug and replug it. On Windows, check Device Manager → Ports for a *USB Serial Device (COMx)*. |
| Firmware install fails: "Could not start the installer on the board" | Unplug the XIAO, hold its tiny **B** (BOOT) button while plugging it back in, release it, then click **Try again**. |
| "Saved… but has not joined WiFi" | Wrong network name or password, or a 5 GHz-only network. Networks with a sign-in web page (hotel-style) aren't supported. |
| Alerts column stays "Waiting for first check-in" | The device has no internet. If **Seen on this network** shows it, your WiFi works but the internet doesn't. If it doesn't show either, the device isn't on WiFi: check the LED. |
| "Plug in by USB to finish setup" | Plug that device into this computer and click **Yes** when asked. |
| Alerts column shows "⚠ … rejected the API key" | The key was deleted on healthchecks.io. Click **Alerts… → Turn off alerts**, then connect again with a new key. |
| Status bar: the API key "could not be read from the keychain" | You clicked Deny on the keychain prompt. Alerts still work. To see their status, click **Alerts…** and reconnect. |
| No alert emails | Check your spam folder. On healthchecks.io, open the check and make sure an email integration is turned on for it. |
| False DOWN alerts | Weak WiFi or a flaky internet connection. Check **WiFi signal**, or raise the alert delay with **Edit…**. |
| "Seen on this network" says "Not seen" but alerts are fine | Harmless. Your computer may be on a different network (for example a guest network), or the firewall is blocking it. On Windows, set the network to *Private*. |

---

## For developers

### Repository layout

```
firmware/   PlatformIO project for the XIAO ESP32-S3 and ESP32-C6
app/        Python desktop app (PySide6)
  sump_monitor/            the app
  sump_monitor/firmware/   firmware images the app installs (built by tools/update_firmware_bundle.py)
  tests/                   unit tests (pytest)
  tools/                   build_standalone.py, update_firmware_bundle.py, make_icons.py,
                           signing.py, fake_device.py
docs/       self-hosting.md: running your own alert server
tools/      git-hooks/pre-commit: blocks commits containing secrets
README.md
```

### Before your first commit

Turn on the pre-commit hook. It scans each commit for keys and passwords with
[gitleaks](https://github.com/gitleaks/gitleaks) (`brew install gitleaks`):

```bash
git config core.hooksPath tools/git-hooks
```

GitHub Actions runs the same scan on every push (`.github/workflows/secret-scan.yml`).

### Run from source

```bash
cd app
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip ...
.venv/bin/python -m sump_monitor                # Windows: .venv\Scripts\python ... (or run-windows.bat)
.venv/bin/python -m pytest                      # tests
```

### Build the standalone app

```bash
.venv/bin/python tools/build_standalone.py            # macOS: dist/Wattchdog.app
.venv/bin/python tools/build_standalone.py --install  # macOS: also copy into /Applications
```

On Windows the build produces `dist\Wattchdog\Wattchdog.exe`.

On macOS the app is signed with a self-signed local identity, created on first build in its own keychain
(`tools/signing.py`). It isn't a Developer ID, so Gatekeeper still needs a right-click → Open the first
time.

### Changing the firmware

Edit `firmware/`, raise `SUMPMON_FW_VERSION` in `firmware/src/config.h`, then run
`.venv/bin/python tools/update_firmware_bundle.py`. That builds the firmware with PlatformIO and copies
the images into the app. Devices on older versions are offered the update when plugged in.

### Flashing without the app

- **PlatformIO:** `cd firmware && pio run -t upload`. If it can't connect, hold the BOOT button while
  plugging the XIAO in.
- **Browser:** use https://espressif.github.io/esptool-js/ in Chrome or Edge. Write
  `firmware/.pio/build/seeed_xiao_esp32s3/firmware.factory.bin` at `0x0`. This erases the device's
  settings.

### Test without hardware

`app/tools/fake_device.py` sends heartbeats like a XIAO. They appear in the "Seen on this network"
column; the fake device has no check, so it never alerts. Use `SUMPMON_PROFILE=test` for both the tool
and the app to keep test data separate from a real installation.

---

## How it works (technical)

**Cloud check-in.**
- The app uses the Healthchecks v3 API (healthchecks.io, or a custom server's `/api/v3`) with your
  project's API key, stored in the OS credential store as a single item. A custom server's address
  is kept in the app's settings file.
- Before connecting to a custom server, the app checks that its HTTPS certificate chains to one of
  the firmware's root CAs (`DEVICE_TRUSTED_ROOTS` in `cloud.py`; a test keeps it in sync with
  `firmware/src/root_cas.h`).
- It creates one check per device:
  - period 60 s,
  - grace = alert delay − 60 s (at least 60 s),
  - all of the project's integrations attached,
  - `manual_resume` on, so disarming (which pauses the check) isn't undone by the device's pings.
- Over USB, the app writes the check's ping URL to the device's `ping` setting.
- The firmware sends an HTTPS POST to that URL every 60 s from its own FreeRTOS task. The POST body
  (uptime, RSSI, boot number) appears in the healthchecks.io event log.
- The firmware verifies the server certificate against a small built-in set of root CAs:
  Sectigo/USERTrust, which hc-ping.com uses today, plus ISRG/Let's Encrypt.
- Every 60 s the app re-syncs each check (name, grace, paused or active) and reads its status.
- **Send test alert** POSTs to `<ping URL>/fail`.

**Local heartbeat (troubleshooting only).**
- Every 10 s the device broadcasts a UDP datagram to its subnet on port **47268**:
  `{"v":1,"mac":…,"name":…,"up":…,"rssi":…,"boot":…,"seq":…,"int":…,"thr":…}.<HMAC-SHA256 hex>`.
- The app displays these but doesn't check the signature or raise alerts from them. The signing key is
  random per setup and isn't kept by the app.

**USB configuration.** One JSON object per line, at 115200 baud. Lines starting with `# ` are logs.

```
> {"cmd":"hello","id":1}
< {"ok":true,"fw":"sumpmon","ver":2,"mac":"AA:BB:…","configured":false,"ping_fp":"…","id":1}
> {"cmd":"set","id":2,"ssid":"…","pass":"…","name":"…","int":10,"thr":180,"key":"<64 hex>","ping":"https://hc-ping.com/<uuid>"}
< {"ok":true,"id":2}
> {"cmd":"get","id":3}
< {"ok":true,…,"pass_fp":"…","key_fp":"…","ping_fp":"…","wifi":"connected","ip":"…","rssi":-60,"cloud_ok":true,"cloud_code":200,"cloud_age":12,"id":3}
```

- Other commands: `reset` erases the settings, and `reboot` restarts the device.
- Secrets are never returned. `get` returns `*_fp` instead: the first 8 bytes of each secret's SHA-256,
  which the app compares against what it wrote.

**Firmware updates keep the settings.**
- The app flashes the bootloader (0x0), partition table (0x8000), boot_app0 (0xE000), and application
  (0x10000) separately with esptool.
- It never writes the NVS partition (0x9000–0xDFFF), which holds the WiFi settings, ping URL, and boot
  counter.
- Boards running other software are fully erased first.

**Firmware resilience.**
- WiFi power-save is off.
- WiFi reconnects automatically, retrying every 15–60 s.
- The device reboots if WiFi has been down for 10 minutes.
- The serial console never blocks when no computer is attached; the controller's USB port only
  supplies power.

**Security notes.**
- Someone with the ping URL could send fake check-ins, which would hide a real outage. It's kept only
  in the device and the app's settings file.
- The API key can only manage that project's checks.
- The WiFi password is stored on the device in flash and is never sent back over USB.
