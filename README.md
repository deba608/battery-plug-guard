<div align="center">

<img src="assets/logo.svg" alt="Battery Plug Guard logo" width="128">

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

A small Python script runs in the background on the laptop. Once a minute it reads the
battery level from Windows and the plug's state over the local network, then decides:

| Battery | Plug | Action |
|---|---|---|
| 80% or above | on | Turn the plug **off**; the laptop runs on battery |
| 30% or below | off | Turn the plug **on**; the laptop charges |
| Anything else | either | Do nothing |

The wide gap between the two levels stops the plug from switching on and off rapidly.
If the connection drops, the script logs the error and tries again on the next check.
If the router gives the plug a new IP address, the script finds it again by its MAC
address.

It does not need Home Assistant or a server. This slows battery wear; it does not
restore capacity the battery has already lost.

## What you need

- A Windows laptop with Python 3
- A Tapo smart plug and a Tapo account
- 2.4 GHz Wi-Fi for the plug, on the same network as the laptop

Tested with:

| Part | Version |
|---|---|
| Laptop | Victus by HP 16.1", Windows 11, Python 3.14 |
| Plug | Tapo P110, hardware 1.20, firmware 1.4.3 |
| Library | plugp100 6.0.2 |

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

Open `config.json` and set:

- `host`: the plug's IP address
- `mac`: the plug's MAC address, so the script can find the plug if its IP changes
- `username`: your Tapo account email
- `password`: your Tapo account password

> [!WARNING]
> The password is stored as plain text on your laptop. Git ignores `config.json`; do
> not share it or commit it.

### 4. Test the plug

These commands switch the plug for real, even while `dry_run` is `true`:

```powershell
.\.venv\Scripts\python battery_plug_guard.py --off
.\.venv\Scripts\python battery_plug_guard.py --status
.\.venv\Scripts\python battery_plug_guard.py --on
```

After `--off`, the status should show `ac=False`. If it does not, the charger is not
running through this plug.

### 5. Go live

Set `"dry_run": false` in `config.json`. Until you do, the background script only logs
what it would do. Then install the startup task and start it:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_task.ps1
Start-ScheduledTask -TaskName BatteryPlugGuard
```

It now starts at every login, without a window. If the battery is already at 80% or
above, the plug turns off at the first check.

### 6. Watch the first cycle

Check that the plug turns on by itself when the battery reaches 30%. If it does not,
turn it on in the Tapo app and see [Troubleshooting](#troubleshooting).

## Daily use

| To do this | Run this |
|---|---|
| See recent activity | `Get-Content .\battery-plug-guard.log -Tail 20` |
| Pause | `Stop-ScheduledTask -TaskName BatteryPlugGuard` |
| Resume | `Start-ScheduledTask -TaskName BatteryPlugGuard` |
| Uninstall the task | `Unregister-ScheduledTask -TaskName BatteryPlugGuard` |

Pausing leaves the plug as it is. To keep charger power on, for example while gaming,
pause the task and then turn the plug on in the Tapo app.

If you move the folder, stop the task first, then run `install_task.ps1` again from
the new location and start the task.

Options for `.\.venv\Scripts\python battery_plug_guard.py`:

| Option | What it does |
|---|---|
| none | Run continuously |
| `--status` | Show the battery level and the last saved plug state |
| `--once` | Check once and exit |
| `--on` / `--off` | Switch the plug now |
| `--live` / `--dry-run` | Override `dry_run` for one run |

## Settings

These are in `config.json`. Restart the task after changing them.

| Setting | Default | Meaning |
|---|---|---|
| `host` | none | The plug's IP address |
| `mac` | empty | The plug's MAC address. Leave empty to use only `host` |
| `off_at` | 80 | Turn the plug off at or above this battery level |
| `on_at` | 30 | Turn the plug on at or below this battery level |
| `interval_seconds` | 60 | Time between checks (minimum 15) |
| `settle_seconds` | 20 | Wait after switching the plug |
| `backend` | `auto` | `auto`, `kasa` or `plugp100` |
| `dry_run` | `true` | Log actions without switching the plug |
| `log_level` | `INFO` | Use `DEBUG` for more detail |

## Troubleshooting

**`cannot reach plug`**

- Check that the laptop and the plug are on the same Wi-Fi network. Two routers can
  both use `192.168.1.x` addresses, so a similar IP does not prove it.
- Check that `mac` matches the plug's Device Info. If `mac` is empty, check that `host`
  still matches the plug's current IP.
- Check the Tapo email and password.

**`unsupported encryption type TPAP`**

python-kasa 0.13.0 gives this error on P110 firmware 1.4.3. With `backend` set to
`auto`, the script falls back to plugp100, which works. The error text also suggests
enabling third-party compatibility in the Tapo app; I did not need to.

**The plug never switches, but the log says `[dry-run]`**

Set `"dry_run": false` in `config.json` and restart the task.

**The plug is off and the laptop is not charging**

This is normal between 80% and 30%. To charge now, pause the task and turn the plug on
in the Tapo app.

## Limitations

> [!IMPORTANT]
> The plug only switches while the laptop is awake, logged in and on the same network
> as the plug. If the laptop sleeps, shuts down or changes Wi-Fi while the plug is
> off, it will not charge until you turn the plug on in the Tapo app.

- The laptop runs on battery between 80% and 30%. This uses charge cycles and can
  reduce gaming performance. Raise `on_at` for shallower cycles.
- Keep `on_at` well above the Windows critical battery level.
- Pause the task and keep the plug on during BIOS or firmware updates.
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

If you share a version with these libraries bundled in, such as an `.exe`, the GPL's
terms apply to that bundle.
