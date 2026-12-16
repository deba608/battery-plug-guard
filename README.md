# Battery Plug Guard

An automatic charge limit for Windows laptops that have no such option in the BIOS,
using a TP-Link Tapo smart plug.

- Battery at **80% or above**: the plug turns **off** and the laptop runs on battery.
- Battery at **30% or below**: the plug turns **on** and the laptop charges.
- In between: nothing changes, so the plug does not toggle rapidly.

```
wall socket -> Tapo plug -> laptop charger -> laptop
```

The script runs on the laptop itself and controls the plug over your local network.
It does not need Home Assistant or a server.

## Tested with

- Victus by HP 16.1" laptop, Windows 11, Python 3.14
- Tapo P110, hardware 1.20, firmware 1.4.3
- plugp100 6.0.2

On this firmware, python-kasa 0.13.0 fails with `unsupported encryption type TPAP`.
The script then falls back to plugp100, which works. Other Tapo and Kasa plugs may
work but have not been tested.

## Setup

1. Add the plug to the Tapo app. It needs 2.4 GHz Wi-Fi, and the laptop must be on
   the same network.
2. In the app, open the plug's **Device Info** and note the IP address. Reserve that
   address in your router if you can, so it does not change.
3. Install the dependencies:

   ```powershell
   git clone https://github.com/deba608/battery-plug-guard.git
   cd battery-plug-guard
   python -m venv .venv
   .\.venv\Scripts\python -m pip install -r requirements.txt
   Copy-Item config.example.json config.json
   ```

4. Edit `config.json`: set the plug's IP and your Tapo account email and password.
   The password is stored in plain text. Git ignores this file; do not share it.
5. Test the plug. These commands switch it for real:

   ```powershell
   .\.venv\Scripts\python battery_plug_guard.py --off
   .\.venv\Scripts\python battery_plug_guard.py --on
   ```

6. Set `"dry_run": false` in `config.json`. Until then, the main loop only logs what
   it would do.
7. Start it at every login:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_task.ps1
   Start-ScheduledTask -TaskName BatteryPlugGuard
   ```

## Commands

Run these as `.\.venv\Scripts\python battery_plug_guard.py <option>`.

| Option | What it does |
|---|---|
| none | Run continuously |
| `--status` | Show the battery level and the last saved plug state |
| `--once` | Check once and exit |
| `--on` / `--off` | Switch the plug now |
| `--live` / `--dry-run` | Override `dry_run` for one run |

Pause the task with `Stop-ScheduledTask -TaskName BatteryPlugGuard`.
Remove it with `Unregister-ScheduledTask -TaskName BatteryPlugGuard`.

## Limitations

- **The plug only switches while the laptop is awake, logged in and on the same
  network as the plug.** If the laptop sleeps, shuts down or changes Wi-Fi while the
  plug is off, it will not charge. Turn the plug on in the Tapo app.
- The laptop runs on battery between 80% and 30%, which uses charge cycles and can
  reduce gaming performance. Raise `on_at` for shallower cycles.
- Keep `on_at` well above the Windows critical battery level.
- Pause the task and keep the plug on during BIOS or firmware updates.
- A plug firmware update can break local control. Check `battery-plug-guard.log`.

This project is not affiliated with TP-Link or HP.

## License

[MIT](LICENSE)
