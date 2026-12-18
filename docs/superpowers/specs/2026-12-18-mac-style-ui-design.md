# Mac-style UI: design and plan

**Intent:** make the whole app look and feel like a Mac app, modelled on macOS System Settings,
without changing what it does. Approved on 2026-12-18.

## Approaches

- **Restyle the Qt Widgets app (chosen).** Working pages, tests and the .exe build stay as they are.
- **Rewrite in QML or another toolkit.** Allows more blur and motion, but risks breaking working
  pages and makes the .exe bigger.
- **Keep the Windows title bar (offered, not chosen).** Keeps the snap menu on the maximise button,
  but loses most of the Mac look.

## Design

- **Sidebar** replaces the tabs: a coloured rounded icon per page, accent highlight on the current one.
- **Pages:** large title, then rounded groups with label left, value right and thin dividers.
- **Settings:** the same groups, with sliding switches instead of checkboxes. Save settings and
  Test connection stay in a fixed footer.
- **Controls:** compact Mac shapes, one blue main button per page.
- **Colours:** macOS light and dark greys with Apple blue, following Windows light/dark live.
  Windows high contrast keeps the system colours.
- **Font:** Segoe UI Variable, falling back to Segoe UI. Apple's font cannot be shipped.
- **Window:** red hides to the tray, yellow minimises, green maximises or restores. Dragging, edge
  snapping, resizing and double-click to maximise keep working.
- **Dialogs and tray menu** use matching colours. The file picker and notifications stay native.

**Must not change:** charging logic, saved settings, existing wording of messages, keyboard use
(including Ctrl+Tab between pages) and screen-reader labels.

## Second pass: motion, materials and spacing

- **Sidebar:** a floating glass panel tinted by the blurred wallpaper, with a sliding highlight and
  shaded icon tiles. The tint is painted by the app, because real window transparency would cost the
  native frame, shadow and snapping.
- **Motion:** pages cross-fade, the battery fills, the health chart draws itself, switches stretch
  while pressed. All of it stops with the Windows **Animation effects** setting.
- **Scrolling:** wheel steps glide; thin scroll bars fade away and take no layout width.
- **Alerts:** Mac-style, with the window dimmed behind. Cancel stays the default.
- **Tray:** a click opens a small panel; a double-click opens the window.
- **Spacing:** one grid (`MARGIN`, `INSET`, `GAP` in `mac_ui.py`). Main buttons sit bottom right.

## Plan

1. `mac_ui.py`: theme, stylesheet, `Switch`, spin boxes, `Group` rows, `SidebarPages`,
   `TrafficLights`, `MacWindow`. It knows nothing about batteries or plugs.
2. `battery_plug_app.py`: convert all six pages and the main window to those parts.
3. Tests: sidebar navigation, switches, window buttons, light and dark themes.
4. Check the real window on Windows: frame, maximise, every page in light and dark.
5. Update the README text and pictures (sample data only), and the compile step in CI.
