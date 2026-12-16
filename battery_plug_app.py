"""Battery Plug Guard desktop app: tray icon, status, power, health, activity and settings.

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
from datetime import date
from pathlib import Path

from PySide6.QtCore import (
    QAbstractNativeEventFilter, QEvent, QObject, QPointF, QRectF, Qt, QTimer, QUrl, Signal,
)
from PySide6.QtGui import (
    QAction, QColor, QDesktopServices, QFont, QFontMetricsF, QIcon, QPainter, QPainterPath, QPalette,
    QPen, QPixmap,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu, QMessageBox,
    QPushButton, QScrollArea, QSpinBox, QSystemTrayIcon, QTableWidget, QTableWidgetItem, QTabWidget,
    QToolTip, QVBoxLayout, QWidget,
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
    elif snap["game"] and snap["plug_on"]:
        text = f"Gaming mode for {snap['game']}. The charger stays on until you close it."
    elif snap["plug_on"] and not snap["ac"] and not snap["settling"]:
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


def watts_text(snap: dict) -> str:
    watts = snap["energy"] and snap["energy"]["watts"]
    return "–" if watts is None else f"{watts:.0f} W"


def nice_date(value: str | date) -> str:
    day = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{day.day} {day:%b %Y}"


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

        self.plug, self.power, self.watts, self.health, self.checked = (QLabel("–") for _ in range(5))
        self.refresh = QPushButton("Refresh")
        self.refresh.setToolTip("Check the laptop battery and smart plug now")
        self.refresh.clicked.connect(self.refresh_now)
        details = QFormLayout()
        details.setHorizontalSpacing(28)
        details.setVerticalSpacing(10)
        for name, value in (("Plug", self.plug), ("Charger", self.power),
                            ("Power use", self.watts), ("Battery health", self.health)):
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
        self.watts.setText(watts_text(snap))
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

    def wait_for_engine(self) -> None:
        """Block repeat clicks until the engine reports back."""
        for button in (self.charge, self.full, self.pause):
            button.setEnabled(False)

    def _refresh_age(self) -> None:
        if self._snap:
            self.checked.setText(ago(time.time() - self._snap["checked"]))


def big_label(text: str = "–") -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setPixelSize(40)
    font.setWeight(QFont.DemiBold)
    label.setFont(font)
    return label


class PowerTab(QWidget):
    def __init__(self):
        super().__init__()
        self.now = big_label()
        self.caption = QLabel("Waiting for the plug…")
        self.caption.setWordWrap(True)
        self.table = QTableWidget(2, 2)
        self.table.setHorizontalHeaderLabels(["Units (kWh)", "Cost"])
        self.table.setVerticalHeaderLabels(["Today", "This month"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.verticalHeader().setMinimumWidth(110)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setFixedHeight(114)
        for row in range(2):
            for column in range(2):
                item = QTableWidgetItem("–")
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(row, column, item)
        self.note = QLabel()
        self.note.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.addWidget(self.now)
        layout.addWidget(self.caption)
        layout.addSpacing(16)
        layout.addWidget(self.table)
        layout.addSpacing(8)
        layout.addWidget(self.note)
        layout.addStretch()

    def show_state(self, snap: dict) -> None:
        energy, rate = snap["energy"], snap["rate"]
        if energy:
            self.now.setText(watts_text(snap))
            self.caption.setText("Charger power right now")
        else:
            self.now.setText("–")
            self.caption.setText(
                "Can't reach the plug, so there are no readings right now." if snap["error"]
                else "No power readings in test mode." if snap["dry_run"]
                else "This plug doesn't report its power use.")
        for row, key in enumerate(("today_wh", "month_wh")):
            units = energy[key] / 1000 if energy else None
            self.table.item(row, 0).setText("–" if units is None else f"{units:.2f}")
            self.table.item(row, 1).setText(
                "–" if units is None or not rate else f"{snap['currency']}{units * rate:,.2f}")
        source = "Measured by the plug. Counts only what is plugged into it."
        self.note.setText(
            f"{source} Cost uses {snap['currency']}{rate:,.2f} per unit." if rate
            else f"{source} To see the cost, add your electricity rate in Settings.")


class HealthChart(QWidget):
    """Battery health over time. Days are spaced by date, so gaps stay visible."""

    def __init__(self):
        super().__init__()
        self.points: list[tuple[date, float]] = []
        self._hover: int | None = None
        self.setMinimumHeight(190)
        self.setMouseTracking(True)

    def show_points(self, points: list[tuple[date, float]]) -> None:
        self.points = points
        self._hover = None
        if points:
            self.setAccessibleName(
                f"Battery health from {points[0][1]:.0f}% on {nice_date(points[0][0])} "
                f"to {points[-1][1]:.0f}% on {nice_date(points[-1][0])}")
        self.update()

    def _area(self) -> QRectF:
        return QRectF(44, 10, self.width() - 60, self.height() - 40)

    def _bounds(self) -> tuple[int, int]:
        low = int(min(value for _, value in self.points) // 10 * 10)
        high = max(100, int(-(-max(value for _, value in self.points) // 10) * 10))
        return max(0, min(low, high - 20)), high

    def _positions(self) -> list[QPointF]:
        area, (low, high) = self._area(), self._bounds()
        first = self.points[0][0]
        days = max(1, (self.points[-1][0] - first).days)
        return [QPointF(area.left() + area.width() * (day - first).days / days,
                        area.bottom() - area.height() * (value - low) / (high - low))
                for day, value in self.points]

    def paintEvent(self, _event) -> None:
        if len(self.points) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        ink = self.palette().windowText().color()
        grid, quiet = QColor(ink), QColor(ink)
        grid.setAlphaF(0.15)
        quiet.setAlphaF(0.75)
        area, (low, high) = self._area(), self._bounds()
        step = 10 if high - low <= 50 else 20
        for level in range(low, high + 1, step):
            y = area.bottom() - area.height() * (level - low) / (high - low)
            painter.setPen(QPen(grid, 1))
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            painter.setPen(quiet)
            painter.drawText(QRectF(0, y - 10, 36, 20), Qt.AlignRight | Qt.AlignVCenter, f"{level}%")
        below = QRectF(area.left(), area.bottom() + 8, area.width(), 20)
        painter.drawText(below, Qt.AlignLeft | Qt.AlignTop, nice_date(self.points[0][0]))
        painter.drawText(below, Qt.AlignRight | Qt.AlignTop, nice_date(self.points[-1][0]))

        line = self.palette().color(QPalette.Accent)
        positions = self._positions()
        painter.setPen(QPen(line, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(positions)
        marked = positions[-1] if self._hover is None else positions[self._hover]
        painter.setPen(QPen(self.palette().window().color(), 2))
        painter.setBrush(line)
        painter.drawEllipse(marked, 5, 5)

    def mouseMoveEvent(self, event) -> None:
        if len(self.points) < 2:
            return
        x = event.position().x()
        positions = self._positions()
        self._hover = min(range(len(positions)), key=lambda i: abs(positions[i].x() - x))
        day, value = self.points[self._hover]
        QToolTip.showText(event.globalPosition().toPoint(), f"{nice_date(day)}: {value:.1f}%", self)
        self.update()

    def leaveEvent(self, _event) -> None:
        self._hover = None
        self.update()


class HealthTab(QWidget):
    def __init__(self):
        super().__init__()
        self._shown = None
        self.now = big_label()
        self.caption = QLabel("Reading the battery…")
        self.chart = HealthChart()
        self.waiting = QLabel()
        self.waiting.setWordWrap(True)
        self.cycles = QLabel("–")
        details = QFormLayout()
        details.setHorizontalSpacing(28)
        details.addRow("Estimated cycles", self.cycles)
        note = QLabel("Windows estimates health, so it can move by several percent from day to day. "
                      "Watch the trend over months. One cycle is 100% of battery use, added up.")
        note.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.addWidget(self.now)
        layout.addWidget(self.caption)
        layout.addSpacing(12)
        layout.addWidget(self.chart, 1)
        layout.addWidget(self.waiting)
        layout.addSpacing(8)
        layout.addLayout(details)
        layout.addWidget(note)
        layout.addStretch()
        self.chart.hide()

    def show_state(self, snap: dict) -> None:
        self.cycles.setText(f"{snap['cycles']:.1f} since {nice_date(snap['cycles_since'])}")
        if not snap["health"]:
            return
        full, design = snap["health"]
        key = (snap["health"], date.today())
        if key == self._shown:
            return
        self._shown = key
        self.now.setText(f"{full / design:.0%}")
        self.caption.setText(f"Holds {full:,} of its original {design:,} mWh")
        rows = ge.load_health()
        self.chart.show_points([(date.fromisoformat(day), 100 * f / d) for day, f, d in rows])
        self.chart.setVisible(len(rows) > 1)
        self.waiting.setVisible(len(rows) < 14)
        self.waiting.setText(
            "The chart appears after a second day of readings." if len(rows) < 2
            else f"{len(rows)} days recorded so far. The trend becomes useful after a few weeks.")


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
        self.games = QListWidget()
        self.games.setFixedHeight(84)
        self.games.setSelectionMode(QAbstractItemView.ExtendedSelection)
        add_game = QPushButton("Add game…")
        add_game.clicked.connect(self.add_games)
        self.remove_game = QPushButton("Remove")
        self.remove_game.setEnabled(False)
        self.remove_game.clicked.connect(self.remove_games)
        self.games.itemSelectionChanged.connect(
            lambda: self.remove_game.setEnabled(bool(self.games.selectedItems())))
        game_buttons = QVBoxLayout()
        game_buttons.addWidget(add_game)
        game_buttons.addWidget(self.remove_game)
        game_buttons.addStretch()
        game_row = QHBoxLayout()
        game_row.addWidget(self.games, 1)
        game_row.addLayout(game_buttons)
        self.rate = QDoubleSpinBox()
        self.rate.setRange(0, 1000)
        self.rate.setDecimals(2)
        self.rate.setMaximumWidth(140)
        self.rate.setSpecialValueText("Not set")
        self.dry_run = QCheckBox("Test mode: record what would happen without switching the plug")

        form = QFormLayout()
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(10)
        form.addRow("Stop charging at", self.off_at)
        form.addRow("Start charging at", self.on_at)
        form.addRow(protect_row)
        form.addRow("Keep charging while\nthese games run", game_row)
        form.addRow("Electricity rate per unit", self.rate)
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

        page = QWidget()
        form.setContentsMargins(24, 20, 24, 12)
        page.setLayout(form)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(page)
        footer.setContentsMargins(24, 8, 24, 20)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll, 1)
        layout.addLayout(footer)
        # The wheel should scroll the page, not change a limit the pointer passes over.
        for box in (self.off_at, self.on_at, self.protect, self.rate):
            box.setFocusPolicy(Qt.StrongFocus)
            box.installEventFilter(self)
        self.load()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Wheel and not watched.hasFocus():
            event.ignore()
            return True
        return super().eventFilter(watched, event)

    def add_games(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose your games", "", "Programs (*.exe)")
        have = {name.lower() for name in self._game_names()}
        for name in (Path(path).name for path in paths):
            if name.lower() not in have:
                have.add(name.lower())
                self.games.addItem(name)
        if paths:
            self.result.setText("Save settings to use the new list.")

    def remove_games(self) -> None:
        for item in self.games.selectedItems():
            self.games.takeItem(self.games.row(item))
        self.result.setText("Save settings to use the new list.")

    def _game_names(self) -> list[str]:
        return [self.games.item(i).text() for i in range(self.games.count())]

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
        self.games.clear()
        self.games.addItems([str(app) for app in cfg["gaming"]["apps"]])
        self.rate.setPrefix(str(cfg["power"]["currency"]))
        self.rate.setValue(float(cfg["power"]["rate"] or 0))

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
        cfg["gaming"]["apps"] = self._game_names()
        cfg["power"]["rate"] = round(self.rate.value(), 2)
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
        self.setWindowTitle(f"{APP_NAME} {core.__version__}")
        self.resize(580, 560)

        self.status = StatusTab(self.command)
        self.power = PowerTab()
        self.health = HealthTab()
        self.activity = ActivityTab()
        self.settings = SettingsTab()
        self.settings.saved.connect(lambda: self.command("reload"))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.status, "Status")
        self.tabs.addTab(self.power, "Power")
        self.tabs.addTab(self.health, "Health")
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
        if name in ("charge", "full", "pause", "resume"):
            self.status.wait_for_engine()
            self._sync_actions()
        self.engine.call(name)

    def show_state(self, snap: dict) -> None:
        self._snap = snap
        configured = is_configured(self.engine.cfg)
        self.status.show_state(snap, configured)
        self.power.show_state(snap)
        self.health.show_state(snap)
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
