<div align="center">

<img src="assets/logo.png" alt="Battery Plug Guard logo" width="128">

# Battery Plug Guard

**An 80% charge limit for Windows laptops that don't have one,<br>using a TP-Link Tapo smart plug.**

[![License: MIT](https://img.shields.io/badge/license-MIT-8F46DA)](LICENSE)
![Windows 11](https://img.shields.io/badge/Windows-11-8F46DA)
![Python 3](https://img.shields.io/badge/Python-3-8F46DA)
![Tested with Tapo P110](https://img.shields.io/badge/tested_with-Tapo_P110-333333)
[![Tests](https://github.com/deba608/battery-plug-guard/actions/workflows/tests.yml/badge.svg)](https://github.com/deba608/battery-plug-guard/actions/workflows/tests.yml)

[Download](https://github.com/deba608/battery-plug-guard/releases/latest) &nbsp;&nbsp; [Setup guide](#setup-guide) &nbsp;&nbsp; [Daily use](#daily-use) &nbsp;&nbsp; [Settings](#settings) &nbsp;&nbsp; [Troubleshooting](#troubleshooting) &nbsp;&nbsp; [Limitations](#limitations)

</div>

<img src="assets/battery-cycle.svg" alt="The battery runs down to 30% with the plug off, charges to 80% with the plug on, and repeats." width="100%">

## The problem

Lithium-ion batteries age faster when they stay at 100% charge, especially when warm.
A laptop that is plugged in all day spends most of its time in that state.

Many laptops have a BIOS or vendor setting that stops charging at 80%. My Victus by HP
16.1" does not: I checked its BIOS settings and found no charge limit. Windows has no
general setting for it either, and a normal script can only show a reminder to unplug
the charger.

## The solution

If the laptop cannot refuse the power, cut the power at the wall:

```
wall socket -> Tapo plug -> laptop charger -> laptop
```

A small app runs in the tray next to the clock. Once a minute it reads the
battery level from Windows and the plug's state over the local network (or, as a
backup, through [TP-Link's cloud](#use-it-on-a-different-wi-fi)), then decides:

| Battery | Plug | Action |
|---|---|---|
| 80% or above | on | Turn the plug **off**; the laptop runs on battery |
| 30% or below | off | Turn the plug **on**; the laptop charges |
| Anything else | either | Do nothing |

The wide gap between the two levels stops the plug from switching on and off rapidly.
If the connection drops, the app logs the error and tries again on the next check.
If the router gives the plug a new IP address, the app finds it again by its MAC
address.

<img src="assets/app.png" alt="The app's Status page with a Mac-style sidebar, battery gauge, plug state and battery health. Sample data." width="560">

It does not need Home Assistant or a server. This slows battery wear; it does not
restore capacity the battery has already lost.

## What you need

- A Windows 11 laptop (Windows 10 is untested). Python 3 is only needed to run from source
- A Tapo smart plug and a Tapo account. The tested model is the Tapo P110 on
  [Amazon](https://www.amazon.in/Tapo-TP-Link-P110-Monitoring-Controller/dp/B0CH3N4D3X?th=1)
  or [Flipkart](https://www.flipkart.com/topo-tapo-p110-smart-plug/p/itmd73f2f2c44525?pid=SSWHQWBPZUQZHTTB&lid=LSTSSWHQWBPZUQZHTTBGRTK6M&marketplace=FLIPKART)
- 2.4 GHz Wi-Fi for the plug, on the same network as the laptop unless you use the cloud option

Tested with:

| Part | Version |
|---|---|
| Laptop | Victus by HP 16.1", Windows 11, Python 3.14 |
| Plug | Tapo P110, hardware 1.20, firmware 1.4.3 |
| Libraries | python-kasa 0.13.0, plugp100 6.0.2, PySide6 6.12.1 |

Other Tapo and Kasa plugs may work but have not been tested.

## Setup guide

### 1. Connect the plug

1. Put the plug in the wall socket and the laptop charger in the plug.
2. Add the plug in the Tapo app and choose a 2.4 GHz network.
3. Open the plug's **Device Info** in the app and note its **IP address** and
   **MAC address**.

### 2. Install

**The easy way:** download `BatteryPlugGuard.exe` from the
[latest release](https://github.com/deba608/battery-plug-guard/releases/latest) and open
it. You do not need Python. Keep the file somewhere permanent, not in Downloads.

> [!NOTE]
> The `.exe` is not signed, so Windows may show "Windows protected your PC". To check
> your download, compare the result of `Get-FileHash .\BatteryPlugGuard.exe` with the
> SHA-256 on the release page. Then choose **More info**, **Run anyway**. If you prefer
> not to run an unsigned file, use the source version below.

**From source:**

```powershell
git clone https://github.com/deba608/battery-plug-guard.git
cd battery-plug-guard
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item config.example.json config.json
```

### 3. Add your details

If you use the source version, open the app like this:

```powershell
.\.venv\Scripts\pythonw battery_plug_app.py
```

In **Settings**, enter the plug's IP address, MAC address, and your Tapo email and
password. Click **Test connection** to check that the app can reach the plug and sign
in; it only reads the plug's state and never switches it. The MAC address is needed for the
[cloud backup](#use-it-on-a-different-wi-fi). Then save. **Test mode** starts
switched on, so the app does not switch the plug yet.

> [!NOTE]
> Your Tapo password is encrypted with Windows DPAPI before it is saved in `config.json`,
> so only your Windows account on this laptop can read it. Git ignores this file; still
> do not share or commit it. A plain-text password in an older `config.json` is encrypted
> the next time you save Settings.

### 4. Test the plug (source version only)

These commands switch the plug for real, even in test mode:

```powershell
.\.venv\Scripts\python battery_plug_guard.py --off
.\.venv\Scripts\python battery_plug_guard.py --status
.\.venv\Scripts\python battery_plug_guard.py --on
```

After `--off`, the status should show `ac=False`. If it does not, the charger is not
running through this plug.

### 5. Go live

In **Settings**, turn off **Test mode** and save. If the battery is already at 80% or
above, the plug turns off straight away.

To start it at every login:

- **With the `.exe`:** turn on **Start in the tray when I sign in to Windows** in Settings
  and save.
- **From source:** right-click the tray icon, choose **Quit**, then run the commands
  below. They also add a Desktop shortcut.

```powershell
powershell -ExecutionPolicy Bypass -File .\install_task.ps1
Start-ScheduledTask -TaskName BatteryPlugGuard
```

### 6. Watch the first cycle

Check that the plug turns on by itself when the battery reaches 30%. If it does not,
turn it on in the Tapo app and see [Troubleshooting](#troubleshooting).

## Daily use

The tray icon is a small battery with the percentage inside. Green means charging, white
(or black on a light taskbar) means running on battery, grey means paused, and red means
the battery is low. A red **!** means the plug is not responding. The icon animates when
charging starts, stops and while it continues; turning off **Animation effects** in
Windows stops this. Windows may
hide new icons behind the **^** arrow; drag it next to the clock to keep it visible.

Click the icon for a quick panel with the battery level, a charge limit switch and the
charging buttons. Double-click it to open the window, or right-click it for these actions:

| Action | What it does |
|---|---|
| Turn charger on / off | Charges to 80% now, or stops charging until the battery reaches 30% |
| Charge to 100% once | For travel; the normal limit returns afterwards |
| Pause limit | Keeps the charger on until you resume |
| Quit | Turns the plug on and stops the app |

The window has a Mac-style look that follows the Windows light or dark setting. The red button
hides it to the tray, yellow minimises and green maximises. The sidebar has six pages
(Ctrl+Tab moves between them, Ctrl+1 to Ctrl+6 open one directly). Ctrl+, opens Settings,
Ctrl+W hides the window, Ctrl+M minimises it and Ctrl+Q quits. Animations and the wallpaper
tint switch off with the Windows **Animation effects** and **Transparency effects** settings.

The pages are:

- **Status**: an iOS-style battery gauge with the percentage inside, plug state and battery health
- **Power**: the charger's power use now, with units and cost for today and this month
- **Health**: battery health over time and an estimated cycle count
- **Report**: the full daily report, with verdicts, today and the last 7 days
- **Activity**: every switch, connection problem and change you made
- **Settings**: limits, sleep protection, games, electricity rate and plug details

The battery gauge fills in white during normal use (black in light mode), green while
charging, red if the plug is not responding or the battery is at 20% or below, and grey
when the limit is paused. The small ticks underneath mark the start and stop limits.
Use **Refresh** next to **Last check** to re-read the laptop battery and check the smart
plug link immediately instead of waiting for the next minute.

The app notifies you if the plug stops responding, or if the battery is at the lower
limit and not charging, and plays a sound so the alert is not missed when Windows Focus
Assist hides notifications. You can turn the sound off, or ask for a notification each
time the plug switches, in **Settings**. It saves one battery health reading a day to
`battery-health.csv`, a daily charging summary to `daily-health.csv`, and a readable
report to `health-report.md`.

The `.exe` keeps its settings and logs in `%LOCALAPPDATA%\Battery Plug Guard`. To remove
it, turn off the sign-in option, quit the app, then delete the `.exe` and that folder.

If you move the source folder, quit the app first, then run `install_task.ps1` again from the
new location. To stop the app from starting at login, run
`Unregister-ScheduledTask -TaskName BatteryPlugGuard`.

### Gaming mode

In **Settings**, choose **Add game…** and pick the game's `.exe` file. While it runs,
the charger stays on and the limit is ignored, so the battery can reach 100%. The limit
returns about two minutes after you close the game. Pick the game itself, not its
launcher. The app only looks at the names of running programs.

### Use it on a different Wi-Fi

The app tries the local network first. If the plug is not there, it uses TP-Link's cloud as a
backup. This is on by default once the plug's MAC address is set; to turn it off, untick
**Use the TP-Link cloud when the plug isn't on this Wi-Fi** in **Settings**. While on the
cloud, it looks for the plug on the local network every five minutes and goes back to it.

- It signs in to TP-Link's servers with your Tapo email and password.
- It needs internet for both the laptop and the plug.
- Power readings are not available through the cloud.
- Accounts with two-step verification are not supported yet.
- It uses the unofficial API behind the Tapo app, so TP-Link can break it at any time.

### Power use and cost

The plug measures the power itself, so this works on plugs with energy monitoring, such
as the P110. Enter your electricity rate and currency symbol in **Settings** to see the
cost.

### Battery health

<img src="assets/health.png" alt="The Health page with a line chart of battery health. Sample data." width="560">

The chart above uses sample data. Yours starts after two days of readings. Windows
estimates health, so single readings can move by several percent; watch the trend over
months. The cycle count is also an estimate, counted from when the app first ran. Use
**Reset cycle count** after replacing the battery to start counting again.

### Daily report

The **Health** page shows a short daily report with two verdicts. **View daily report** opens
the **Report** page inside the app, with the details for today (or the last recorded day)
and the last 7 days. The same text is saved as `health-report.md`:

- **Routine** — whether the charge band is being followed: time inside the band, time
  above the limit outside gaming mode, paused limit or one-time full charge, charging
  time, plug switches, errors and cloud fallback. It needs at least 12 hours of recorded
  coverage in the week to judge. This verdict is available right away.
- **Battery effect** — whether the estimated capacity is changing. It compares the
  latest 7-day median with your starting baseline, smoothing noisy single-day readings.
  It says **too early to tell** until about 28 days of readings, then reports stable,
  improving, declining slowly, or **check reading** if a single day jumps by 3 points or
  the 7-day median drops 2 points against 30 days ago (5 points against 90 days ago).
  A check reading is a prompt to calibrate the battery and compare another tool, not a
  diagnosis.

Gaming mode, a paused limit and a one-time full charge are reported separately and do
not count as routine failures. App sleep/off gaps are not counted as coverage. The
report tracks observations over time; battery age, heat and load also affect health, so
it cannot prove that the 30–80% routine caused a particular change. Use the 7-day median
and look at the trend over months rather than one day.

### Without the window

`battery_plug_guard.py` applies the same limits from a terminal, without the app's
other features. Only one of the two can run at a time.

| Option | What it does |
|---|---|
| none | Run continuously |
| `--status` | Show the battery level and the last saved plug state |
| `--once` | Check once and exit |
| `--on` / `--off` | Switch the plug now |
| `--live` / `--dry-run` | Override test mode for one run |

## Settings

Most of these are on the app's **Settings** page. The rest are in `config.json`; restart
the app after editing that file.

| Setting | Default | Meaning |
|---|---|---|
| `host` | none | The plug's IP address |
| `mac` | empty | The plug's MAC address. Leave empty to use only `host` |
| `cloud` | true | Use TP-Link's cloud when the plug is not on the local network. Needs `mac` |
| `off_at` | 80 | Turn the plug off at or above this battery level |
| `on_at` | 30 | Turn the plug on at or below this battery level |
| `interval_seconds` | 60 | Time between checks (minimum 15) |
| `settle_seconds` | 20 | Wait after switching the plug (terminal version only) |
| `protect_below` | 50 | Turn the plug on before sleep or shutdown below this level; 0 turns this off |
| `keep_limit_sleep` | false | Keep the charge limit during sleep or shutdown: leave the plug off unless the battery is at or below `on_at` |
| `apps` (in `gaming`) | empty | Games that keep the charger on, for example `["game.exe"]` |
| `rate` (in `power`) | 0 | Electricity price per kWh; 0 hides the cost |
| `currency` (in `power`) | ₹ | Symbol shown before costs |
| `sound` (in `notifications`) | true | Play a sound when there is a battery or plug alert |
| `switches` (in `notifications`) | false | Show a notification whenever the plug switches |
| `backend` | `auto` | `auto`, `kasa` or `plugp100` |
| `dry_run` | `true` | Test mode: log actions without switching the plug |
| `log_level` | `INFO` | Use `DEBUG` for more detail |

## Troubleshooting

**The plug is not responding (`cannot reach plug`)**

- On the plug's own Wi-Fi: two routers can both use `192.168.1.x` addresses, so a similar
  IP does not prove that the laptop and the plug are on the same network.
- On a different Wi-Fi: check that the cloud option is ticked and the MAC address is set in
  **Settings**, and that both the laptop and the plug have internet.
- Check that `mac` matches the plug's Device Info. If `mac` is empty, check that `host`
  still matches the plug's current IP.
- Check the Tapo email and password. **Test connection** in Settings shows which of
  these failed without switching the plug.
- If Settings asks for the password again, it could not be decrypted for the current
  Windows account (for example after copying `config.json` to another PC). Enter it again
  and save.

**`unsupported encryption type TPAP`**

python-kasa 0.13.0 gives this error on P110 firmware 1.4.3. With `backend` set to
`auto`, the app falls back to plugp100, which works. The error text also suggests
enabling third-party compatibility in the Tapo app; I did not need to.

**TP-Link rejected the login, or needs a two-step verification code**

The app stops signing in to the cloud after a rejected login, so that repeated attempts
cannot lock your account. Correct the details in **Settings** and save to try again.
Two-step verification is not supported; the local network does not need it.

**The plug never switches**

Check that **Test mode** is off in Settings.

**The plug is off and the laptop is not charging**

This is normal between 80% and 30%. Use **Turn charger on** to start early.

## Limitations

> [!IMPORTANT]
> The plug only switches while the laptop is awake, logged in, and either on the same
> network as the plug or able to use the [cloud backup](#use-it-on-a-different-wi-fi).
> Before sleep or shutdown, the app turns the plug on if the battery is below 50%. Windows
> allows only a moment for this, so it may not always succeed, especially through the
> cloud. If the laptop is not charging while it is off, turn the plug on in the Tapo app.

- After the app turns the plug on for sleep or shutdown, the battery can charge to 100%.
  To keep the limit during sleep, turn on **Keep the charge limit while asleep or shut down**
  in Settings. The plug then stays off and the laptop sleeps on battery; Windows
  hibernates it at the critical battery level, and the app turns the plug on after you
  wake it only if the battery is at the start-charging level. After a shutdown, the plug
  stays off until the app runs again and finds the battery low. Alternatively, leave that
  option off and set the sleep protection level close to the start-charging level.
- The laptop runs on battery between 80% and 30%. This uses charge cycles and can
  reduce gaming performance. Raise `on_at` for shallower cycles.
- Keep `on_at` well above the Windows critical battery level.
- Pause the limit during BIOS or firmware updates.
- A plug firmware update can break local control, and TP-Link can change or block the cloud
  service the backup uses.

This project is not affiliated with TP-Link or HP.

## Build the .exe

```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

This creates `dist\BatteryPlugGuard.exe` in a clean environment, checks that it works,
and writes `dist\BatteryPlugGuard.exe.sha256` for the release page. Tests run on every
push and pull request through GitHub Actions.

## License

Battery Plug Guard © 2026 Debashish Pradhan.

| What | License | In short |
|---|---|---|
| Source code in this repository | [MIT](LICENSE) | Use, change and share it, even commercially, if you keep the copyright notice |
| `BatteryPlugGuard.exe` | [GPL-3.0](https://www.gnu.org/licenses/gpl-3.0.html) | Use and share it freely; if you share it or a changed version, offer the source code too |

The `.exe` is distributed under GPL-3.0 because it bundles GPL libraries; the project's
own source code remains available under MIT. The GPL libraries are:

| Library | License |
|---|---|
| [python-kasa](https://github.com/python-kasa/python-kasa) | GPL-3.0-or-later |
| [plugp100](https://github.com/petretiandrea/plugp100) | GPL-3.0-only |
| [PySide6](https://doc.qt.io/qtforpython-6/) | LGPL-3.0, GPL or commercial |

Each release includes `THIRD-PARTY-LICENSES.txt`, with the version, license and source of
every bundled library. The source of the `.exe` itself is this repository at the
release's tag.
