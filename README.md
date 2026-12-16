<div align="center">

<img src="assets/logo.png" alt="Battery Plug Guard logo" width="128">

# Battery Plug Guard

**An 80% charge limit for Windows laptops that don't have one,<br>using a TP-Link Tapo smart plug.**

[![License: MIT](https://img.shields.io/badge/license-MIT-173B45)](LICENSE)
![Windows 11](https://img.shields.io/badge/Windows-11-173B45)
![Python 3](https://img.shields.io/badge/Python-3-173B45)
![Tested with Tapo P110](https://img.shields.io/badge/tested_with-Tapo_P110-F5B82E)

[Setup guide](#setup-guide) &nbsp;&nbsp; [Daily use](#daily-use) &nbsp;&nbsp; [Settings](#settings) &nbsp;&nbsp; [Troubleshooting](#troubleshooting) &nbsp;&nbsp; [Limitations](#limitations)

</div>

<img src="assets/cycle.svg" alt="The battery runs down to 30% with the plug off, charges to 80% with the plug on, and repeats." width="100%">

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
battery level from Windows and the plug's state over the local network, then decides:

| Battery | Plug | Action |
|---|---|---|
| 80% or above | on | Turn the plug **off**; the laptop runs on battery |
| 30% or below | off | Turn the plug **on**; the laptop charges |
| Anything else | either | Do nothing |

The wide gap between the two levels stops the plug from switching on and off rapidly.
If the connection drops, the app logs the error and tries again on the next check.
If the router gives the plug a new IP address, the app finds it again by its MAC
address.

<img src="assets/app.png" alt="The app's Status tab, showing an iOS-style battery gauge, plug state and battery health." width="560">

It does not need Home Assistant or a server. This slows battery wear; it does not
restore capacity the battery has already lost.

## What you need

- A Windows laptop with Python 3
- A Tapo smart plug and a Tapo account. The tested model is the
  [Tapo P110 on Amazon India](https://www.amazon.in/Tapo-TP-Link-P110-Monitoring-Controller/dp/B0CH3N4D3X?th=1)
  or [Flipkart](https://www.flipkart.com/topo-tapo-p110-smart-plug/p/itmd73f2f2c44525?pid=SSWHQWBPZUQZHTTB&lid=LSTSSWHQWBPZUQZHTTBGRTK6M&marketplace=FLIPKART)
- 2.4 GHz Wi-Fi for the plug, on the same network as the laptop

Tested with:

| Part | Version |
|---|---|
| Laptop | Victus by HP 16.1", Windows 11, Python 3.14 |
| Plug | Tapo P110, hardware 1.20, firmware 1.4.3 |
| Libraries | plugp100 6.0.2, PySide6 6.12.1 |

Other Tapo and Kasa plugs may work but have not been tested.

## Setup guide

### 1. Connect the plug

1. Put the plug in the wall socket and the laptop charger in the plug.
2. Add the plug in the Tapo app and choose a 2.4 GHz network.
3. Open the plug's **Device Info** in the app and note its **IP address** and
   **MAC address**.

### 2. Install

```powershell
git clone https://github.com/deba608/battery-plug-guard.git
cd battery-plug-guard
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item config.example.json config.json
```

### 3. Add your details

Open the app:

```powershell
.\.venv\Scripts\pythonw battery_plug_app.py
```

In **Settings**, enter the plug's IP address, MAC address, and your Tapo email and
password, then save. **Test mode** starts switched on, so the app does not switch the
plug yet.

> [!WARNING]
> The password is stored as plain text in `config.json` on your laptop. Git ignores
> this file; do not share it or commit it.

### 4. Test the plug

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

To start the app at every login and add a Desktop shortcut, right-click the tray icon,
choose **Quit**, then run:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_task.ps1
Start-ScheduledTask -TaskName BatteryPlugGuard
```

### 6. Watch the first cycle

Check that the plug turns on by itself when the battery reaches 30%. If it does not,
turn it on in the Tapo app and see [Troubleshooting](#troubleshooting).

## Daily use

The tray icon shows the battery percentage. Its colour shows the plug: yellow is on,
dark blue is off, grey is paused and red means the plug is not responding. Windows may
hide new icons behind the **^** arrow; drag it next to the clock to keep it visible.

Click the icon to open the window, or right-click it for these actions:

| Action | What it does |
|---|---|
| Charge to 80% now | Starts charging without waiting for 30% |
| Charge to 100% once | For travel; the normal limit returns afterwards |
| Pause limit | Keeps the charger on until you resume |
| Quit | Turns the plug on and stops the app |

The window has five tabs:

- **Status**: an iOS-style battery gauge with the percentage inside, plug state and battery health
- **Power**: the charger's power use now, with units and cost for today and this month
- **Health**: battery health over time and an estimated cycle count
- **Activity**: every switch, connection problem and change you made
- **Settings**: limits, sleep protection, games, electricity rate and plug details

The battery gauge fills in white during normal use (black in light mode), green while
charging, red if the plug is not responding or the battery is at 20% or below, and grey
when the limit is paused. The small ticks underneath mark the start and stop limits.
Use **Refresh** next to **Last check** to re-read the laptop battery and check the smart
plug link immediately instead of waiting for the next minute.

The app notifies you if the plug stops responding, or if the battery is at the lower
limit and not charging. It saves one battery health reading a day to
`battery-health.csv`.

If you move the folder, quit the app first, then run `install_task.ps1` again from the
new location. To stop the app from starting at login, run
`Unregister-ScheduledTask -TaskName BatteryPlugGuard`.

### Gaming mode

In **Settings**, choose **Add game…** and pick the game's `.exe` file. While it runs,
the charger stays on and the limit is ignored, so the battery can reach 100%. The limit
returns about two minutes after you close the game. Pick the game itself, not its
launcher. The app only looks at the names of running programs.

### Power use and cost

The plug measures the power itself, so this works on plugs with energy monitoring, such
as the P110. Enter your electricity rate in **Settings** to see the cost. To use a
currency other than ₹, change `currency` in `config.json`.

### Battery health

<img src="assets/health.png" alt="The Health tab with a line chart of battery health. Sample data." width="560">

The chart above uses sample data. Yours starts after two days of readings. Windows
estimates health, so single readings can move by several percent; watch the trend over
months. The cycle count is also an estimate, counted from when the app first ran.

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

Most of these are in the app's **Settings** tab. The rest are in `config.json`; restart
the app after editing that file.

| Setting | Default | Meaning |
|---|---|---|
| `host` | none | The plug's IP address |
| `mac` | empty | The plug's MAC address. Leave empty to use only `host` |
| `off_at` | 80 | Turn the plug off at or above this battery level |
| `on_at` | 30 | Turn the plug on at or below this battery level |
| `interval_seconds` | 60 | Time between checks (minimum 15) |
| `settle_seconds` | 20 | Wait after switching the plug (terminal version only) |
| `protect_below` | 50 | Turn the plug on before sleep or shutdown below this level; 0 turns this off |
| `apps` (in `gaming`) | empty | Games that keep the charger on, for example `["game.exe"]` |
| `rate` (in `power`) | 0 | Electricity price per unit (kWh); 0 hides the cost |
| `currency` (in `power`) | ₹ | Symbol shown before costs |
| `backend` | `auto` | `auto`, `kasa` or `plugp100` |
| `dry_run` | `true` | Test mode: log actions without switching the plug |
| `log_level` | `INFO` | Use `DEBUG` for more detail |

## Troubleshooting

**The plug is not responding (`cannot reach plug`)**

- Check that the laptop and the plug are on the same Wi-Fi network. Two routers can
  both use `192.168.1.x` addresses, so a similar IP does not prove it.
- Check that `mac` matches the plug's Device Info. If `mac` is empty, check that `host`
  still matches the plug's current IP.
- Check the Tapo email and password.

**`unsupported encryption type TPAP`**

python-kasa 0.13.0 gives this error on P110 firmware 1.4.3. With `backend` set to
`auto`, the app falls back to plugp100, which works. The error text also suggests
enabling third-party compatibility in the Tapo app; I did not need to.

**The plug never switches**

Check that **Test mode** is off in Settings.

**The plug is off and the laptop is not charging**

This is normal between 80% and 30%. Use **Charge to 80% now** to start early.

## Limitations

> [!IMPORTANT]
> The plug only switches while the laptop is awake, logged in and on the same network
> as the plug. Before sleep or shutdown, the app turns the plug on if the battery is
> below 50%. Windows allows only a moment for this, so it may not always succeed. If
> the laptop is not charging while it is off, turn the plug on in the Tapo app.

- After the app turns the plug on for sleep or shutdown, the battery can charge to 100%.
- The laptop runs on battery between 80% and 30%. This uses charge cycles and can
  reduce gaming performance. Raise `on_at` for shallower cycles.
- Keep `on_at` well above the Windows critical battery level.
- Pause the limit during BIOS or firmware updates.
- A plug firmware update can break local control.

This project is not affiliated with TP-Link or HP.

## License

The code in this repository is released under the [MIT License](LICENSE). You can use,
change and share it if you keep the copyright notice.

It uses these libraries, which `pip` installs separately. They are not included in this
repository and have their own licenses:

| Library | License |
|---|---|
| [python-kasa](https://github.com/python-kasa/python-kasa) | GPL-3.0-or-later |
| [plugp100](https://github.com/petretiandrea/plugp100) | GPL-3.0-only |
| [PySide6](https://doc.qt.io/qtforpython-6/) | LGPL-3.0, GPL or commercial |

If you share a version with these libraries bundled in, such as an `.exe`, the GPL's
terms apply to that bundle.
