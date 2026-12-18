"""Battery Plug Guard desktop app: tray icon, status, power, health, activity and settings.

    pythonw battery_plug_app.py               open the window
    pythonw battery_plug_app.py --background  start in the tray (used at login)
    BatteryPlugGuard.exe --self-test FILE     check a build, without switching the plug
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import re
import sys
import threading
import time
import winreg
import winsound
from ctypes import wintypes
from datetime import date
from pathlib import Path

from PySide6.QtCore import (
    QAbstractNativeEventFilter, QEasingCurve, QEvent, QObject, QPointF, QRectF, Qt, QTimer, QUrl,
    QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QAction, QColor, QDesktopServices, QFont, QFontMetricsF, QIcon, QKeySequence, QLinearGradient, QPainter,
    QPainterPath, QPalette, QPen, QPixmap, QPolygonF, QShortcut,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QListWidget, QMenu, QMessageBox, QPushButton, QScrollArea,
    QSystemTrayIcon, QTableWidget, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget,
)

import battery_plug_guard as core
import guard_engine as ge
from mac_dialogs import Popover, ask
from mac_effects import Motion, SmoothScrollArea, animations_enabled
from mac_ui import (
    MARGIN, DoubleSpinBox, Group, MacWindow, SidebarPages, SpinBox, Switch, apply_style, footnote,
    heading_label, mac_menu, muted_label, note_label, ui_font, value_label,
)

APP_NAME = "Battery Plug Guard"
SERVER_NAME = "BatteryPlugGuardApp"
GREEN, GREY, RED = "#34C759", "#8E8E93", "#FF453A"
EMAIL_PLACEHOLDERS = ("", "you@example.com", "your-tapo-account-email@example.com")

WM_QUERYENDSESSION, WM_POWERBROADCAST = 0x0011, 0x0218
PBT_APMSUSPEND, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x0004, 0x0007, 0x0012


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "BatteryPlugGuard"


def starts_at_sign_in() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_NAME)
            return True
    except FileNotFoundError:
        return False


def set_start_at_sign_in(enabled: bool) -> None:
    """For the .exe. The source version uses install_task.ps1 instead."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --background')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def _section(cfg: dict, name: str) -> dict:
    value = cfg.get(name) if isinstance(cfg, dict) else None
    return value if isinstance(value, dict) else {}


def is_configured(cfg: dict) -> bool:
    plug = _section(cfg, "plug")
    return plug.get("username") not in EMAIL_PLACEHOLDERS and bool(plug.get("password"))


def _whole(value, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _number(value, default: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def status_text(snap: dict) -> str:
    if snap.get("config_error"):
        return snap["config_error"]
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


# ---------------------------------------------------------------- drawing ----
def taskbar_is_light() -> bool:
    """The taskbar has its own light or dark setting, separate from app windows."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "SystemUsesLightTheme")[0])
    except OSError:
        return False


def battery_colour(snap: dict, ink: QColor) -> QColor:
    """The same meaning everywhere: red needs attention, grey is paused, green is charging."""
    if snap["error"]:
        return QColor(RED)
    if snap["mode"] == ge.PAUSED:
        return QColor(GREY)
    if snap["charging"]:
        return QColor(GREEN)
    if snap["percent"] is not None and snap["percent"] <= 20:
        return QColor(RED)
    return QColor(ink)


def bolt_shape(centre: QPointF, height: float) -> QPolygonF:
    points = ((0.12, -0.5), (-0.32, 0.08), (-0.03, 0.08), (-0.12, 0.5), (0.32, -0.08), (0.03, -0.08))
    return QPolygonF([QPointF(centre.x() + x * height, centre.y() + y * height) for x, y in points])


# ---------------------------------------------------------------- widgets ----
def scroll_page() -> tuple[QScrollArea, QWidget, QVBoxLayout]:
    """A transparent scrolling page with consistent outer margins."""
    page = QWidget()
    page.setObjectName("page")
    layout = QVBoxLayout(page)
    layout.setContentsMargins(MARGIN, 4, MARGIN, MARGIN)
    layout.setSpacing(8)
    scroll = SmoothScrollArea()
    scroll.setWidget(page)
    return scroll, page, layout


def outer_layout(tab: QWidget, scroll: QScrollArea) -> QVBoxLayout:
    outer = QVBoxLayout(tab)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)
    outer.addWidget(scroll, 1)
    return outer


def separator_line() -> QFrame:
    line = QFrame()
    line.setObjectName("separator")
    line.setFixedHeight(1)
    return line


class StatRow:
    """One number in a group: what it is on the left, with small print below, and the value right."""

    def __init__(self, group: Group, name: str):
        self.name = name
        self.value = value_label()
        self.caption = note_label()
        self.caption.hide()
        group.row(name, self.value, note=self.caption)

    def set(self, value: str, caption: str = "") -> None:
        self.value.setText(value)
        self.caption.setText(caption)
        self.caption.setVisible(bool(caption))

    def reset(self) -> None:
        self.set("–")


class EmptyList(QListWidget):
    """A list that says what to add while it is empty."""

    def __init__(self, placeholder: str):
        super().__init__()
        self.setObjectName("field")
        self.placeholder = placeholder
        self.setAccessibleDescription(placeholder)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.count():
            return
        painter = QPainter(self.viewport())
        colour = self.palette().color(QPalette.PlaceholderText)
        if not colour.isValid() or colour == self.palette().color(QPalette.Base):
            colour = self.palette().windowText().color()
            colour.setAlphaF(0.55)
        painter.setPen(colour)
        painter.drawText(self.viewport().rect().adjusted(16, 10, -16, -10),
                         Qt.AlignCenter | Qt.TextWordWrap, self.placeholder)
        painter.end()


def verdict_tone(label: str) -> str:
    if label in ("WORKING", "STABLE", "IMPROVING"):
        return "good"
    if label in ("MOSTLY WORKING", "CHECK READING", "DECLINING SLOWLY"):
        return "warn"
    if label == "NOT WORKING":
        return "bad"
    return "neutral"


def paint_badge(label: QLabel, text: str, tone: str) -> None:
    """Set a verdict badge; the style sheet colours it by meaning, in light and dark."""
    label.setObjectName("badge")
    label.setProperty("tone", tone)
    label.setText(text)
    label.style().unpolish(label)
    label.style().polish(label)


# ------------------------------------------------------------------- tray ----
def tray_pixmap(size: int, label: str, level: float, fill: QColor, ink: QColor) -> QPixmap:
    """One frame of the tray battery. An empty label draws the charging bolt."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    height = round(size * 0.66)
    nub = max(1.0, size * 0.06)
    body = QRectF(0, (size - height) // 2, size - nub - max(1.0, size * 0.04), height)
    shell = QColor(ink)
    shell.setAlphaF(0.4)
    painter.setBrush(shell)
    painter.drawRoundedRect(QRectF(size - nub, body.center().y() - height * 0.18, nub, height * 0.36),
                            nub / 2, nub / 2)
    outline = QPainterPath()
    outline.addRoundedRect(body, height * 0.32, height * 0.32)
    painter.fillPath(outline, shell)
    filled = QRectF(body.left(), body.top(), body.width() * max(0.0, min(100.0, level)) / 100, height)
    painter.save()
    painter.setClipPath(outline)
    painter.fillRect(filled, fill)
    painter.restore()

    font = QFont("Segoe UI")
    font.setPixelSize(max(7, round(size * (0.44 if len(label) > 2 else 0.58))))
    font.setWeight(QFont.Bold)
    painter.setFont(font)
    metrics = QFontMetricsF(font)
    start = QPointF(body.center().x() - metrics.horizontalAdvance(label) / 2,
                    body.center().y() + metrics.capHeight() / 2)
    on_fill = QColor("#000000") if fill.lightnessF() > 0.45 and fill != QColor(RED) else QColor("#FFFFFF")
    # One colour for the whole label: splitting it at the fill's edge is unreadable this small.
    colour = on_fill if level >= 45 else ink
    if label:
        digits = QPainterPath()  # drawn as a shape, because text gets colour fringes on a transparent icon
        digits.addText(start, font, label)
        painter.fillPath(digits, colour)
    else:
        painter.setBrush(colour)
        painter.drawPolygon(bolt_shape(body.center(), height * 0.86))
    painter.end()
    return pixmap


def tray_icon(snap: dict | None, level: float | None = None, bolt: bool = False,
              fill: QColor | None = None, light: bool | None = None) -> QIcon:
    ink = QColor("#000000" if (taskbar_is_light() if light is None else light) else "#FFFFFF")
    percent = snap["percent"] if snap else None
    if snap and snap["error"]:
        label = "!"
    else:
        label = "" if bolt else "–" if percent is None else str(percent)
    colour = fill or (battery_colour(snap, ink) if snap else QColor(GREY))
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48):  # drawn at each size, because scaling blurs the digits
        icon.addPixmap(tray_pixmap(size, label, (percent or 0) if level is None else level, colour, ink))
    return icon


class TrayBattery(QObject):
    """Keeps the tray icon current and plays its short animations.

    start   the bolt appears while the battery fills, then settles at its level
    pulse   while charging, the fill runs up to full and back every few seconds
    stop    green fades back to the normal colour
    """
    LENGTH = {"start": 1.8, "pulse": 1.4, "stop": 0.6}
    PULSE_EVERY_MS = 8000

    def __init__(self, tray: QSystemTrayIcon):
        super().__init__(tray)
        self._tray = tray
        self._snap: dict | None = None
        self._kind, self._began = "", 0.0
        self._frames = QTimer(self)
        self._frames.setInterval(60)
        self._frames.timeout.connect(self._draw_frame)
        self._pulse = QTimer(self)
        self._pulse.setInterval(self.PULSE_EVERY_MS)
        self._pulse.timeout.connect(lambda: self._play("pulse"))

    @staticmethod
    def _is_charging(snap: dict | None) -> bool:
        return bool(snap and snap["charging"] and not snap["error"])

    def show_state(self, snap: dict) -> None:
        before, now = self._is_charging(self._snap), self._is_charging(snap)
        self._snap = snap
        if now and not before:
            self._play("start")
        elif before and not now:
            self._play("stop")
        if now and animations_enabled():
            if not self._pulse.isActive():
                self._pulse.start()
        else:
            self._pulse.stop()
        if not self._frames.isActive():
            self._tray.setIcon(tray_icon(snap))

    def _play(self, kind: str) -> None:
        if not animations_enabled() or (kind == "pulse" and self._frames.isActive()):
            return
        self._kind, self._began = kind, time.monotonic()
        self._frames.start()

    def _draw_frame(self) -> None:
        progress = (time.monotonic() - self._began) / self.LENGTH[self._kind]
        if progress >= 1 or self._snap is None:
            self._frames.stop()
            self._tray.setIcon(tray_icon(self._snap))
            return
        self._tray.setIcon(self.frame(self._snap, self._kind, progress))

    @staticmethod
    def frame(snap: dict, kind: str, progress: float, light: bool | None = None) -> QIcon:
        percent = snap["percent"] or 0
        ease = QEasingCurve(QEasingCurve.InOutCubic).valueForProgress
        if kind == "start":
            level = 100 * ease(progress / 0.6) if progress < 0.6 else \
                100 - (100 - percent) * ease((progress - 0.6) / 0.4)
            return tray_icon(snap, level=level, bolt=True, light=light)
        if kind == "pulse":
            return tray_icon(snap, level=percent + (100 - percent) * math.sin(math.pi * progress), light=light)
        ink = QColor("#000000" if (taskbar_is_light() if light is None else light) else "#FFFFFF")
        return tray_icon(snap, fill=blend(QColor(GREEN), battery_colour(snap, ink), ease(progress)), light=light)


# ---------------------------------------------------------------- widgets ----
class BatteryGauge(QWidget):
    """An iOS-style battery: rounded shell, right-hand nub, fill and percentage inside."""

    BODY_HEIGHT = 84

    def __init__(self):
        super().__init__()
        self.percent: int | None = None
        self.on_at, self.off_at = 30, 80
        self._snap: dict | None = None
        self._level = 0.0    # the drawn level, which glides towards the real one
        self._glint = -1.0   # position of the charging highlight, or -1 when hidden
        self._glide = QVariantAnimation(self)
        self._glide.setDuration(700)
        self._glide.setEasingCurve(QEasingCurve.OutCubic)
        self._glide.valueChanged.connect(self._move_level)
        self._shine = QVariantAnimation(self)
        self._shine.setDuration(2600)
        self._shine.setLoopCount(-1)
        self._shine.setStartValue(0.0)
        self._shine.setEndValue(1.0)
        self._shine.valueChanged.connect(self._move_glint)
        self.setFixedHeight(122)
        self.setMinimumWidth(300)

    def show_state(self, snap: dict) -> None:
        self.percent = snap["percent"]
        self.on_at, self.off_at = snap["on_at"], snap["off_at"]
        first, self._snap = self._snap is None, snap
        target = float(self.percent or 0)
        self._glide.stop()
        if first or not self.isVisible() or not animations_enabled():
            self._level = target
        elif self._level != target:
            self._glide.setStartValue(self._level)
            self._glide.setEndValue(target)
            self._glide.start()
        self._sync_shine()
        level = "unknown" if self.percent is None else f"{self.percent}%"
        self.setAccessibleName(f"Battery {level}")
        self.update()

    def _move_level(self, value: float) -> None:
        self._level = value
        self.update()

    def _move_glint(self, value: float) -> None:
        self._glint = value
        self.update()

    def _is_charging(self) -> bool:
        return bool(self._snap and self._snap["charging"] and not self._snap["error"])

    def _sync_shine(self) -> None:
        """Run the highlight only while charging and on screen."""
        if self._is_charging() and self.isVisible() and animations_enabled():
            if self._shine.state() != QVariantAnimation.State.Running:
                self._shine.start()
        else:
            self._shine.stop()
            self._glint = -1.0

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.percent and animations_enabled():
            self._glide.stop()
            self._glide.setStartValue(0.0)
            self._glide.setEndValue(float(self.percent))
            self._glide.start()
        self._sync_shine()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_shine()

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
        painter.setPen(QPen(shell, 3.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(body, body_radius, body_radius)

        inner = body.adjusted(8, 8, -8, -8)
        fill_width = inner.width() * max(0.0, min(100.0, self._level)) / 100.0
        fill_path = QPainterPath()
        if fill_width > 0:
            fill_radius = min(inner.height() * 0.24, fill_width / 2.0)
            fill_path.addRoundedRect(QRectF(inner.left(), inner.top(), fill_width, inner.height()),
                                     fill_radius, fill_radius)
            fill = battery_colour(self._snap, ink) if self._snap else QColor(ink)
            painter.fillPath(fill_path, fill)
            if self._glint >= 0:
                band = inner.width() * 0.28
                x = inner.left() - band + (fill_width + band) * min(1.0, self._glint / 0.6)
                glow = QLinearGradient(x, 0, x + band, 0)
                for stop, alpha in ((0.0, 0), (0.5, 110), (1.0, 0)):
                    glow.setColorAt(stop, QColor(255, 255, 255, alpha))
                painter.fillPath(fill_path, glow)

        # Percentage sits inside the battery; where the fill passes behind it, the digits invert.
        font = ui_font(44, QFont.Bold)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        digits = "–" if self.percent is None else str(self.percent)
        bolt_height = 34.0
        bolt_room = bolt_height * 0.64 + 8 if self._is_charging() else 0.0
        left = body.center().x() - (metrics.horizontalAdvance(digits) + bolt_room) / 2.0
        baseline = QPointF(left, body.center().y() + metrics.capHeight() / 2.0)
        bolt = bolt_shape(QPointF(left + metrics.horizontalAdvance(digits) + 8 + bolt_height * 0.32,
                                  body.center().y()), bolt_height)

        def draw_label(colour: QColor) -> None:
            painter.setPen(colour)
            painter.drawText(baseline, digits)
            if bolt_room:
                painter.setPen(Qt.NoPen)
                painter.setBrush(colour)
                painter.drawPolygon(bolt)

        draw_label(ink)
        if fill_width > 0:
            on_fill = QColor(window) if fill == ink else QColor("#0A0A0A")
            painter.save()
            painter.setClipPath(fill_path)
            draw_label(on_fill)
            painter.restore()

        # The charging limits stay visible as quiet ticks below the battery.
        marker = QColor(ink)
        marker.setAlphaF(0.65)
        painter.setFont(ui_font(12))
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
        self.message.setFont(ui_font(15, QFont.DemiBold))

        self.plug, self.power, self.watts, self.health, self.checked = (value_label() for _ in range(5))
        self.refresh = QPushButton("Refresh")
        self.refresh.setToolTip("Check the laptop battery and smart plug now")
        self.refresh.clicked.connect(self.refresh_now)
        details = Group()
        for name, value in (("Plug", self.plug), ("Charger", self.power),
                            ("Power use", self.watts), ("Battery health", self.health)):
            details.row(name, value)
        details.row("Last check", self.checked, self.refresh)

        self.charge = QPushButton()
        self.full = QPushButton("Charge to 100% once")
        self.full.setToolTip("Charge to 100% once, even if the battery is above your stop limit")
        self.pause = QPushButton()
        self.charge.clicked.connect(
            lambda: command("off" if self._snap and self._snap["plug_on"] else "charge"))
        self.full.clicked.connect(lambda: command("full"))
        self.pause.clicked.connect(
            lambda: command("pause" if self._snap and self._snap["mode"] == ge.AUTO else "resume"))
        buttons = QHBoxLayout()
        for button in (self.pause, self.full, self.charge):  # the main button goes last, on the right
            button.setEnabled(False)
            buttons.addWidget(button)
        buttons.insertStretch(1)
        self.refresh.setEnabled(False)
        self.charge.setText("Turn charger on")
        self.charge.setObjectName("primaryButton")
        self.pause.setText("Pause limit")
        buttons.setSpacing(8)

        status_card = Group()
        status = QVBoxLayout()
        status.setContentsMargins(0, 8, 0, 5)
        status.setSpacing(10)
        status.addWidget(self.gauge)
        status.addWidget(self.message)
        status_card.add(status)
        scroll, page, layout = scroll_page()
        layout.addWidget(status_card)
        layout.addSpacing(8)
        layout.addWidget(details)
        layout.addStretch()
        outer = outer_layout(self, scroll)
        buttons.setContentsMargins(MARGIN, 12, MARGIN, 16)
        outer.addWidget(separator_line())
        outer.addLayout(buttons)

        timer = QTimer(self)
        timer.timeout.connect(self._refresh_age)
        timer.start(1000)

    def refresh_now(self) -> None:
        """Ask the engine to re-read the laptop battery and smart plug link now."""
        if self._checking:
            return
        self.show_checking()
        self._command("check")

    def show_checking(self) -> None:
        self._checking = True
        self.refresh.setEnabled(False)
        self.refresh.setText("Checking…")
        self.message.setText("Checking the laptop battery and smart plug…")

    def show_state(self, snap: dict, configured: bool) -> None:
        self._snap = snap
        self._checking = False
        self.refresh.setText("Refresh")
        self.refresh.setEnabled(configured)
        self.gauge.show_state(snap)
        self.message.setText(status_text(snap) if configured else "Add your plug's details in Settings to start.")
        if snap.get("config_error"):
            self.plug.setText("–")
        elif snap["error"]:
            self.plug.setText("Not responding")
        else:
            self.plug.setText(("On" if snap["plug_on"] else "Off")
                              + (" (through the TP-Link cloud)" if snap.get("cloud") else ""))
        self.power.setText("Connected" if snap["ac"] else "Not connected")
        self.watts.setText(watts_text(snap))
        if snap["health"]:
            full, design = snap["health"]
            self.health.setText(f"{full / design:.0%} ({full:,} of {design:,} mWh)")
        percent = snap["percent"] or 0
        if snap["plug_on"]:
            self.charge.setText("Turn charger off")
            allowed = percent > snap["on_at"]
            hint = (f"Stops charging now. Charging starts again at {snap['on_at']}%." if allowed
                    else f"The battery is at or below {snap['on_at']}%, so it needs to charge.")
        else:
            self.charge.setText("Turn charger on")
            allowed = percent < snap["off_at"]
            hint = (f"Charges to {snap['off_at']}% now." if allowed
                    else f"The battery is already at {snap['off_at']}% or more. Use Charge to 100% once.")
        broken = bool(snap["error"] or snap.get("config_error"))
        self.charge.setEnabled(configured and not broken and allowed)
        self.charge.setToolTip(hint)
        self.full.setEnabled(configured and not broken and snap["mode"] != ge.FULL)
        self.pause.setEnabled(configured and not broken)
        self.pause.setText("Pause limit" if snap["mode"] == ge.AUTO else "Resume limit")
        self.pause.setToolTip(
            "Stop the automatic charge limit until you resume" if snap["mode"] == ge.AUTO
            else "Turn the automatic charge limit back on")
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
    label.setFont(ui_font(38, QFont.DemiBold))
    return label


class PowerTab(QWidget):
    def __init__(self):
        super().__init__()
        self.now = big_label()
        self.caption = muted_label("Waiting for the plug…")
        usage = Group()
        self._cells = []
        for name in ("", "Today", "This month"):
            line = QHBoxLayout()
            line.setSpacing(0)
            line.addWidget(QLabel(name), 1)
            cells = [value_label(text) for text in (("–", "–") if name else ("Units (kWh)", "Cost"))]
            for cell in cells:
                cell.setFixedWidth(130)
                line.addWidget(cell)
            usage.add(line)
            if name:
                self._cells.append(cells)
        self.note = muted_label()

        reading = QVBoxLayout()
        reading.setSpacing(0)
        reading.addWidget(self.now)
        reading.addWidget(self.caption)
        card = Group()
        card.add(reading)
        self.note.setObjectName("noteLabel")
        footnote(self.note)
        scroll, page, layout = scroll_page()
        layout.addWidget(card)
        layout.addWidget(heading_label("Energy and cost"))
        layout.addWidget(usage)
        layout.addWidget(self.note)
        layout.addStretch()
        outer_layout(self, scroll)

    def show_state(self, snap: dict) -> None:
        energy, rate = snap["energy"], snap["rate"]
        if energy:
            self.now.setText(watts_text(snap))
            self.caption.setText("Charger power right now")
        else:
            self.now.setText("–")
            self.caption.setText(
                "Fix the settings problem first to see power readings." if snap.get("config_error")
                else "Can't reach the plug, so there are no readings right now." if snap["error"]
                else "No power readings in test mode." if snap["dry_run"]
                else "No power readings while connected through the TP-Link cloud." if snap.get("cloud")
                else "This plug doesn't report its power use.")
        for row, key in enumerate(("today_wh", "month_wh")):
            units = energy[key] / 1000 if energy else None
            self._cells[row][0].setText("–" if units is None else f"{units:.2f}")
            self._cells[row][1].setText(
                "–" if units is None or not rate else f"{snap['currency']}{units * rate:,.2f}")
        source = "Measured by the plug. Counts only what is plugged into it."
        self.note.setText(
            f"{source} Cost uses {snap['currency']}{rate:,.2f} per kWh." if rate
            else f"{source} To see the cost, add your electricity rate in Settings.")


class HealthChart(QWidget):
    """Battery health over time. Days are spaced by date, so gaps stay visible."""

    def __init__(self):
        super().__init__()
        self.points: list[tuple[date, float]] = []
        self._hover: int | None = None
        self._reveal = Motion(self, lambda _value: self.update(), 900)
        self._reveal.jump(1.0)
        self.setMinimumHeight(200)
        self.setMouseTracking(True)

    def show_points(self, points: list[tuple[date, float]]) -> None:
        self.points = points
        self._hover = None
        if points:
            self.setAccessibleName(
                f"Battery health from {points[0][1]:.0f}% on {nice_date(points[0][0])} "
                f"to {points[-1][1]:.0f}% on {nice_date(points[-1][0])}")
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reveal.go(1.0, 0.0)  # draw the line in from the left

    def _area(self) -> QRectF:
        return QRectF(44, 14, self.width() - 52, self.height() - 44)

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
        shown = area.adjusted(-4, -8, 0, 4)
        shown.setWidth((area.width() + 12) * self._reveal.value)
        painter.setClipRect(shown)
        under = QPainterPath(QPointF(positions[0].x(), area.bottom()))
        for point in positions:
            under.lineTo(point)
        under.lineTo(positions[-1].x(), area.bottom())
        fade = QLinearGradient(0, min(point.y() for point in positions), 0, area.bottom())
        for stop, alpha in ((0.0, 0.32), (1.0, 0.02)):
            tint = QColor(line)
            tint.setAlphaF(alpha)
            fade.setColorAt(stop, tint)
        painter.fillPath(under, fade)
        if self._hover is not None:
            x = positions[self._hover].x()
            painter.setPen(QPen(quiet, 1))
            painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
        painter.setPen(QPen(line, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolyline(positions)
        marked = positions[-1] if self._hover is None else positions[self._hover]
        painter.setPen(QPen(self.palette().base().color(), 2))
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


def report_summary(text: str) -> str:
    """Pick the routine and battery-effect verdicts out of the markdown report."""
    lines = []
    for line in text.splitlines():
        if line.startswith("- **Routine:") or line.startswith("- **Battery effect:"):
            lines.append(line[2:].replace("**", ""))
    return "\n".join(lines) if lines else "Open the full report for details."


class HealthTab(QWidget):
    show_report_requested = Signal()

    def __init__(self, command):
        super().__init__()
        self._shown = None
        self._report_key = None
        self._command = command
        self.now = big_label()
        self.caption = muted_label("Reading the battery…")
        self.chart = HealthChart()
        self.waiting = muted_label("")
        self.cycles = value_label()
        self.reset_cycles = QPushButton("Reset cycle count")
        self.reset_cycles.setToolTip(
            "Start counting cycles from zero, for example after replacing the battery")
        self.reset_cycles.clicked.connect(self.reset_cycle_count)
        note = note_label(
            "Windows estimates health, so it can move by several percent from day to day. "
            "Watch the trend over months. One cycle is 100% of battery use, added up.")

        footnote(note)
        reading = QVBoxLayout()
        reading.setSpacing(2)
        reading.addWidget(self.now)
        reading.addWidget(self.caption)
        reading.addWidget(self.chart, 1)
        reading.addWidget(self.waiting)
        overview = Group()
        overview.add(reading)
        overview.row("Battery cycles", self.cycles, self.reset_cycles)

        self.report = QLabel("Preparing the daily report…")
        self.report.setWordWrap(True)
        self.report.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.report.setAccessibleName("Daily health report summary")
        self.view_report = QPushButton("View daily report")
        self.view_report.setObjectName("primaryButton")
        self.view_report.setMinimumWidth(140)
        self.view_report.setToolTip("Open the full daily report inside the app")
        self.view_report.clicked.connect(self.show_report_requested.emit)
        report_buttons = QHBoxLayout()
        report_buttons.setSpacing(8)
        report_buttons.addStretch()
        report_buttons.addWidget(self.view_report)
        report_card = Group()
        report_card.add(self.report)
        report_card.add(report_buttons)

        scroll, page, layout = scroll_page()
        layout.addWidget(overview)
        layout.addWidget(note)
        layout.addWidget(heading_label("Daily report"))
        layout.addWidget(report_card)
        layout.addStretch()
        outer_layout(self, scroll)
        self.chart.hide()
        self._refresh_report()

    def _refresh_report(self) -> None:
        try:
            text = ge.write_report()
        except Exception as exc:  # noqa: BLE001 - keep the tab usable
            self.report.setText(f"Couldn't write the daily report: {exc}")
            return
        self.report.setText(report_summary(text))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_report()

    def reset_cycle_count(self) -> None:
        if ask(self, "Reset cycle count?",
               "Start the estimated cycle count from zero? Do this after replacing the battery.", "Reset"):
            self._report_key = None
            self._command("reset_cycles")

    def show_state(self, snap: dict) -> None:
        self.cycles.setText(f"{snap['cycles']:.1f} since {nice_date(snap['cycles_since'])}")
        report_key = (bool(snap.get("health")), date.today(), snap.get("cycles_since"))
        if report_key != self._report_key:
            self._report_key = report_key
            self._refresh_report()
        health = snap.get("health")
        if not health:
            self._shown = None
            self.now.setText("–")
            self.caption.setText("No battery health reading yet")
            self.chart.hide()
            self.waiting.hide()
            return
        full, design = health
        key = (health, date.today())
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


class ReportTab(QWidget):
    """The daily charging and battery-health report, readable without leaving the app."""

    def __init__(self):
        super().__init__()
        self._key = None
        self._facts = None

        self.generated = muted_label("Preparing the report…")
        self.generated.setAccessibleName("Report status")
        self.refresh = QPushButton("Refresh")
        self.refresh.setMinimumWidth(90)
        self.refresh.setToolTip("Reload the report from the saved daily and health data")
        self.refresh.clicked.connect(self.refresh_report)
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self.generated, 1)
        header.addWidget(self.refresh)

        # Verdicts are the first thing to see.
        self.routine_badge, self.routine_text = QLabel("–"), muted_label("No data yet.")
        self.routine_badge.setAccessibleName("Routine verdict")
        self.routine_text.setAccessibleName("Routine verdict details")
        self.health_badge, self.health_text = QLabel("–"), muted_label("No data yet.")
        self.health_badge.setAccessibleName("Battery effect verdict")
        self.health_text.setAccessibleName("Battery effect verdict details")
        routine_card = self._verdict("Routine", self.routine_badge, self.routine_text)
        health_verdict_card = self._verdict("Battery effect", self.health_badge, self.health_text)

        verdicts = QGridLayout()
        verdicts.setContentsMargins(0, 0, 0, 0)
        verdicts.setSpacing(12)
        verdicts.addWidget(routine_card, 0, 0)
        verdicts.addWidget(health_verdict_card, 0, 1)
        verdicts.setColumnStretch(0, 1)
        verdicts.setColumnStretch(1, 1)

        # Today (or the last recorded day).
        self.today_title = heading_label("Today so far")
        self.today_summary = note_label("No checks recorded yet.")
        today = Group()
        self.tile_coverage = StatRow(today, "Coverage")
        self.tile_band = StatRow(today, "Inside the band")
        self.tile_above = StatRow(today, "Above limit")
        self.tile_charging = StatRow(today, "Charging time")
        self.tile_cycles = StatRow(today, "Cycles used")
        self.tile_range = StatRow(today, "Battery range")

        self.week_summary = note_label("No daily stats in the last 7 days.")
        week = Group()
        self.week_days = StatRow(week, "Days with data")
        self.week_band = StatRow(week, "Inside the band")
        self.week_above = StatRow(week, "Above limit outside allowed modes")
        self.week_cycles = StatRow(week, "Cycles used")
        self.week_errors = StatRow(week, "Failed plug checks")
        self.week_coverage = StatRow(week, "Total recorded coverage")

        self.health_note = note_label("No battery health readings yet.")
        trend = Group()
        self.health_latest = StatRow(trend, "Latest reading")
        self.health_median = StatRow(trend, "7-day median")
        self.health_change = StatRow(trend, "Change from baseline")
        self.health_slope = StatRow(trend, "30-day trend")

        # Honest limits and explanation.
        self.notes = muted_label(
            "Windows estimates battery health from its own charge data, so single readings can "
            "move by several percent. The report tracks observations; it cannot prove that one "
            "charging habit caused a capacity change.\n"
            "The routine verdict uses the last 7 days and needs 12 hours of recorded coverage. "
            "Gaming mode, a paused limit and a one-time full charge are allowed exceptions.\n"
            "The battery effect needs about 28 days of readings. A 3-point single-day jump or a "
            "7-day median drop against 30 or 90 days ago shows Check reading — calibrate and "
            "compare another tool before treating it as real damage.")
        notes = Group()
        notes.add(self.notes)

        scroll, page, layout = scroll_page()
        layout.addLayout(header)
        layout.addLayout(verdicts)
        for title, group, summary in (
            (self.today_title, today, self.today_summary),
            (heading_label("Last 7 days"), week, self.week_summary),
            (heading_label("Battery health trend"), trend, self.health_note),
            (heading_label("How to read this"), notes, None),
        ):
            layout.addWidget(title)
            layout.addWidget(group)
            if summary:
                layout.addWidget(footnote(summary))
        layout.addStretch()
        outer_layout(self, scroll)
        self._auto_refresh = QTimer(self)
        self._auto_refresh.setInterval(30000)
        self._auto_refresh.timeout.connect(self._refresh_if_visible)
        self._auto_refresh.start()
        self.refresh_report()

    def _refresh_if_visible(self) -> None:
        if self.isVisible():
            self.refresh_report()

    @staticmethod
    def _verdict(name: str, badge: QLabel, text: QLabel) -> Group:
        heading = heading_label(name)
        heading.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(heading, 1)
        top.addWidget(badge)
        body = QVBoxLayout()
        body.setSpacing(6)
        body.addLayout(top)
        body.addWidget(text)
        body.addStretch(1)
        card = Group()
        card.add(body)
        return card

    def _populate(self, facts: dict) -> None:
        routine, health = facts["routine"], facts["health"]
        paint_badge(self.routine_badge, routine["label"], verdict_tone(routine["label"]))
        paint_badge(self.health_badge, health["label"], verdict_tone(health["label"]))
        self.routine_text.setText(routine["text"])
        self.health_text.setText(health["text"])

        current = facts["current"]
        self.today_title.setText(facts["current_label"])
        if current is None:
            self.today_summary.setText(
                "No checks recorded yet. Keep the app running; the report fills in after a few minutes.")
            for tile in (self.tile_coverage, self.tile_band, self.tile_above,
                         self.tile_charging, self.tile_cycles, self.tile_range):
                tile.reset()
        else:
            coverage = float(current["coverage_seconds"])
            known = float(current["known_seconds"])
            self.tile_coverage.set(
                ge._span(coverage),
                f"{facts['coverage_share']:.0f}% of {'today' if facts['current_kind'] == 'today' else 'the day'}"
                f" · readable {facts['known_pct']:.0f}%")
            if known > 0:
                self.tile_band.set(f"{facts['band_pct']:.0f}%",
                                   f"{facts['below_pct']:.0f}% below · {facts['above_pct']:.0f}% above")
            else:
                self.tile_band.set("–", "no readable battery %")
            above_caption = "outside allowed modes"
            if facts["allowed_seconds"] > 0:
                above_caption += f" · {ge._span(facts['allowed_seconds'])} allowed"
            self.tile_above.set(ge._span(facts["unintended_seconds"]), above_caption)
            self.tile_charging.set(ge._span(current["charging_seconds"]), "charger on")
            day_word = "today" if facts["current_kind"] == "today" else "that day"
            cycles_caption = day_word
            if facts["cycles_total"] is not None:
                cycles_caption += f" · {facts['cycles_total']:.2f} total"
            self.tile_cycles.set(f"{current['cycles']:.2f}", cycles_caption)
            if known > 0 and current.get("avg_percent") is not None:
                self.tile_range.set(
                    f"{current['min_percent']}–{current['max_percent']}%",
                    f"average {current['avg_percent']:.0f}%")
            else:
                self.tile_range.set("–", "no readable battery %")
            lines = []
            if known > 0 and current.get("avg_percent") is not None:
                lines.append(f"Battery {current['min_percent']}–{current['max_percent']}%, "
                             f"average {current['avg_percent']:.0f}%.")
            else:
                lines.append("No readable battery percentage yet.")
            lines.append(f"Plug switches: {current['switches_on']} on / {current['switches_off']} off"
                         f" · errors: {current['errors']} · cloud fallback: {ge._span(current['cloud_seconds'])}.")
            cycle_line = f"Cycles: {current['cycles']:.2f} {'today' if facts['current_kind'] == 'today' else 'that day'}"
            if facts["cycles_total"] is not None:
                cycle_line += f" · {facts['cycles_total']:.2f} in total"
                if facts["cycles_since"]:
                    try:
                        cycle_line += f" since {nice_date(facts['cycles_since'])}"
                    except (TypeError, ValueError):
                        cycle_line += f" since {facts['cycles_since']}"
            lines.append(cycle_line + ".")
            self.today_summary.setText(" ".join(lines))

        recent = facts["recent"]
        if recent:
            self.week_summary.setText(
                f"{len(recent)} of 7 days with data ({routine['eligible_days']} with at least 1 h).")
            self.week_days.set(f"{len(recent)} / 7", f"{routine['eligible_days']} with 1 h or more")
            if routine["band_pct"] is not None:
                compliant = routine.get("compliant_pct")
                band_caption = "of readable time"
                if compliant is not None:
                    band_caption = f"{compliant:.0f}% including allowed modes"
                self.week_band.set(f"{routine['band_pct']:.0f}%", band_caption)
                self.week_above.set(
                    ge._span(routine["unintended_per_day"]),
                    f"per day · {routine['above_allowed_pct']:.0f}% of above-limit time allowed")
                self.week_cycles.set(
                    f"{routine['cycles']:.2f}",
                    f"{routine['cycles'] / max(1, routine['eligible_days']):.2f} per day")
            else:
                self.week_band.set("–", "needs 12 h of coverage")
                self.week_above.set("–", "needs 12 h of coverage")
                self.week_cycles.set(f"{routine['cycles']:.2f}", "no eligible days yet")
            self.week_errors.set(str(routine["errors"]))
            self.week_coverage.set(f"{facts['recent_coverage_hours']:.1f} h")
        else:
            self.week_summary.setText("No daily stats in the last 7 days.")
            for tile in (self.week_days, self.week_band, self.week_above,
                         self.week_cycles, self.week_errors, self.week_coverage):
                tile.reset()

        points = facts["points"]
        if points:
            latest_day, latest_pct = points[-1]
            self.health_latest.set(f"{latest_pct:.1f}%", nice_date(latest_day))
            if health.get("latest_median") is not None and health.get("baseline_median") is not None:
                span = health["span_days"]
                self.health_median.set(
                    f"{health['latest_median']:.1f}%",
                    f"started at {health['baseline_median']:.1f}%")
                self.health_change.set(
                    f"{health['change']:+.1f} pts",
                    f"over {span} day{'s' if span != 1 else ''}")
            else:
                self.health_median.reset()
                self.health_change.reset()
            if health.get("slope_30") is not None:
                self.health_slope.set(f"{health['slope_30']:+.3f}",
                                      "points per day, 30-day fit")
            else:
                self.health_slope.set("–", "needs 7 days of readings in the last 30")
            day_word = "day" if len(points) == 1 else "days"
            note = (f"{len(points)} {day_word} of readings: first {nice_date(points[0][0])} at "
                    f"{points[0][1]:.1f}%, latest {nice_date(latest_day)} at {latest_pct:.1f}%.")
            if current and current.get("health_full_mwh") and current.get("health_design_mwh"):
                note += (f" Latest saved capacity: {current['health_full_mwh']:,} / "
                         f"{current['health_design_mwh']:,} mWh.")
            self.health_note.setText(note)
        else:
            for tile in (self.health_latest, self.health_median, self.health_change, self.health_slope):
                tile.reset()
            self.health_note.setText(
                "No battery health readings yet. Windows saves one reading a day while the app runs.")

    def refresh_report(self) -> None:
        try:
            facts = ge.load_report_facts()
        except Exception as exc:  # noqa: BLE001 - keep the tab usable
            self._facts = None
            self.generated.setText(f"Couldn't load the daily report: {exc}")
            return
        self._facts = facts
        self._populate(facts)
        try:
            ge.write_report()
        except Exception as exc:  # noqa: BLE001 - still show the numbers above
            self.generated.setText(f"Couldn't write the daily report: {exc}")
            return
        limits = facts["limits"]
        day_word = "day" if facts["days_recorded"] == 1 else "days"
        self.generated.setText(
            f"Generated for {nice_date(facts['today'])} · band {limits['on_at']}–{limits['off_at']}%"
            f" · {facts['days_recorded']} {day_word} with stats")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_report()

    def show_state(self, snap: dict) -> None:
        key = (bool(snap.get("health")), date.today(), snap.get("cycles_since"),
               round(float(snap.get("cycles") or 0), 2))
        if key != self._key:
            self._key = key
            self.refresh_report()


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
        self.table.setAccessibleName("Recent activity")
        self.empty = muted_label(
            "Nothing yet. Plug switches, connection problems and your own changes appear here.")
        open_log = QPushButton("Open full log")
        open_log.clicked.connect(open_log_file)

        card = Group()
        body = QVBoxLayout()
        body.addWidget(self.empty)
        body.addWidget(self.table, 1)
        card.add(body)
        scroll, page, layout = scroll_page()
        layout.addWidget(card, 1)
        layout.addSpacing(4)
        layout.addWidget(open_log, alignment=Qt.AlignRight)
        outer_layout(self, scroll)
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
    test_result = Signal(str)

    def __init__(self):
        super().__init__()
        self.off_at, self.on_at, self.protect = SpinBox(), SpinBox(), SpinBox()
        for box, low, high in ((self.off_at, 50, 100), (self.on_at, 10, 90), (self.protect, 10, 100)):
            box.setRange(low, high)
            box.setSuffix("%")
            box.setFixedWidth(84)
        self.protect_on = Switch()
        self.protect_on.setToolTip(
            "Before sleep or shutdown, turn the plug on when the battery is at or below this "
            "level so the laptop stays charged.")
        self.protect_on.toggled.connect(self._sync_protect)
        self.keep_sleep = Switch()
        self.keep_sleep.setToolTip(
            "The plug stays off through sleep unless the battery reaches the start-charging "
            "level. Windows hibernates at the critical battery level.")
        self.keep_sleep.toggled.connect(self._sync_protect)

        self.host, self.mac, self.email, self.password = (QLineEdit() for _ in range(4))
        self.mac.setPlaceholderText("Finds the plug if its IP address changes")
        self.password.setEchoMode(QLineEdit.Password)
        self.cloud = Switch()
        self.cloud.setToolTip(
            "Signs in to TP-Link with your Tapo account. Needs internet for "
            "both the laptop and the plug. Unofficial, so TP-Link can break it at any time.")
        show = Switch()
        show.toggled.connect(
            lambda on: self.password.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password))
        self.games = EmptyList("No games added yet.\nAdd a game's .exe file to keep charging "
                               "while it runs.")
        self.games.setAccessibleName("Games that keep the charger on")
        self.games.setToolTip("While any of these games is running, charging keeps going "
                              "above the stop limit.")
        self.games.setFixedHeight(104)
        self.games.setSelectionMode(QAbstractItemView.ExtendedSelection)
        add_game = QPushButton("Add games…")
        add_game.setToolTip("Choose one or more game programs (.exe) that keep charging on")
        add_game.clicked.connect(self.add_games)
        self.remove_game = QPushButton("Remove")
        self.remove_game.setToolTip("Remove the selected games from this list")
        self.remove_game.setEnabled(False)
        self.remove_game.clicked.connect(self.remove_games)
        self.games.itemSelectionChanged.connect(
            lambda: self.remove_game.setEnabled(bool(self.games.selectedItems())))
        games_label = QLabel("Keep charging while these games run")
        games_label.setBuddy(self.games)
        game_buttons = QHBoxLayout()
        game_buttons.setSpacing(8)
        game_buttons.addWidget(add_game)
        game_buttons.addWidget(self.remove_game)
        game_buttons.addStretch(1)
        game_row = QVBoxLayout()
        game_row.setSpacing(8)
        game_row.addWidget(games_label)
        game_row.addWidget(self.games)
        game_row.addLayout(game_buttons)
        self.protect.setAccessibleName("Battery level for sleep protection")
        self.protect.setToolTip(
            "Set this near the start-charging level to keep the limit through sleep; "
            "the laptop then sleeps on battery.")
        self.interval = SpinBox()
        self.interval.setRange(15, 3600)
        self.interval.setSuffix(" s")
        self.interval.setFixedWidth(84)
        self.interval.setToolTip("How often to read the battery and check the plug (15 seconds or more)")
        self.currency = QLineEdit()
        self.currency.setMaxLength(4)
        self.currency.setFixedWidth(84)
        self.currency.setPlaceholderText("\u20b9")
        self.currency.setToolTip("Short currency symbol shown before costs, for example \u20b9 or $")
        self.rate = DoubleSpinBox()
        self.rate.setRange(0, 1000)
        self.rate.setDecimals(2)
        self.rate.setFixedWidth(130)
        self.rate.setSpecialValueText("Not set")
        self.rate.setToolTip("Your electricity price per kWh; leave at Not set to hide costs")
        self.currency.textChanged.connect(lambda text: self.rate.setPrefix(text.strip()))
        self.alert_sound = Switch()
        self.notify_switches = Switch()
        self.dry_run = Switch()
        self.dry_run.setToolTip("Safe setup check: the app reads and logs everything but never "
                                "switches the plug.")

        for field in (self.host, self.mac, self.email, self.password):
            field.setFixedWidth(250)

        charging = Group()
        charging.row("Stop charging at", self.off_at)
        charging.row("Start charging at", self.on_at)
        charging.row("Check every", self.interval)
        sleep = Group()
        sleep.row("Turn the plug on before sleep or shutdown if the battery is below",
                  self.protect, self.protect_on)
        sleep.row("Keep the charge limit while asleep or shut down", self.keep_sleep,
                  note="The laptop sleeps on battery.")
        sleep.add(game_row)
        cost = Group()
        cost.row("Electricity rate per kWh", self.rate)
        cost.row("Currency symbol", self.currency)
        account = Group()
        account.row("Plug IP address", self.host)
        account.row("Plug MAC address", self.mac)
        account.row("Tapo email", self.email)
        account.row("Tapo password", self.password,
                    note=f"Encrypted for this Windows account before it is saved in {core.CONFIG_PATH.name}.")
        account.row("Show password", show)
        account.row("Use the TP-Link cloud when the plug isn't on this Wi-Fi", self.cloud,
                    note="Needs the MAC address.")
        alerts = Group()
        alerts.row("Play a sound when there is a battery or plug alert", self.alert_sound)
        alerts.row("Show a notification when the plug switches on or off", self.notify_switches)
        alerts.row("Test mode", self.dry_run,
                   note="Record what would happen without switching the plug.")
        self.sign_in = Switch()
        if core.IS_EXE:
            alerts.row("Start in the tray when I sign in to Windows", self.sign_in)

        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setAccessibleName("Settings status")
        self.test_result.connect(self.show_test_result)
        save = QPushButton("Save settings")
        save.setObjectName("primaryButton")
        save.setMinimumWidth(130)
        save.clicked.connect(self.save)
        self.test = QPushButton("Test connection")
        self.test.setMinimumWidth(130)
        self.test.setToolTip("Reads the plug's state using the details above, without switching it")
        self.test.clicked.connect(self.test_connection)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self.result, 1)
        footer.addWidget(self.test)
        footer.addWidget(save)

        scroll, page, page_layout = scroll_page()
        for title, group in (("Charging", charging), ("Sleep and gaming", sleep), ("Electricity cost", cost),
                             ("Plug and Tapo account", account), ("Alerts and startup", alerts)):
            page_layout.addWidget(heading_label(title))
            page_layout.addWidget(group)
        page_layout.addStretch()
        footer.setContentsMargins(MARGIN, 12, MARGIN, 16)
        layout = outer_layout(self, scroll)
        layout.addWidget(separator_line())
        layout.addLayout(footer)
        # The wheel should scroll the page, not change a limit the pointer passes over.
        for box in (self.off_at, self.on_at, self.protect, self.interval, self.rate):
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
        battery, plug = _section(cfg, "battery"), _section(cfg, "plug")
        gaming, power = _section(cfg, "gaming"), _section(cfg, "power")
        self.off_at.setValue(_whole(battery.get("off_at"), 80))
        self.on_at.setValue(_whole(battery.get("on_at"), 30))
        self.interval.setValue(_whole(battery.get("interval_seconds"), 60))
        protect = _whole(battery.get("protect_below"), 50)
        self.protect_on.setChecked(protect > 0)
        self.protect.setValue(protect if protect > 0 else 50)
        self.keep_sleep.setChecked(bool(battery.get("keep_limit_sleep", False)))
        self._sync_protect()
        self.host.setText(str(plug.get("host") or core.DEFAULTS["plug"]["host"]))
        self.mac.setText(str(plug.get("mac") or ""))
        self.cloud.setChecked(plug.get("cloud") is True)
        configured = is_configured(cfg)
        self.email.setText(str(plug.get("username", "")) if configured else "")
        saved = str(plug.get("password", "")) if configured else ""
        try:
            saved = core.unprotect_secret(saved)
        except ValueError:
            saved = ""
            self.result.setText("Couldn't read the saved password. Enter it again and save.")
        self.password.setText(saved)
        self.dry_run.setChecked(bool(cfg.get("dry_run", True)))
        if core.IS_EXE:
            self.sign_in.setChecked(starts_at_sign_in())
        self.games.clear()
        apps = gaming.get("apps", [])
        self.games.addItems([str(app) for app in apps] if isinstance(apps, list) else [])
        currency = power.get("currency", core.DEFAULTS["power"]["currency"])
        currency = str(currency) if currency is not None else ""
        self.currency.setText(currency)
        self.rate.setPrefix(currency.strip())
        self.rate.setValue(_number(power.get("rate"), 0.0))
        notes = cfg.get("notifications")
        notes = notes if isinstance(notes, dict) else {}
        self.alert_sound.setChecked(bool(notes.get("sound", True)))
        self.notify_switches.setChecked(bool(notes.get("switches", False)))

    def _sync_protect(self) -> None:
        keep = self.keep_sleep.isChecked()
        self.protect_on.setEnabled(not keep)
        self.protect.setEnabled(not keep and self.protect_on.isChecked())

    def plug_problem(self) -> str | None:
        parts = self.host.text().strip().split(".")
        if len(parts) != 4 or not all(p.isascii() and p.isdigit() and int(p) <= 255 for p in parts):
            return "Enter the plug's IP address, for example 192.168.1.50."
        if self.mac.text().strip() and len(core.normalize_mac(self.mac.text())) != 12:
            return "The MAC address needs 12 letters and numbers, or leave it empty."
        if not re.fullmatch(r"[^@\s]+@[^@\s]+", self.email.text().strip()) or not self.password.text():
            return "Enter your Tapo email and password."
        return None

    def problem(self) -> str | None:
        if self.on_at.value() > self.off_at.value() - 5:
            return "Start charging must be at least 5% below Stop charging."
        symbol = self.currency.text().strip()
        if not symbol or len(symbol) > 4:
            return "Enter a short currency symbol, for example \u20b9 or $."
        return self.plug_problem()

    def test_connection(self) -> None:
        problem = self.plug_problem()
        if problem:
            self.result.setText(problem)
            return
        try:
            cfg = core.load_config(core.CONFIG_PATH)
        except (OSError, ValueError) as exc:
            self.result.setText(f"Couldn't read {core.CONFIG_PATH.name}: {exc}. "
                                "Fix or delete it, then try again.")
            return
        plug = {
            **_section(cfg, "plug"),
            "host": self.host.text().strip(),
            "mac": self.mac.text().strip(),
            "username": self.email.text().strip(),
            "password": self.password.text(),
            "cloud": self.cloud.isChecked(),
        }
        self.test.setEnabled(False)
        self.test.setText("Testing…")
        self.result.setText("Trying to reach the plug…")
        logger = logging.getLogger("battery-plug-guard")
        threading.Thread(target=lambda: self.test_result.emit(
            ge.test_connection(plug, logger)), daemon=True).start()

    def show_test_result(self, text: str) -> None:
        self.test.setEnabled(True)
        self.test.setText("Test connection")
        if text.startswith("Connected") and self._plug_unsaved():
            text += " Click Save settings to use this."
        self.result.setText(text)

    def _plug_unsaved(self) -> bool:
        """True if the app is still running with other plug details than the form shows."""
        plug = _section(core.load_config(core.CONFIG_PATH), "plug")
        try:
            password = core.unprotect_secret(plug.get("password"))
        except ValueError:
            return True
        return (
            self.host.text().strip() != plug.get("host")
            or self.mac.text().strip() != (plug.get("mac") or "")
            or self.email.text().strip() != plug.get("username")
            or self.password.text() != password
            or self.cloud.isChecked() != (plug.get("cloud") is True))

    def save(self) -> None:
        problem = self.problem()
        if problem:
            self.result.setText(problem)
            return
        cfg = core.load_config(core.CONFIG_PATH)
        for name in ("battery", "plug", "gaming", "power"):
            if not isinstance(cfg.get(name), dict):
                cfg[name] = json.loads(json.dumps(core.DEFAULTS[name]))
        cfg["battery"].update(
            off_at=self.off_at.value(), on_at=self.on_at.value(),
            interval_seconds=self.interval.value(),
            protect_below=self.protect.value() if self.protect_on.isChecked() else 0,
            keep_limit_sleep=self.keep_sleep.isChecked())
        cfg["plug"].update(
            host=self.host.text().strip(), mac=self.mac.text().strip(),
            username=self.email.text().strip(), cloud=self.cloud.isChecked())
        cfg["dry_run"] = self.dry_run.isChecked()
        cfg["gaming"]["apps"] = self._game_names()
        cfg["power"]["rate"] = round(self.rate.value(), 2)
        cfg["power"]["currency"] = self.currency.text().strip()
        cfg["notifications"] = {
            "sound": self.alert_sound.isChecked(),
            "switches": self.notify_switches.isChecked(),
        }
        problem = core.validate_config(cfg)
        if problem:
            self.result.setText(problem)
            return
        temporary = core.CONFIG_PATH.with_suffix(".json.tmp")
        try:
            cfg["plug"]["password"] = core.protect_secret(self.password.text())
            temporary.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
            os.replace(temporary, core.CONFIG_PATH)
            if core.IS_EXE:
                set_start_at_sign_in(self.sign_in.isChecked())
        except OSError as exc:
            self.result.setText(f"Couldn't save the settings: {exc.strerror or exc}.")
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


class TrayPanel(Popover):
    """The battery at a glance, like the battery menu in the macOS menu bar."""

    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self._window = window
        title, self.percent = QLabel("Battery"), value_label()
        title.setFont(ui_font(14, QFont.Bold))
        self.status = muted_label("Checking…")
        self.limit = Switch("Charge limit")
        self.limit.setToolTip("Stop charging at your limit. Turn this off to pause the limit.")
        self.limit.clicked.connect(window.status.pause.click)
        self._line(title, self.percent)
        self._line(self.status)
        self._line(separator_line())
        self._line(QLabel("Charge limit"), self.limit)
        self._line(separator_line())
        self.charge = self._row("Turn charger on", window.status.charge.click)
        self.full = self._row("Charge to 100% once", window.status.full.click)
        self._line(separator_line())
        self._row(f"Open {APP_NAME}", window.open)
        self._row("Settings…", lambda: window.open(window.settings))

    def _line(self, left: QWidget, right: QWidget | None = None) -> None:
        line = QHBoxLayout()
        line.setContentsMargins(10, 4, 10, 4)
        line.addWidget(left, 1)
        if right:
            line.addWidget(right)
        self.body.addLayout(line)

    def _row(self, text: str, action) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("menuRow")
        button.clicked.connect(lambda: (self.close(), action()))
        self.body.addWidget(button)
        return button

    def sync(self, snap: dict | None) -> None:
        """Mirror the Status page's buttons, so both always allow the same things."""
        page = self._window.status
        for mine, theirs in ((self.charge, page.charge), (self.full, page.full)):
            mine.setText(theirs.text())
            mine.setEnabled(theirs.isEnabled())
        self.limit.setEnabled(page.pause.isEnabled())
        if snap:
            self.percent.setText("–" if snap["percent"] is None else f"{snap['percent']}%")
            self.status.setText(page.message.text())
            if page.pause.isEnabled():  # while a change is pending, keep showing what was chosen
                self.limit.setChecked(snap["mode"] == ge.AUTO)


class MainWindow(MacWindow):
    def __init__(self, engine: ge.GuardEngine, bridge: Bridge):
        super().__init__()
        self.engine = engine
        self._snap: dict | None = None
        self._told_about_tray = False
        self.setWindowTitle(f"{APP_NAME} {core.__version__}")
        self.setMinimumSize(740, 520)
        self.centre_on_screen(880, 660)

        self.status = StatusTab(self.command)
        self.power = PowerTab()
        self.health = HealthTab(self.command)
        self.report = ReportTab()
        self.activity = ActivityTab()
        self.settings = SettingsTab()
        self.settings.saved.connect(lambda: self.command("reload"))
        self.health.show_report_requested.connect(
            lambda: self.tabs.setCurrentWidget(self.report))
        self.tabs = SidebarPages()
        for page, name, icon, colour, tip in (
            (self.status, "Status", "battery", "#30B050", "Battery, plug and charger at a glance"),
            (self.power, "Power", "bolt", "#F08A00", "Charger power use and cost"),
            (self.health, "Health", "heart", "#FF2D55", "Battery health chart, cycles and report summary"),
            (self.report, "Report", "doc", "#0A7AFF", "Daily charging and battery health report"),
            (self.activity, "Activity", "clock", "#AF52DE", "Plug switches, alerts and your changes"),
            (self.settings, "Settings", "gear", "#7C7C82", "Limits, plug details, alerts and cost"),
        ):
            self.tabs.addPage(page, name, icon, colour, tip,
                              title={"Report": "Daily health report", "Activity": "Recent activity"}.get(name, ""))
        self.setCentralWidget(self.tabs)

        self.tray = QSystemTrayIcon(tray_icon(None), self)
        self.tray_battery = TrayBattery(self.tray)
        self.tray.setToolTip(APP_NAME)
        menu = mac_menu(QMenu(self))
        self.summary = menu.addAction("Checking…")
        self.summary.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Open", self.open)
        menu.addAction("Daily report", lambda: self.open(self.report))
        self.charge_action: QAction = menu.addAction("Turn charger on", self.status.charge.click)
        self.full_action: QAction = menu.addAction("Charge to 100% once", lambda: self.command("full"))
        self.pause_action: QAction = menu.addAction("Pause limit", self.status.pause.click)
        menu.addAction("Settings", lambda: self.open(self.settings))
        menu.addAction("Open full log", open_log_file)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.panel = TrayPanel(self)
        self.tray.activated.connect(self._tray_clicked)
        self.tray.messageClicked.connect(self.open)
        self.tray.show()

        for keys, action in (("Ctrl+W", self.close), ("Ctrl+M", self.showMinimized), ("Ctrl+Q", self.quit),
                             ("Ctrl+,", lambda: self.open(self.settings))):
            QShortcut(QKeySequence(keys), self, action)
        for number in range(self.tabs.list.count()):
            QShortcut(QKeySequence(f"Ctrl+{number + 1}"), self,
                      lambda number=number: self.tabs.list.setCurrentRow(number))

        bridge.snapshot.connect(self.show_state)
        bridge.event.connect(self.activity.add)
        bridge.event.connect(self._notify_switch)
        bridge.alert.connect(self.show_alert)
        self._sync_actions()

    def _notification_setting(self, name: str, default: bool) -> bool:
        notes = self.engine.cfg.get("notifications")
        return bool(notes.get(name, default)) if isinstance(notes, dict) else default

    def show_alert(self, title: str, text: str) -> None:
        self.tray.showMessage(title, text, QSystemTrayIcon.Warning, 15000)
        if self._notification_setting("sound", True):
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except RuntimeError:
                pass

    def _notify_switch(self, event: dict) -> None:
        if event.get("kind") in ("on", "off") and self._notification_setting("switches", False):
            self.tray.showMessage(APP_NAME, event.get("text", ""), QSystemTrayIcon.Information, 8000)

    def command(self, name: str) -> None:
        if name in ("charge", "off", "full", "pause", "resume"):
            self.status.wait_for_engine()
            self._sync_actions()
        elif name == "reload":
            self.status.show_checking()  # the last result belongs to the old settings
        self.engine.call(name)

    def show_state(self, snap: dict) -> None:
        self._snap = snap
        configured = is_configured(self.engine.cfg)
        self.status.show_state(snap, configured)
        self.power.show_state(snap)
        self.health.show_state(snap)
        self.report.show_state(snap)
        self.tray_battery.show_state(snap)
        text = status_text(snap) if configured else "Add your plug's details in Settings."
        percent = "?" if snap["percent"] is None else snap["percent"]
        self.tray.setToolTip(f"Battery {percent}%. {text}"[:127])
        if snap.get("config_error"):
            plug_state = "settings problem"
        elif snap["error"]:
            plug_state = "not responding"
        else:
            plug_state = "on" if snap["plug_on"] else "off"
        self.summary.setText(f"Battery {percent}%, plug {plug_state}")
        self._sync_actions()

    def _sync_actions(self) -> None:
        for action, button in ((self.charge_action, self.status.charge), (self.full_action, self.status.full),
                               (self.pause_action, self.status.pause)):
            action.setText(button.text())
            action.setEnabled(button.isEnabled())
        self.panel.sync(self._snap)

    def open(self, tab: QWidget | None = None) -> None:
        if isinstance(tab, QWidget):
            self.tabs.setCurrentWidget(tab)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _tray_clicked(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self.panel.toggle(self.tray.geometry())
        elif reason == QSystemTrayIcon.DoubleClick:
            self.panel.close()
            self.open()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()
        if not self._told_about_tray:
            self._told_about_tray = True
            self.tray.showMessage(APP_NAME, "Still running here. Right-click the icon to quit.",
                                  QSystemTrayIcon.Information, 5000)

    def quit(self) -> None:
        if not ask(self, "Quit Battery Plug Guard?",
                   "Charging won't stop at your limit until you open the app again. "
                   "The plug will be turned on.", "Quit"):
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


def self_test(report: Path) -> int:
    """Check that a build has everything it needs. Reads the plug but never switches it."""
    import asyncio
    import logging
    import traceback

    lines, ok = [f"version {core.__version__}", f"data folder {core.DATA}"], True
    logger = logging.getLogger("self-test")
    logger.addHandler(logging.NullHandler())

    def check(name, action):
        nonlocal ok
        try:
            lines.append(f"ok    {name}: {action()}")
        except Exception:  # noqa: BLE001 - report every failure
            ok = False
            lines.append(f"FAIL  {name}: {traceback.format_exc()}")

    async def read_plug(backend):
        plug = core.load_config(core.CONFIG_PATH)["plug"]
        controller = core.PlugController({**plug, "backend": backend}, logger, False)
        try:
            return f"on={await controller.state()} energy={controller.energy()}"
        finally:
            await controller.reset()

    def libraries():
        import kasa
        from plugp100.components.energy import EnergyComponent  # noqa: F401
        from plugp100.devices.factory import connect  # noqa: F401
        return f"python-kasa {kasa.__version__}"

    def cloud_certificate():
        import ssl
        from cloud_plug import CA_FILE
        return f"{len(ssl.create_default_context(cafile=str(CA_FILE)).get_ca_certs())} loaded"

    def window():
        icon = QIcon(str(core.BASE / "assets" / "logo.ico"))
        engine = ge.GuardEngine(lambda _: None, lambda _: None, lambda *_: None, logger)
        shown = MainWindow(engine, Bridge())
        shown.tray.hide()
        picture = report.with_suffix(".png")
        shown.tabs.setCurrentWidget(shown.settings)
        shown.grab().save(str(picture))
        return f"icon={not icon.isNull()} picture={picture.exists()}"

    check("battery", core.read_battery)
    check("battery health", ge.read_health)
    check("running programs", lambda: len(ge.running_programs()))
    check("plug libraries", libraries)
    check("cloud certificate", cloud_certificate)
    check("window", window)
    if is_configured(core.load_config(core.CONFIG_PATH)):
        check("plug", lambda: asyncio.run(read_plug("auto")))
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if ok else 1


def main() -> int:
    background = "--background" in sys.argv[1:]
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("deba608.BatteryPlugGuard")
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(str(core.BASE / "assets" / "logo.ico")))
    apply_style(app)
    app.styleHints().colorSchemeChanged.connect(lambda _scheme: apply_style(app))
    app.setQuitOnLastWindowClosed(False)
    if "--self-test" in sys.argv[1:-1]:
        return self_test(Path(sys.argv[sys.argv.index("--self-test") + 1]).resolve())

    if not core.acquire_single_instance():
        if not background and not show_running_app():
            QMessageBox.warning(None, APP_NAME, "Battery Plug Guard is already running without its window. "
                                "Stop the BatteryPlugGuard task, then open the app again.")
        return 0

    try:
        cfg = core.load_config(core.CONFIG_PATH)
    except (OSError, ValueError) as exc:
        QMessageBox.critical(
            None, APP_NAME,
            f"Couldn't read {core.CONFIG_PATH.name}: {exc}\n\nFix or delete the file, then open the app again.")
        return 1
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
    if core.IS_EXE and starts_at_sign_in():
        set_start_at_sign_in(True)  # keep the path right if the .exe was moved
    if not background:
        window.open()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
