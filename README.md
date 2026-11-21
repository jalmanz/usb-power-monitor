# Sump Pump Power Monitor

Get an alert on your computer and by email when your sump pump controller loses power.

A small **Seeed XIAO ESP32-S3** board plugs into the USB port on the sump pump controller. While the
controller has power, the XIAO sends a signed "heartbeat" over your home WiFi every few seconds. A desktop
app on any Mac or Windows PC on the same WiFi network listens for those heartbeats. If they stop for
longer than the outage threshold (90 seconds by default), the app treats it as a power loss. It then
shows a desktop notification, opens a popup, and emails you. You get a second alert when power comes back.

```
 Basement                                         Your computer (same WiFi)
┌───────────────────────────┐   WiFi heartbeat   ┌──────────────────────────────┐
│ Sump pump controller      │   every 10 s       │ Sump Pump Monitor app        │
│   USB port ── XIAO ESP32  │ ─────────────────▶ │  no heartbeat for 90 s?      │
└───────────────────────────┘   (UDP broadcast)  │  → notification, popup, email│
                                                 └──────────────────────────────┘
```

> **Whole-house power outages:** when the power goes out for the whole house, your computer and WiFi
> router go down too, so the desktop app can't alert you. Turn on
> **[Cloud backup alerts](#6-cloud-backup-alerts-recommended)**. They're free, take about 5 minutes to
> set up, and email you even when the house has no power or internet.

## Contents

- [What you need](#what-you-need)
- [Repository layout](#repository-layout)
- [1. Flash the firmware onto the XIAO](#1-flash-the-firmware-onto-the-xiao)
- [2. Install and run the desktop app](#2-install-and-run-the-desktop-app)
- [3. Create a Gmail app password](#3-create-a-gmail-app-password)
- [4. Configure the app and pair the device](#4-configure-the-app-and-pair-the-device)
- [5. Test it](#5-test-it)
- [6. Cloud backup alerts (recommended)](#6-cloud-backup-alerts-recommended)
- [Using the app](#using-the-app)
- [Whole-house power outages (and why you want a UPS)](#whole-house-power-outages-and-why-you-want-a-ups)
- [Troubleshooting](#troubleshooting)
- [How it works (technical)](#how-it-works-technical)

## What you need

- A **Seeed Studio XIAO ESP32-S3**. The plain version and the "Sense" camera version both work.
  - Basements often have weak WiFi. The XIAO has a U.FL connector for its small external antenna, so
    make sure the antenna is attached.
- A **USB-C data cable**. Some cables only charge and carry no data; those won't work for setup.
- A **2.4 GHz WiFi network**. The ESP32 can't join networks that are 5 GHz only. Most home routers
  broadcast both bands under one name, which is fine.
- A **Mac (macOS 12 or newer) or Windows 10/11 PC** that stays on and is on the **same WiFi network**
  as the XIAO. It can use a wired or wireless connection to the same router.
- A **Gmail account** to send alert emails from. You'll create an "app password" for it.
- **Python 3.10 or newer** on that computer (not needed if you use a prebuilt app; see
  [Build a standalone app](#optional-build-a-standalone-double-clickable-app)).

## Repository layout

```
firmware/   PlatformIO project for the XIAO ESP32-S3
app/        Python desktop app (PySide6)
  sump_monitor/      the app
  tests/             unit tests (pytest)
  tools/             fake_device.py (test without hardware), build_standalone.py
  requirements.txt
README.md
```

---

## 1. Flash the firmware onto the XIAO

You only do this once per XIAO.

### Easiest: from the app (no developer tools needed)

The desktop app includes the firmware. Install and open the app first
([step 2](#2-install-and-run-the-desktop-app)), then plug the XIAO into the computer with a USB data
cable:

- **New XIAO, or one running other software:** the app says *"An ESP32 board was connected… install the
  software on it now?"*. Click **Yes**, then **Install**. Everything already on that board is erased.
- **XIAO running an older sump monitor version:** the app offers to **update** it. Its WiFi settings,
  pairing and cloud alert setup are kept.
- **Any time:** click **Install firmware…** in the main window.

It takes about 30 seconds. When it finishes, the app goes straight on to the setup for that device.

If installation fails with "Could not start the installer on the board", unplug the XIAO, **hold the tiny
`B` (BOOT) button** while plugging it back in, release it, and click **Try again**.

### Option A: PlatformIO (macOS or Windows)

1. Install **Visual Studio Code** and its **PlatformIO IDE** extension. Or install just the command-line
   tool with `pip install platformio`.
2. Plug the XIAO into the computer with a USB-C data cable.
3. From a terminal in this repository:

   ```bash
   cd firmware
   pio run -t upload
   ```

   In VS Code, you can instead open the `firmware` folder and click the **→ (Upload)** arrow in the
   blue status bar.

   PlatformIO downloads the ESP32 toolchain on the first build, which takes a few minutes.

4. Optional: run `pio device monitor` to watch it boot. You should see:
   `# sumpmon v1  MAC xx:xx:...  NOT CONFIGURED - connect the desktop app`. Press `Ctrl+C` to exit.
   **Close the monitor before you configure the device from the app.** Only one program can use the
   USB port at a time.

**If the upload fails** with "No serial data received" or "Failed to connect": unplug the XIAO, **hold
the tiny `B` (BOOT) button**, plug it back in, release the button, and run the upload again. After a
BOOT-button upload, unplug and replug the XIAO once so the new firmware starts.

### Option B: browser flasher (no developer tools on the target computer)

Someone with PlatformIO runs `pio run` once. That creates
`firmware/.pio/build/seeed_xiao_esp32s3/firmware.factory.bin`. To flash that file from Chrome or Edge:

1. Open **https://espressif.github.io/esptool-js/**, click **Connect**, and choose the XIAO's port.
2. Set **Flash Address** to `0x0`, choose `firmware.factory.bin`, and click **Program**.
3. When it finishes, unplug and replug the XIAO.

### The XIAO's LED

| LED pattern | Meaning |
|---|---|
| Double blink every 2 s | Not configured yet. Connect it to the app. |
| Slow blink (1 per second) | Configured; connecting to WiFi |
| Short flash every heartbeat | Connected and sending heartbeats |

---

## 2. Install and run the desktop app

Install the app on the computer that will do the monitoring.

### macOS

1. Install Python 3.10 or newer from **https://www.python.org/downloads/**. Homebrew's `python3` also works.
2. Open **Terminal** and run:

   ```bash
   cd path/to/sump-monitor/app
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   .venv/bin/python -m sump_monitor
   ```

3. After that, start the app by double-clicking **`app/run-mac.command`**. If macOS blocks it the first
   time, right-click it, choose **Open**, and confirm.
4. Answer any prompts macOS shows:
   - "Allow Sump Pump Monitor (or Python) to find devices on your local network?" → **Allow**.
     Without this, no heartbeats are received.
   - Keychain access prompts → **Always Allow**. The app keeps your Gmail app password and the pairing
     keys in the macOS Keychain.
   - Notifications: the first alert comes from **Script Editor**. If you don't see banners, open
     **System Settings → Notifications → Script Editor** and allow them. In the standalone `.app` build,
     allow them for Sump Pump Monitor instead.

### Windows

1. Install Python 3.10 or newer from **https://www.python.org/downloads/**. On the installer's first
   screen, **tick "Add python.exe to PATH"**.
2. Open **Command Prompt** and run:

   ```bat
   cd path\to\sump-monitor\app
   py -3 -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   .venv\Scripts\python -m sump_monitor
   ```

3. After that, start the app by double-clicking **`app\run-windows.bat`**. No console window stays open.
4. When **Windows Defender Firewall** asks, allow access on **Private networks**. Your home network has
   to be set to *Private*: **Settings → Network & Internet → (your WiFi/Ethernet) → Network profile type →
   Private**. On a *Public* network profile, Windows blocks the heartbeats.

### Run automatically at login (recommended)

A monitor only works while it's running.

- **macOS:** open **System Settings → General → Login Items** and click **+** under *Open at Login*. Add
  `app/run-mac.command`, or `Sump Pump Monitor.app` if you built it.
- **Windows:** press `Win+R`, type `shell:startup`, and press Enter. In the folder that opens, create a
  shortcut to `app\run-windows.bat`. To start it hidden in the tray, edit the shortcut and add
  ` --minimized` to the end of *Target*.

Closing the window doesn't stop monitoring; the app keeps running in the menu bar (macOS) or system tray
(Windows). To stop monitoring completely, choose **Quit** from that icon's menu.

### Optional: build a standalone, double-clickable app

Build on the same OS you're building for:

```bash
cd app
.venv/bin/pip install -r requirements-dev.txt          # Windows: .venv\Scripts\pip ...
.venv/bin/python tools/build_standalone.py             # Windows: .venv\Scripts\python ...
```

On macOS, add `--install` to also copy the app into `/Applications`. After that, start it from
Launchpad, Spotlight or the Dock like any other app. The app icon is generated by `tools/make_icons.py`; the output
is committed in `app/assets/`.

This produces `app/dist/Sump Pump Monitor.app` on macOS or `app\dist\Sump Pump Monitor\Sump Pump
Monitor.exe` on Windows. Copy it to another computer and it runs without Python. The builds aren't
code-signed:
- **macOS:** right-click the app → **Open** the first time.
- **Windows:** SmartScreen may say "Windows protected your PC". Click **More info → Run anyway**.

---

## 3. Create a Gmail app password

Gmail doesn't accept your normal password from apps like this one. You need a 16-character
**app password**. Consider a separate Gmail account just for alerts.

1. Sign in to the Gmail account that will **send** the alerts.
2. Go to **https://myaccount.google.com/security** and turn on **2-Step Verification**. App passwords
   aren't available until it's on.
3. Go to **https://myaccount.google.com/apppasswords**. You can also search for "App passwords" in your
   Google Account.
4. Type a name such as `Sump Pump Monitor` and click **Create**.
5. Google shows a 16-letter password like `abcd efgh ijkl mnop`. **Copy it now**; you can't view it again.
   The spaces don't matter.
6. If the App passwords page says the setting isn't available, check these:
   - 2-Step Verification is off.
   - It's a work or school (Google Workspace) account whose admin disabled app passwords.
   - Advanced Protection is turned on.

   Use a personal Gmail account instead.

The app sends mail through `smtp.gmail.com` port 587 with STARTTLS. If you change your Google password,
Google revokes all app passwords, so you'll need to create a new one.

---

## 4. Configure the app and pair the device

1. In the app, click **Settings…**:
   - **Send alerts to:** the email address or addresses to notify. Separate several with commas.
   - **Gmail sender address:** the Gmail account from step 3.
   - **Gmail app password:** the 16-letter app password.
   - Leave **Keep this computer awake** checked.
   - Click **Send test email** and confirm it arrives (check spam too). Then click **Save**.
2. **Plug the XIAO into this computer** with the USB data cable. Within a few seconds the app shows
   *"A sump monitor device was connected… Configure it now?"*. Click **Yes**. You can also click
   **Configure device…** at any time.
3. Fill in:
   - **WiFi network (SSID)** and **password:** the network the XIAO will use in the basement. Use the same
     network as this computer.
   - **Device name:** for example `Basement sump pump`. This name appears in alerts.
   - **Heartbeat every:** 10 s is a good default.
   - **Alert after no heartbeat for:** 90 s is the default. It tolerates weak basement WiFi without false
     alarms. A lower value alerts sooner but risks false alarms. A higher value alerts later.
4. Click **Write to device**. The app does the following:
   - Generates a random pairing key.
   - Writes all the settings to the XIAO.
   - Reads them back to confirm they were saved.
   - Saves the pairing; the key goes in the macOS Keychain or Windows Credential Manager.
   - Waits for the XIAO to join WiFi.

   You should see **"✅ Connected to WiFi"** with its signal strength.
5. Unplug the XIAO and **plug it into the sump pump controller's USB port**. Within a few seconds, the
   main window should show it as **✔ OK** with a recent *Last heartbeat* time.

The app remembers the device permanently by its MAC address and recognizes its heartbeats whenever it's
on the network, including after either side restarts. To pair more devices (more pumps, or another
house on the same network), repeat steps 2–5 for each one.

To change a device's name or alert delay later, select it and click **Edit…**. To change its WiFi or
heartbeat interval, plug it into the computer again.

---

## 5. Test it

- **Simulate outage** (top of the window) runs the full alert path without unplugging anything. You
  get an immediate **[TEST] … power/heartbeat lost** alert, then **[TEST] … restored** 15 seconds later.
  Each one produces a desktop notification, a popup, an email, and a log entry. The system must be
  **armed**.
- **Real test:** unplug the XIAO from the controller, or unplug the controller. After the outage
  threshold (90 s by default), you should get the "lost" alerts. Plug it back in and you should get
  "restored", along with how long the outage lasted.

---

## 6. Cloud backup alerts (recommended)

The desktop app can't alert you when the whole house loses power, because the computer, WiFi router and
modem go down too. Cloud backup alerts cover that case using **healthchecks.io**, a free monitoring
service:

- Every minute, the XIAO **checks in** with healthchecks.io over the internet.
- If the check-ins stop for about 3 minutes, healthchecks.io **emails you**. That happens if:
  - the sump pump controller loses power,
  - the whole house loses power, or
  - the home internet goes down.
- When the check-ins resume, it emails you again.
- None of this needs your computer to be on.

Your phone gets these emails even during a blackout, because it uses cellular data. The alert can't tell
a power outage from an internet outage, so it says the device stopped checking in.

**Setup.** In the app, click **Cloud alerts…** and follow the three steps:

1. **Create a free healthchecks.io account.** Click *Open healthchecks.io*, then **Sign Up** at the top
   right. Enter the email address that should receive the alerts, then open the sign-in link they email
   you.
2. **Copy an API key.** On healthchecks.io:
   - Open your project (called *My First Project* unless you renamed it).
   - Click **Settings** at the top.
   - Under **API Access**, click **Create API key**.
   - Copy the **regular** key, not the read-only one.
3. **Paste the key** into the app and click **Connect**. The app checks the key and creates a check for
   each of your devices.

Then **plug each device into the computer by USB once**. The app asks *"Turn on cloud backup alerts for it
now?"*; click **Yes**. Devices you configure after connecting get cloud alerts automatically.

The **Cloud backup** column in the main window shows each device's state:

| Shows | Meaning |
|---|---|
| ✔ Checking in (… ago) | Working |
| Waiting for first check-in | Just set up; the device hasn't checked in yet |
| Plug in by USB to finish setup | The device doesn't have its check-in address yet |
| ⚠ DOWN — alert sent | Check-ins stopped; healthchecks.io has emailed you |
| Paused (disarmed) | You disarmed monitoring, so cloud alerts are paused too |

**Notes:**
- **Disarming** in the app pauses the cloud checks too, and arming resumes them. This needs the computer
  to be on and online at the time you arm or disarm.
- **Other ways to be alerted.** Alerts go to your healthchecks.io account's email address by default. To
  add other methods, open **Integrations** on healthchecks.io. Options include the free
  [ntfy](https://ntfy.sh) push app, Telegram, and Pushover. After adding one, open each
  check on the website and make sure the new integration is turned on for it.
- **Cost and limits.** The free plan allows 20 checks, one per device, which is plenty.
- **Turning it off.** *Cloud alerts… → Turn off cloud backup alerts* deletes the checks the app created.
  The device keeps pinging the deleted address, which does nothing, until you configure it again by USB.
- **Testing.** Unplug the device and wait about 3–4 minutes. You should get the healthchecks.io email,
  in addition to the app's own alert after 90 seconds.

---

## Using the app

**Armed / Disarmed.** Use the big button at the top-left or the tray/menu-bar icon.
- **Armed:** outages are logged and alerted.
- **Disarmed:** nothing is logged or alerted except the arm/disarm change itself. Use this during pump
  maintenance.

If a device is already down when you re-arm, you get a "lost" alert immediately.

**Device table.** For each device the table shows:
- Status: OK, LOST, or waiting for its first heartbeat after the app starts.
- WiFi signal (RSSI). It turns orange below −80 dBm, and the log records a warning if the signal stays
  that weak for 5 minutes.
- Last heartbeat time.
- The ESP32's uptime.

**Alerts.** Both "power/heartbeat lost" and "power/heartbeat restored" produce all of these:
- A desktop notification.
- A popup in the app.
- An email.

The "restored" alert also tells you whether the XIAO rebooted during the outage:
- **Rebooted:** its USB power was cut, so the controller really lost power.
- **Didn't reboot:** it was most likely a WiFi or network dropout.

**Email when the internet is down.** If an email can't be sent, it's queued (saved to disk) and retried
every 30 s to 5 min until it goes through, even if you restart the app. An email sent late says when the
alert actually happened.

**Log.** All events are written to a plain-text log, which the app also displays. The entries cover:
- Armed and disarmed.
- Heartbeat lost, with the ESP32's last known uptime.
- Heartbeat restored, with the outage duration and the ESP32's current uptime.
- Low-RSSI warnings.
- Email sent and email failed.

**Open log folder** opens the folder holding the log and settings:

| | macOS | Windows |
|---|---|---|
| Event log | `~/Library/Application Support/SumpMonitor/events.log` | `%APPDATA%\SumpMonitor\events.log` |
| Settings (no secrets) | `…/SumpMonitor/config.json` | `%APPDATA%\SumpMonitor\config.json` |
| Gmail password, pairing keys | Keychain, service `SumpMonitor` | Credential Manager, `SumpMonitor` |

The app also shows a device that is on the network but unpaired.

---

## Whole-house power outages (and why you want a UPS)

This system detects a loss of power **at the sump pump controller**. Examples:
- A tripped breaker or GFCI outlet.
- A plug pulled loose.
- A failed controller power supply.

**In a whole-house power outage, the desktop app can't alert you unless your computer, WiFi router, and
internet modem stay powered.** **[Cloud backup alerts](#6-cloud-backup-alerts-recommended) solve this for
free with no extra hardware.** Turn them on. Without them, here's what happens:

- The XIAO stops sending heartbeats (expected).
- **But** the computer running the app shuts off, so nothing is watching.
- The router and modem shut off, so no email can be sent. Even a laptop running on battery can't reach
  the internet.

When power returns, everything boots back up. The app restarts if you set it to run at login, and you'll
see that the device came back. You will **not** get a timely "power lost" alert during the outage itself.

**Optional extra: put the computer, the WiFi router, and the internet modem/ONT on a UPS (uninterruptible
power supply).** With cloud backup alerts on, a UPS isn't required. It still helps: the desktop app keeps
running, and with the router and modem on battery, healthchecks.io's "down" alert means the sump
controller itself lost power rather than the internet.

- A basic **600–1000 VA line-interactive UPS** is enough. These cost roughly US$80–150 (APC Back-UPS,
  CyberPower, Eaton, and similar).
  - It will run a modem plus a router for hours.
  - It will run a small desktop or a laptop for 15–60+ minutes.
  - Check the UPS maker's runtime calculator for your equipment.
- Plug the **modem and router into battery-backed outlets**, not the "surge only" ones.
- A **laptop** is a good choice for the monitoring computer because it has its own battery. Set it so it
  **doesn't sleep when the lid is closed** while plugged in, or keep the lid open. Also leave **Keep
  this computer awake** on in Settings.
- Many basement sump pumps are critical during storms, which is also when power fails. A **battery
  backup sump pump** or a water-powered backup pump protects the basement itself. This monitor only
  tells you about the problem.
- Turn on your computer's **"restart automatically after a power failure"** option so it comes back
  unattended:
  - **macOS:** *System Settings → Energy*.
  - **Windows PCs:** the BIOS/UEFI setting *AC Power Recovery*.

  Also set the app to run at login.

With a UPS in place, a whole-house outage produces a "lost" alert within the threshold, sent by email
over the battery-backed router. The power company's own outage alerts are a useful extra layer.

---

## Troubleshooting

| Problem | What to check |
|---|---|
| App never detects the XIAO on USB | Use a data cable, not charge-only. Close any serial monitor (`pio device monitor`, Arduino IDE). Replug. On Windows, check Device Manager → Ports for a *USB Serial Device (COMx)*. |
| "Saved… but has not joined WiFi" | Wrong SSID or password, or a 5 GHz-only network. The XIAO supports 2.4 GHz only. Networks with a captive portal (hotel-style login page) aren't supported. |
| Device stuck "Waiting for first heartbeat" | The computer and XIAO must be on the **same network**. Most **guest networks** and some mesh/"AP isolation" settings block devices from seeing each other; use the main network. On Windows, the network must be *Private* and the firewall must allow the app. On macOS, check *System Settings → Privacy & Security → Local Network*. |
| "Unpaired monitor(s) on the network" | That XIAO's heartbeats are arriving but it was paired with a different computer, or the pairing was removed. Plug it in here and configure it. Each XIAO is paired with one computer at a time: configuring it on another computer gives it a new key, and the old computer stops recognizing it. |
| False "lost" alerts | Weak WiFi: check the WiFi signal column. Move the router or add a mesh node or extender, attach the XIAO's antenna, or raise the alert delay (Edit…). |
| No desktop notifications on macOS | *System Settings → Notifications → Script Editor* (or *Sump Pump Monitor* for the .app). The in-app popup and email still work. |
| "Gmail rejected the login" | Use an **app password**, not your normal password (see step 3). If you changed your Google password, create a new app password. |
| Cloud backup shows "Plug in by USB to finish setup" | Plug that device into this computer and click **Yes** when asked to turn on cloud backup alerts. |
| Cloud backup stays "Waiting for first check-in" | The device can't reach the internet: check the router's internet connection. The device must also run firmware with cloud support; re-flash it if it was flashed before this feature existed. |
| Cloud backup shows "⚠ … rejected the API key" | The key was deleted on healthchecks.io. Click *Cloud alerts… → Turn off*, then connect again with a new key. |
| No email from healthchecks.io | On healthchecks.io, open the check and make sure an email integration is turned on for it. Check your spam folder. |
| "Cannot listen on UDP port 47268" | Another copy of the app (or another program) is using that port. Quit the other copy. |

**Test without hardware:**

```bash
cd app
SUMPMON_PROFILE=test .venv/bin/python tools/fake_device.py --pair     # with the app closed
SUMPMON_PROFILE=test .venv/bin/python -m sump_monitor &               # start the app (test profile)
SUMPMON_PROFILE=test .venv/bin/python tools/fake_device.py            # Ctrl+C = "power loss"
SUMPMON_PROFILE=test .venv/bin/python tools/fake_device.py --reboot   # resume as if power-cycled
```

On Windows, set the profile with `set SUMPMON_PROFILE=test` first, then run the same commands with
`.venv\Scripts\python`.

**After changing the firmware:** run `cd app && .venv/bin/python tools/update_firmware_bundle.py`. It
builds the firmware with PlatformIO and copies the images into `app/sump_monitor/firmware/`, which the
app installs from. Raise `SUMPMON_FW_VERSION` in `firmware/src/config.h` so devices on older versions are
offered the update.

**Unit tests:** `cd app && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest`

---

## How it works (technical)

**Heartbeat.** The firmware sends one UDP datagram to the subnet broadcast address, port **47268**,
every *interval* seconds:

```
{"v":1,"mac":"AA:BB:CC:DD:EE:FF","name":"Basement sump pump","up":123456,"rssi":-67,"boot":12,"seq":345,"int":10,"thr":90}.<hmac>
```

- The `<hmac>` is 64 hex characters: `HMAC-SHA256(pairing_key, <the exact JSON bytes>)`. The pairing key
  is 32 random bytes that the app generates when it configures the device.
- `up` is uptime in milliseconds, from a 64-bit timer, so it doesn't wrap.
- `boot` is a counter kept in flash and incremented on every power-up.
- `seq` counts heartbeats since boot.

The app checks each packet in turn:
1. It drops packets with a bad signature.
2. It requires `(boot, seq)` to be greater than the last value it accepted. That rejects replayed or
   stale packets, and a device reboot can't make the counter go backwards.
3. It saves the last accepted counter to `config.json`.

**Detection.** Each paired device is in one of three states: *waiting*, *OK*, or *LOST*.
- It becomes LOST when no valid heartbeat has arrived for the outage threshold. This also applies to a
  device not seen since the app started.
- The next valid heartbeat restores it.
- A changed `boot` value means the XIAO lost USB power during the outage.

**USB configuration.** The app looks for serial ports with Espressif's USB vendor ID (`0x303A`) and
sends one JSON command per line. Each command gets one JSON response; lines starting with `# ` are logs.

```
> {"cmd":"hello","id":1}
< {"ok":true,"fw":"sumpmon","ver":1,"mac":"AA:BB:…","configured":false,"id":1}
> {"cmd":"set","id":2,"ssid":"…","pass":"…","name":"…","int":10,"thr":90,"key":"<64 hex>"}
< {"ok":true,"id":2}
> {"cmd":"get","id":3}
< {"ok":true,…,"ssid":"…","name":"…","int":10,"thr":90,"pass_fp":"…","key_fp":"…","wifi":"connected","ip":"…","rssi":-60,"id":3}
```

Other commands are `reset`, which erases the settings, and `reboot`. `get` never returns the WiFi
password or the key. It returns `pass_fp` and `key_fp` instead: the first 8 bytes of each one's SHA-256
hash. The app compares those against what it wrote to confirm both were saved.

**Cloud check-in.**
- The app uses the healthchecks.io v3 API with your project's API key, which is stored in the OS
  credential store. It creates one check per device:
  - period 60 s, grace equal to the outage threshold (at least 120 s),
  - all of the project's integrations attached,
  - `manual_resume` turned on, so disarming (which pauses the check) can't be undone by the device's
    pings.
- Over USB, the app writes the check's ping URL to the device's `ping` setting.
- The firmware sends an HTTPS POST to that URL every 60 s from a separate FreeRTOS task, so a slow TLS
  handshake never delays heartbeats.
- The firmware verifies the server certificate against a small built-in set of root CAs
  (Sectigo/USERTrust, which hc-ping.com uses today, plus ISRG/Let's Encrypt).
- `get` reports `ping_fp`, `cloud_ok`, `cloud_code` and `cloud_age` for diagnosis.
- Every 60 s the app re-syncs each check (name, grace, paused/active) and shows its status.

**Firmware resilience.**
- WiFi power-save is off.
- WiFi reconnects automatically, retrying every 15–60 s.
- The XIAO reboots if WiFi has been down for 10 minutes.
- The serial console never blocks when no computer is connected; the controller's USB port only
  supplies power.

**App resilience.**
- Email goes through a persistent retry queue.
- On macOS, App Nap is disabled so that timers aren't throttled while the window is hidden.
- Optionally, the app prevents idle sleep.
- A single-instance lock stops two copies from running.
- Quitting during OS shutdown never blocks on a confirmation dialog.

**Security notes.**
- Heartbeats are authenticated, not encrypted. They reveal only the device name, uptime, and signal
  strength to others on your network.
- The pairing key is stored in the XIAO's flash, so someone with physical access to the XIAO could read
  it.
- Someone on your network can't fake heartbeats without the key, but they could block them, which
  causes a "lost" alert. That's the safe direction for a failure.
