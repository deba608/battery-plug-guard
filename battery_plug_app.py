"""Battery Plug Guard desktop app: tray icon, status, activity and settings.

    pythonw battery_plug_app.py               open the window
    pythonw battery_plug_app.py --background  start in the tray (used at login)
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction, QColor, QDesktopServices, QFont, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen,
    QPixmap,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton, QSpinBox, QSystemTrayIcon,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

import battery_plug_guard as core
import guard_engine as ge

APP_NAME = "Battery Plug Guard"
SERVER_NAME = "BatteryPlugGuardApp"
PETROL, MARIGOLD, GREY, RED = "#173B45", "#F5B82E", "#6B7B80", "#B3261E"
EMAIL_PLACEHOLDERS = ("", "you@example.com", "your-tapo-account-email@example.com")

WM_QUERYENDSESSION, WM_POWERBROADCAST = 0x0011, 0x0218
PBT_APMSUSPEND, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x0004, 0x0007, 0x0012


def is_configured(cfg: dict) -> bool:
    return cfg["plug"]["username"] not in EMAIL_PLACEHOLDERS and bool(cfg["plug"]["password"])


def status_text(snap: dict) -> str:
    if snap["error"]:
        return snap["error"]
    if snap["mode"] == ge.PAUSED:
        text = "Limit paused. The battery can charge to 100%."
    elif snap["mode"] == ge.FULL:
        text = f"Charging to 100% once. The {snap['off_at']}% limit returns after that."
    elif snap["plug_on"] and not snap["ac"]:
        text = "The plug is on, but the laptop isn't getting power. Check the charger."
    elif snap["plug_on"]:
        text = f"Charging. Stops at {snap['off_at']}%."
    else:
        text = f"Running on battery. Charging starts at {snap['on_at']}%."
    return f"Test mode, the plug isn't being switched. {text}" if snap["dry_run"] else text


def ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} seconds ago"
    minutes = seconds // 60
    return "1 minute ago" if minutes == 1 else f"{minutes} minutes ago"


# ------------------------------------------------------------------- tray ----
def tray_icon(snap: dict | None) -> QIcon:
    """The battery percentage on a tile whose colour shows the plug state."""
    background, text_colour = GREY, "#FFFFFF"
    if snap:
        if snap["error"]:
            background = RED
        elif snap["mode"] == ge.PAUSED:
            background = GREY
        elif snap["plug_on"]:
            background, text_colour = MARIGOLD, PETROL
        else:
            background = PETROL
    percent = "?" if not snap or snap["percent"] is None else str(snap["percent"])
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(background))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(0, 0, 64, 64, 14, 14)
    font = QFont("Segoe UI")
    font.setPixelSize(30 if len(percent) == 3 else 44)
    font.setWeight(QFont.Bold)
    painter.setFont(font)
    painter.setPen(QColor(text_colour))
    painter.drawText(QRectF(0, -2, 64, 64), Qt.AlignCenter, percent)
    painter.end()
    return QIcon(pixmap)


# ---------------------------------------------------------------- widgets ----
class BatteryGauge(QWidget):
    """An iOS-style battery: rounded shell, right-hand nub, fill and percentage inside."""

    BODY_HEIGHT = 88

    def __init__(self):
        super().__init__()
        self.percent: int | None = None
        self.on_at, self.off_at = 30, 80
        self.charging, self.mode, self.error = False, ge.AUTO, None
        self.setFixedHeight(126)
        self.setMinimumWidth(300)

    def show_state(self, snap: dict) -> None:
        self.percent = snap["percent"]
        self.on_at, self.off_at = snap["on_at"], snap["off_at"]
        self.charging = bool(snap.get("charging", snap["plug_on"] and snap["ac"]))
        self.mode, self.error = snap["mode"], snap["error"]
        level = "unknown" if self.percent is None else f"{self.percent}%"
        self.setAccessibleName(f"Battery {level}")
        self.update()

    def _fill_colour(self, ink: QColor) -> QColor:
        if self.error:
            return QColor("#FF453A")
        if self.mode == ge.PAUSED:
            return QColor("#8E8E93")
        if self.charging:
            return QColor("#34C759")
        if self.percent is not None and self.percent <= 20:
            return QColor("#FF453A")
        return QColor(ink)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        ink = self.palette().windowText().color()
        window = self.palette().window().color()
        shell = QColor(ink)
        shell.setAlphaF(0.72)

        # iOS-style shell: one rounded body with a small nub on the right.
        nub_w, nub_gap, right_pad, top = 11.0, 6.0, 2.0, 2.0
        body = QRectF(2.0, top, self.width() - 2.0 - right_pad - nub_gap - nub_w, self.BODY_HEIGHT)
        body_radius = self.BODY_HEIGHT * 0.28
        nub_h = self.BODY_HEIGHT * 0.36
        nub = QRectF(body.right() + nub_gap, body.center().y() - nub_h / 2, nub_w, nub_h)

        painter.setPen(Qt.NoPen)
        painter.setBrush(shell)
        painter.drawRoundedRect(nub, nub_w / 2, nub_w / 2)
        painter.setPen(QPen(shell, 4.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(body, body_radius, body_radius)

        inner = body.adjusted(8, 8, -8, -8)
        fill_width = inner.width() * max(0, min(100, self.percent or 0)) / 100.0
        fill_path = QPainterPath()
        if fill_width > 0:
            fill_radius = min(inner.height() * 0.24, fill_width / 2.0)
            fill_path.addRoundedRect(QRectF(inner.left(), inner.top(), fill_width, inner.height()),
                                     fill_radius, fill_radius)
            fill = self._fill_colour(ink)
            painter.fillPath(fill_path, fill)

        # Percentage sits inside the battery; where the fill passes behind it, the digits invert.
        font = QFont("Segoe UI")
        font.setPixelSize(46)
        font.setWeight(QFont.Bold)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        digits = "–" if self.percent is None else str(self.percent)
        baseline = QPointF(body.center().x() - metrics.horizontalAdvance(digits) / 2.0,
                           body.center().y() + metrics.capHeight() / 2.0)
        painter.setPen(ink)
        painter.drawText(baseline, digits)
        if fill_width > 0:
            on_fill = QColor(window) if fill == ink else QColor("#0A0A0A")
            painter.save()
            painter.setClipPath(fill_path)
            painter.setPen(on_fill)
            painter.drawText(baseline, digits)
            painter.restore()

        # The charging limits stay visible as quiet ticks below the battery.
        marker = QColor(ink)
        marker.setAlphaF(0.65)
        marker_font = QFont("Segoe UI")
        marker_font.setPixelSize(12)
        painter.setFont(marker_font)
        for level in (self.on_at, self.off_at):
            x = inner.left() + inner.width() * level / 100
            painter.setPen(QPen(marker, 1.5))
            painter.drawLine(QPointF(x, body.bottom() + 6), QPointF(x, body.bottom() + 12))
            painter.setPen(marker)
            painter.drawText(QRectF(x - 36, body.bottom() + 14, 72, 20),
                             Qt.AlignHCenter | Qt.AlignTop, f"{level}%")


class StatusTab(QWidget):
    def __init__(self, command):
        super().__init__()
        self._snap: dict | None = None
        self._configured = True
        self._checking = False
        self._command = command
        self.gauge = BatteryGauge()
        self.message = QLabel("Checking the battery and plug…")
        self.message.setWordWrap(True)
        font = self.message.font()
        font.setPointSizeF(font.pointSizeF() * 1.15)
        self.message.setFont(font)

        self.plug, self.power, self.health, self.checked = (QLabel("–") for _ in range(4))
        self.refresh = QPushButton("Refresh")
        self.refresh.setToolTip("Check the laptop battery and smart plug now")
        self.refresh.clicked.connect(self.refresh_now)
        details = QFormLayout()
        details.setHorizontalSpacing(28)
        details.setVerticalSpacing(10)
        for name, value in (("Plug", self.plug), ("Charger power", self.power),
                            ("Battery health", self.health)):
            details.addRow(name, value)
        last_check = QHBoxLayout()
        last_check.setSpacing(10)
        last_check.addWidget(self.checked)
        last_check.addStretch()
        last_check.addWidget(self.refresh)
        details.addRow("Last check", last_check)

        self.charge = QPushButton()
        self.full = QPushButton("Charge to 100% once")
        self.pause = QPushButton()
        self.charge.clicked.connect(lambda: command("charge"))
        self.full.clicked.connect(lambda: command("full"))
        self.pause.clicked.connect(
            lambda: command("pause" if self._snap and self._snap["mode"] == ge.AUTO else "resume"))
        buttons = QHBoxLayout()
        for button in (self.charge, self.full, self.pause):
            button.setEnabled(False)
            buttons.addWidget(button)
        self.refresh.setEnabled(False)
        self.charge.setText("Charge now")
        self.pause.setText("Pause limit")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.addWidget(self.gauge)
        layout.addWidget(self.message)
        layout.addSpacing(16)
        layout.addLayout(details)
        layout.addStretch()
        layout.addLayout(buttons)

        timer = QTimer(self)
        timer.timeout.connect(self._refresh_age)
        timer.start(1000)

    def refresh_now(self) -> None:
        """Ask the engine to re-read the laptop battery and smart plug link now."""
        if self._checking:
            return
        self._checking = True
        self.refresh.setEnabled(False)
        self.refresh.setText("Checking…")
        self.message.setText("Checking the laptop battery and smart plug…")
        self._command("check")

    def show_state(self, snap: dict, configured: bool) -> None:
        self._snap = snap
        self._checking = False
        self.refresh.setText("Refresh")
        self.refresh.setEnabled(configured)
        self.gauge.show_state(snap)
        self.message.setText(status_text(snap) if configured else "Add your plug's details in Settings to start.")
        if snap["error"]:
            self.plug.setText("Not responding")
        else:
            self.plug.setText("On" if snap["plug_on"] else "Off")
        self.power.setText("Connected" if snap["ac"] else "Not connected")
        if snap["health"]:
            full, design = snap["health"]
            self.health.setText(f"{full / design:.0%} ({full:,} of {design:,} mWh)")
        self.charge.setText(f"Charge to {snap['off_at']}% now")
        self.charge.setEnabled(
            configured and snap["mode"] == ge.AUTO and not snap["plug_on"]
            and (snap["percent"] or 0) < snap["off_at"])
        self.full.setEnabled(configured and snap["mode"] != ge.FULL)
        self.pause.setEnabled(configured)
        self.pause.setText("Pause limit" if snap["mode"] == ge.AUTO else "Resume limit")
        self._refresh_age()

    def _refresh_age(self) -> None:
        if self._snap:
            self.checked.setText(ago(time.time() - self._snap["checked"]))


class ActivityTab(QWidget):
    def __init__(self):
        super().__init__()
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Time", "Event"])
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setColumnWidth(0, 120)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.setShowGrid(False)
        self.table.setWordWrap(True)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.empty = QLabel("Nothing yet. Plug switches, connection problems and your own changes appear here.")
        self.empty.setWordWrap(True)
        open_log = QPushButton("Open full log")
        open_log.clicked.connect(open_log_file)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 20)
        layout.addWidget(self.empty)
        layout.addWidget(self.table)
        layout.addWidget(open_log, alignment=Qt.AlignLeft)
        for event in ge.load_events()[-300:]:
            self.add(event)
        self._update_empty()

    def add(self, event: dict) -> None:
        self.table.insertRow(0)
        stamp = event.get("time", "")
        shown = stamp
        try:
            parsed = time.strptime(stamp, "%Y-%m-%d %H:%M:%S")
            shown = time.strftime("%d %b, %H:%M", parsed)
        except ValueError:
            pass
        for column, text in enumerate((shown, event.get("text", ""))):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            if column == 0:
                item.setToolTip(stamp)
            self.table.setItem(0, column, item)
        if self.table.rowCount() > 300:
            self.table.removeRow(300)
        self._update_empty()

    def _update_empty(self) -> None:
        has_rows = self.table.rowCount() > 0
        self.empty.setVisible(not has_rows)
        self.table.setVisible(has_rows)


class SettingsTab(QWidget):
    saved = Signal()

    def __init__(self):
        super().__init__()
        self.off_at, self.on_at, self.protect = QSpinBox(), QSpinBox(), QSpinBox()
        for box, low, high in ((self.off_at, 50, 100), (self.on_at, 10, 90), (self.protect, 10, 100)):
            box.setRange(low, high)
            box.setSuffix("%")
            box.setMaximumWidth(110)
        self.protect_on = QCheckBox("Turn the plug on before sleep or shutdown if the battery is below")
        self.protect_on.toggled.connect(self.protect.setEnabled)
        protect_row = QHBoxLayout()
        protect_row.addWidget(self.protect_on)
        protect_row.addWidget(self.protect)
        protect_row.addStretch()

        self.host, self.mac, self.email, self.password = (QLineEdit() for _ in range(4))
        self.mac.setPlaceholderText("Finds the plug if its IP address changes")
        self.password.setEchoMode(QLineEdit.Password)
        show = QCheckBox("Show password")
        show.toggled.connect(
            lambda on: self.password.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        self.dry_run = QCheckBox("Test mode: record what would happen without switching the plug")

        form = QFormLayout()
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(10)
        form.addRow("Stop charging at", self.off_at)
        form.addRow("Start charging at", self.on_at)
        form.addRow(protect_row)
        form.addRow("Plug IP address", self.host)
        form.addRow("Plug MAC address", self.mac)
        form.addRow("Tapo email", self.email)
        form.addRow("Tapo password", self.password)
        form.addRow("", show)
        note = QLabel("Your password is stored as plain text in config.json on this laptop.")
        note.setWordWrap(True)
        form.addRow("", note)
        form.addRow(self.dry_run)

        self.result = QLabel()
        self.result.setWordWrap(True)
        save = QPushButton("Save settings")
        save.clicked.connect(self.save)
        footer = QHBoxLayout()
        footer.addWidget(save)
        footer.addWidget(self.result, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.addLayout(form)
        layout.addStretch()
        layout.addLayout(footer)
        self.load()

    def load(self) -> None:
        cfg = core.load_config(core.CONFIG_PATH)
        self.off_at.setValue(int(cfg["battery"]["off_at"]))
        self.on_at.setValue(int(cfg["battery"]["on_at"]))
        protect = int(cfg["battery"]["protect_below"])
        self.protect_on.setChecked(protect > 0)
        self.protect.setEnabled(protect > 0)
        self.protect.setValue(protect or 50)
        self.host.setText(cfg["plug"]["host"])
        self.mac.setText(cfg["plug"]["mac"])
        configured = is_configured(cfg)
        self.email.setText(cfg["plug"]["username"] if configured else "")
        self.password.setText(cfg["plug"]["password"] if configured else "")
        self.dry_run.setChecked(bool(cfg["dry_run"]))

    def problem(self) -> str | None:
        if self.on_at.value() > self.off_at.value() - 5:
            return "Start charging must be at least 5% below Stop charging."
        parts = self.host.text().strip().split(".")
        if len(parts) != 4 or not all(p.isdigit() and int(p) <= 255 for p in parts):
            return "Enter the plug's IP address, for example 192.168.1.50."
        if self.mac.text().strip() and len(core.normalize_mac(self.mac.text())) != 12:
            return "The MAC address needs 12 letters and numbers, or leave it empty."
        if not re.fullmatch(r"[^@\s]+@[^@\s]+", self.email.text().strip()) or not self.password.text():
            return "Enter your Tapo email and password."
        return None

    def save(self) -> None:
        problem = self.problem()
        if problem:
            self.result.setText(problem)
            return
        cfg = core.load_config(core.CONFIG_PATH)
        cfg["battery"].update(
            off_at=self.off_at.value(), on_at=self.on_at.value(),
            protect_below=self.protect.value() if self.protect_on.isChecked() else 0)
        cfg["plug"].update(
            host=self.host.text().strip(), mac=self.mac.text().strip(),
            username=self.email.text().strip(), password=self.password.text())
        cfg["dry_run"] = self.dry_run.isChecked()
        temporary = core.CONFIG_PATH.with_suffix(".json.tmp")
        try:
            temporary.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            os.replace(temporary, core.CONFIG_PATH)
        except OSError as exc:
            self.result.setText(f"Couldn't save the settings: {exc.strerror}.")
            return
        self.result.setText("Settings saved.")
        QTimer.singleShot(5000, self.result.clear)
        self.saved.emit()


def open_log_file() -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(core.LOG_PATH)))


# -------------------------------------------------------------------- app ----
class Bridge(QObject):
    """Carries engine callbacks from its thread to the UI thread."""
    snapshot = Signal(dict)
    event = Signal(dict)
    alert = Signal(str, str)


class PowerEvents(QAbstractNativeEventFilter):
    """Switches the plug on before Windows sleeps or shuts down."""

    def __init__(self, engine: ge.GuardEngine, logger):
        super().__init__()
        self._engine, self._log = engine, logger
        self._last = {"protect": 0.0, "wake": 0.0}

    def _once(self, name: str) -> bool:
        """Windows sends these messages to every window; act on the first."""
        now = time.monotonic()
        if now - self._last[name] < 5:
            return False
        self._last[name] = now
        return True

    def _protect(self, seconds: float) -> None:
        if not self._once("protect"):
            return
        try:
            self._engine.call("protect").result(timeout=seconds)
        except Exception as exc:  # noqa: BLE001 - never hold up sleep or shutdown
            self._log.error("could not protect the battery before sleep or shutdown: %r", exc)

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_QUERYENDSESSION:
                self._protect(4)
            elif msg.message == WM_POWERBROADCAST:
                if msg.wParam == PBT_APMSUSPEND:
                    self._protect(1.8)  # Windows allows about two seconds
                elif msg.wParam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND) and self._once("wake"):
                    self._engine.call("wake")
        return False, 0


class MainWindow(QMainWindow):
    def __init__(self, engine: ge.GuardEngine, bridge: Bridge):
        super().__init__()
        self.engine = engine
        self._snap: dict | None = None
        self._told_about_tray = False
        self.setWindowTitle(APP_NAME)
        self.resize(560, 500)

        self.status = StatusTab(self.command)
        self.activity = ActivityTab()
        self.settings = SettingsTab()
        self.settings.saved.connect(lambda: self.command("reload"))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.status, "Status")
        self.tabs.addTab(self.activity, "Activity")
        self.tabs.addTab(self.settings, "Settings")
        self.setCentralWidget(self.tabs)

        self.tray = QSystemTrayIcon(tray_icon(None), self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu(self)
        self.summary = menu.addAction("Checking…")
        self.summary.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Open", self.open)
        self.charge_action: QAction = menu.addAction("Charge now", lambda: self.command("charge"))
        self.full_action: QAction = menu.addAction("Charge to 100% once", lambda: self.command("full"))
        self.pause_action: QAction = menu.addAction("Pause limit", self.status.pause.click)
        menu.addAction("Settings", lambda: self.open(self.settings))
        menu.addAction("Open full log", open_log_file)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_clicked)
        self.tray.messageClicked.connect(self.open)
        self.tray.show()

        bridge.snapshot.connect(self.show_state)
        bridge.event.connect(self.activity.add)
        bridge.alert.connect(
            lambda title, text: self.tray.showMessage(title, text, QSystemTrayIcon.Warning, 15000))
        self._sync_actions()

    def command(self, name: str) -> None:
        self.engine.call(name)

    def show_state(self, snap: dict) -> None:
        self._snap = snap
        configured = is_configured(self.engine.cfg)
        self.status.show_state(snap, configured)
        self.tray.setIcon(tray_icon(snap))
        text = status_text(snap) if configured else "Add your plug's details in Settings."
        percent = "?" if snap["percent"] is None else snap["percent"]
        self.tray.setToolTip(f"Battery {percent}%. {text}"[:127])
        self.summary.setText(f"Battery {percent}%, plug " + (
            "not responding" if snap["error"] else "on" if snap["plug_on"] else "off"))
        self._sync_actions()

    def _sync_actions(self) -> None:
        for action, button in ((self.charge_action, self.status.charge), (self.full_action, self.status.full),
                               (self.pause_action, self.status.pause)):
            action.setText(button.text())
            action.setEnabled(button.isEnabled())

    def open(self, tab: QWidget | None = None) -> None:
        if isinstance(tab, QWidget):
            self.tabs.setCurrentWidget(tab)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_clicked(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.open()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()
        if not self._told_about_tray:
            self._told_about_tray = True
            self.tray.showMessage(APP_NAME, "Still running here. Right-click the icon to quit.",
                                  QSystemTrayIcon.Information, 5000)

    def quit(self) -> None:
        answer = QMessageBox.question(
            self, "Quit Battery Plug Guard?",
            "Charging won't stop at your limit until you open the app again. The plug will be turned on.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.engine.call("quit").result(timeout=15)
        except Exception as exc:  # noqa: BLE001 - quit regardless
            self.engine.log.error("engine did not stop cleanly: %r", exc)
        self.tray.hide()
        QApplication.quit()


def show_running_app() -> bool:
    socket = QLocalSocket()
    socket.connectToServer(SERVER_NAME)
    if not socket.waitForConnected(1000):
        return False
    socket.write(b"show")
    socket.waitForBytesWritten(1000)
    return True


def main() -> int:
    background = "--background" in sys.argv[1:]
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("deba608.BatteryPlugGuard")
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(str(core.BASE / "assets" / "logo.ico")))
    app.setQuitOnLastWindowClosed(False)

    if not core.acquire_single_instance():
        if not background and not show_running_app():
            QMessageBox.warning(None, APP_NAME, "Battery Plug Guard is already running without its window. "
                                "Stop the BatteryPlugGuard task, then open the app again.")
        return 0

    cfg = core.load_config(core.CONFIG_PATH)
    logger = core.setup_logging(cfg.get("log_level", "INFO"))
    bridge = Bridge()
    engine = ge.GuardEngine(bridge.snapshot.emit, bridge.event.emit, bridge.alert.emit, logger)
    window = MainWindow(engine, bridge)
    window.winId()  # create the native window now, so it receives sleep messages while hidden

    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.newConnection.connect(lambda: (server.nextPendingConnection(), window.open()))
    server.listen(SERVER_NAME)

    engine.start()
    power_events = PowerEvents(engine, logger)
    app.installNativeEventFilter(power_events)
    if not background:
        window.open()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
