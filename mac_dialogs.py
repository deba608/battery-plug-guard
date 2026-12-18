"""Mac-style alerts and the menu-bar style popover."""
from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from mac_effects import Motion, paint_shadow
from mac_ui import theme, ui_font

SHADOW = 30  # see-through room around a panel for its shadow


class _Dim(QWidget):
    """Darkens the window behind an alert."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.motion = Motion(self, lambda _value: self.update(), 180)
        self.setGeometry(parent.rect())
        self.show()
        self.raise_()

    def paintEvent(self, _event) -> None:
        QPainter(self).fillRect(self.rect(), QColor(0, 0, 0, round(80 * self.motion.value)))


def _paint_panel(widget: QWidget, radius: float = 14.0) -> None:
    t = theme()
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.Antialiasing)
    panel = QRectF(widget.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
    paint_shadow(painter, panel, radius)
    painter.setPen(t["field_border"])
    painter.setBrush(t["card"])
    painter.drawRoundedRect(panel.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class Alert(QDialog):
    """App icon, bold question, small print and two equal buttons. Escape and Return cancel."""

    def __init__(self, parent: QWidget | None, title: str, text: str, confirm: str):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle(title)
        self.setAccessibleDescription(text)
        behind = parent.window() if parent else None
        self._behind = behind if behind and behind.isVisible() and not behind.isMinimized() else None
        if not self._behind:
            self.setWindowFlag(Qt.WindowStaysOnTopHint)  # asked from the tray, with no window open
        self._dim: _Dim | None = None
        self._home = QPoint()
        self._closing = False
        self._motion = Motion(self, self._step, 170)

        icon = QLabel()
        icon.setPixmap(QApplication.windowIcon().pixmap(56, 56))
        icon.setAlignment(Qt.AlignCenter)
        heading = QLabel(title)
        heading.setFont(ui_font(14, QFont.Bold))
        body = QLabel(text)
        body.setObjectName("alertText")
        for label in (heading, body):
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
        self.cancel, self.confirm = QPushButton("Cancel"), QPushButton(confirm)
        self.cancel.setDefault(True)
        self.confirm.setAutoDefault(False)
        self.cancel.clicked.connect(self.reject)
        self.confirm.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.confirm, 1)
        buttons.addWidget(self.cancel, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SHADOW + 18, SHADOW + 20, SHADOW + 18, SHADOW + 18)
        layout.setSpacing(8)
        layout.addWidget(icon)
        layout.addSpacing(4)
        layout.addWidget(heading)
        layout.addWidget(body)
        layout.addSpacing(8)
        layout.addLayout(buttons)
        self.setFixedWidth(280 + 2 * SHADOW)
        self.cancel.setFocus()

    def paintEvent(self, _event) -> None:
        _paint_panel(self)

    def _step(self, value: float) -> None:
        self.setWindowOpacity(value)
        self.move(self._home - QPoint(0, round(14 * (1 - value))))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.setFixedHeight(self.layout().totalHeightForWidth(self.width()))
        if self._behind:
            area = QRect(self._behind.mapToGlobal(QPoint(0, 0)), self._behind.size())
            self._dim = _Dim(self._behind)
            self._dim.motion.go(1.0, 0.0)
        else:
            area = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        self._home = area.center() - QPoint(self.width() // 2, self.height() // 2)
        self._motion.go(1.0, 0.0)
        self.activateWindow()

    def done(self, result: int) -> None:
        if self._closing:
            return
        self._closing = True
        if self._dim:
            self._dim.motion.go(0.0, done=self._dim.deleteLater)
            self._dim = None
        self._motion.go(0.0, done=lambda: QDialog.done(self, result))


def ask(parent: QWidget | None, title: str, text: str, confirm: str) -> bool:
    """Ask before doing something; True only if the named button was clicked."""
    alert = Alert(parent, title, text, confirm)
    try:
        return alert.exec() == QDialog.DialogCode.Accepted
    finally:
        alert.deleteLater()


class Popover(QWidget):
    """A floating panel by the tray icon. Clicking anywhere else closes it."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._home, self._from = QPoint(), 8
        self._hidden_at = 0.0
        self._motion = Motion(self, self._step, 160)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(SHADOW + 8, SHADOW + 10, SHADOW + 8, SHADOW + 8)
        self.body.setSpacing(2)
        self.setFixedWidth(300 + 2 * SHADOW)

    def paintEvent(self, _event) -> None:
        _paint_panel(self)

    def mousePressEvent(self, event) -> None:
        # The see-through margin around the panel counts as outside.
        if not self.rect().adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW).contains(event.position().toPoint()):
            self.close()
            return
        super().mousePressEvent(event)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._hidden_at = time.monotonic()

    def _step(self, value: float) -> None:
        self.setWindowOpacity(value)
        self.move(self._home + QPoint(0, round(self._from * (1 - value))))

    def place(self, anchor: QRect) -> QPoint:
        """Centre on the tray icon, on the side of it that has room, inside the screen."""
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        low = anchor.center().y() > area.center().y()
        x = anchor.center().x() - self.width() // 2
        if low:
            y = min(anchor.top(), area.bottom() + 1) - 8 - self.height() + SHADOW
        else:
            y = max(anchor.bottom(), area.top()) + 8 - SHADOW
        self._from = 8 if low else -8
        edge = SHADOW - 8  # the shadow may leave the screen, the panel may not
        x = max(area.left() - edge, min(x, area.right() - self.width() + edge))
        y = max(area.top() - edge, min(y, area.bottom() - self.height() + edge))
        return QPoint(x, y)

    def toggle(self, anchor: QRect) -> None:
        # A click on the tray icon first closes the popover; do not open it again at once.
        if self.isVisible() or time.monotonic() - self._hidden_at < 0.3:
            self.close()
            return
        self.ensurePolished()
        self.setFixedHeight(self.body.totalHeightForWidth(self.width()) if self.body.hasHeightForWidth()
                            else self.body.totalSizeHint().height())
        self._home = self.place(anchor)
        self.move(self._home)
        self.show()
        self.activateWindow()
        self._motion.go(1.0, 0.0)
