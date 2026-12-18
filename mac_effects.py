"""Mac-style motion and materials: page fades, overlay scroll bars, wallpaper glass and icons."""
from __future__ import annotations

import ctypes
import math
import winreg
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QObject, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import (
    QColor, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import QFrame, QScrollArea, QStackedWidget, QWidget


# ------------------------------------------------------------------ motion ----
def animations_enabled() -> bool:
    """Follow the Windows setting Accessibility > Visual effects > Animation effects."""
    enabled = wintypes.BOOL(True)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


class Motion(QObject):
    """One reusable animated number. Jumps straight to the end when animations are off."""

    def __init__(self, owner: QWidget, step, milliseconds: int,
                 curve: QEasingCurve.Type = QEasingCurve.OutCubic):
        super().__init__(owner)
        self.value = 0.0
        self._owner = owner
        self._step = step
        self._done = None
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(milliseconds)
        self._animation.setEasingCurve(curve)
        self._animation.valueChanged.connect(self._apply)
        self._animation.finished.connect(self._finish)

    def _apply(self, value: float) -> None:
        self.value = value
        self._step(value)

    def _finish(self) -> None:
        done, self._done = self._done, None
        if done:
            done()

    def jump(self, value: float) -> None:
        self._animation.stop()
        self._done = None
        self._apply(float(value))

    def go(self, end: float, start: float | None = None, done=None) -> None:
        self._animation.stop()
        start = self.value if start is None else float(start)
        self._done = done
        if start == end or not self._owner.isVisible() or not animations_enabled():
            self._apply(float(end))
            self._finish()
            return
        self._animation.setStartValue(start)
        self._animation.setEndValue(float(end))
        self._animation.start()


class _Ghost(QWidget):
    """A picture of the page being left, fading out above the new one."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.picture = QPixmap()
        self.strength = 0.0
        self.hide()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setOpacity(self.strength)
        painter.drawPixmap(0, 0, self.picture)


class PageStack(QStackedWidget):
    """Pages that cross-fade, with the new one rising into place."""

    RISE = 10

    def __init__(self):
        super().__init__()
        self.ghost = _Ghost(self)
        self._motion = Motion(self, self._step, 220)

    def show_page(self, index: int) -> None:
        if index == self.currentIndex():
            return
        if self.isVisible() and self.currentWidget() and animations_enabled():
            self.ghost.picture = self.currentWidget().grab()
            self.ghost.setGeometry(self.rect())
            self.setCurrentIndex(index)
            self.ghost.show()
            self.ghost.raise_()
            self._motion.go(1.0, 0.0, self._settle)
        else:
            self.setCurrentIndex(index)

    def _step(self, value: float) -> None:
        self.ghost.strength = max(0.0, 1.0 - 2.2 * value)  # gone early, so the two texts never mix
        self.ghost.update()
        if self.currentWidget():
            self.currentWidget().move(0, round(self.RISE * (1.0 - value)))

    def _settle(self) -> None:
        self.ghost.hide()
        self.ghost.picture = QPixmap()
        for i in range(self.count()):
            self.widget(i).move(0, 0)


# --------------------------------------------------------------- scrolling ----
class _OverlayBar(QWidget):
    """A thin scroll bar over the content. It fades away when the page stops moving."""

    WIDTH = 12

    def __init__(self, area: "SmoothScrollArea"):
        super().__init__(area)
        self._bar = area.verticalScrollBar()
        self._grab: float | None = None
        self._fade = Motion(self, lambda _value: self.update(), 220)
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.setInterval(900)
        self._rest.timeout.connect(self._leave)
        self._bar.valueChanged.connect(self.flash)
        self._bar.rangeChanged.connect(self._range_changed)
        self.hide()

    def _range_changed(self, _low: int, high: int) -> None:
        self.setVisible(high > 0)
        self.flash()

    def flash(self, *_args) -> None:
        self._fade.jump(1.0)
        self._rest.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.flash()

    def _leave(self) -> None:
        if self._grab is None and not self.underMouse():
            self._fade.go(0.0)

    def _thumb(self) -> QRectF:
        track = self.height() - 6.0
        total = self._bar.maximum() + self._bar.pageStep()
        if total <= 0:
            return QRectF()
        size = max(32.0, track * self._bar.pageStep() / total)
        top = 3.0 + (track - size) * self._bar.value() / max(1, self._bar.maximum())
        wide = 8.0 if self.underMouse() or self._grab is not None else 6.0
        return QRectF(self.width() - wide - 2.0, top, wide, size)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        ink = QColor(self.palette().color(QPalette.WindowText))
        ink.setAlphaF(0.42 * self._fade.value)
        painter.setPen(Qt.NoPen)
        painter.setBrush(ink)
        thumb = self._thumb()
        painter.drawRoundedRect(thumb, thumb.width() / 2, thumb.width() / 2)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.flash()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.flash()

    def mousePressEvent(self, event) -> None:
        thumb, y = self._thumb(), event.position().y()
        if thumb.top() <= y <= thumb.bottom():
            self._grab = y - thumb.top()
        else:
            step = self._bar.pageStep()
            self._bar.setValue(self._bar.value() + (step if y > thumb.bottom() else -step))

    def mouseMoveEvent(self, event) -> None:
        if self._grab is None:
            return
        room = self.height() - 6.0 - self._thumb().height()
        if room > 0:
            self._bar.setValue(round((event.position().y() - self._grab - 3.0) / room * self._bar.maximum()))

    def mouseReleaseEvent(self, _event) -> None:
        self._grab = None
        self.flash()


class SmoothScrollArea(QScrollArea):
    """Glides on the mouse wheel and never gives up layout width to a scroll bar."""

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._target = 0.0
        self._moving = False
        self._glide = Motion(self, lambda value: self.verticalScrollBar().setValue(round(value)), 260)
        self.overlay = _OverlayBar(self)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.overlay.setGeometry(self.width() - _OverlayBar.WIDTH, 0, _OverlayBar.WIDTH, self.height())
        self.overlay.raise_()

    def wheelEvent(self, event) -> None:
        turn = event.angleDelta().y()
        bar = self.verticalScrollBar()
        # Touchpads already send small, smooth steps; only a wheel's notches need a glide.
        if (not event.pixelDelta().isNull() or abs(turn) < 120 or bar.maximum() == 0
                or not animations_enabled()):
            self._glide.jump(bar.value())
            self._moving = False
            super().wheelEvent(event)
            return
        start = self._target if self._moving else bar.value()
        self._target = max(0.0, min(float(bar.maximum()), start - turn / 120 * 90))
        self._moving = True
        self._glide.go(self._target, bar.value(), self._stopped)
        event.accept()

    def _stopped(self) -> None:
        self._moving = False


# ------------------------------------------------------------------- glass ----
def transparency_enabled() -> bool:
    """Follow the Windows setting Personalisation > Colours > Transparency effects."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return bool(winreg.QueryValueEx(key, "EnableTransparency")[0])
    except OSError:
        return True


class Wallpaper:
    """The desktop picture, heavily blurred, as macOS uses it to tint windows."""

    _key: tuple | None = None
    _image: QImage | None = None

    @staticmethod
    def path() -> Path | None:
        buffer = ctypes.create_unicode_buffer(260)
        ctypes.windll.user32.SystemParametersInfoW(0x0073, 260, buffer, 0)
        return Path(buffer.value) if buffer.value else None

    @classmethod
    def blurred(cls, screen: QSize) -> QImage | None:
        path = cls.path()
        try:
            key = (path, path.stat().st_mtime, screen.width(), screen.height()) if path else None
        except OSError:
            key = None
        if key != cls._key:
            cls._key, cls._image = key, cls._load(path, screen) if key else None
        return cls._image

    @staticmethod
    def _load(path: Path, screen: QSize) -> QImage | None:
        reader = QImageReader(str(path))
        reader.setDecideFormatFromContent(True)
        size = reader.size()
        if size.isValid():
            reader.setScaledSize(size.scaled(320, 320, Qt.KeepAspectRatioByExpanding))
        image = reader.read()
        if image.isNull() or screen.isEmpty():
            return None
        wanted = screen.scaled(320, 320, Qt.KeepAspectRatio)
        image = image.scaled(wanted, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        image = image.copy((image.width() - wanted.width()) // 2, (image.height() - wanted.height()) // 2,
                           wanted.width(), wanted.height())
        # Shrinking and growing again is a cheap, very wide blur.
        for width in (18, 72, 320):
            image = image.scaledToWidth(width, Qt.SmoothTransformation)
        return image


class Glass(QWidget):
    """A floating rounded panel tinted by the blurred wallpaper behind it."""

    RADIUS = 13.0

    def __init__(self, tint):
        super().__init__()
        self._tint = tint  # returns (panel colour, edge colour, wallpaper strength) for the current theme

    def paintEvent(self, _event) -> None:
        panel, edge, strength = self._tint()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.RADIUS, self.RADIUS)
        painter.fillPath(shape, panel)
        screen = self.screen().geometry()
        image = None if not strength or not transparency_enabled() else Wallpaper.blurred(screen.size())
        if image:
            place = self.mapToGlobal(QPointF(0, 0)) - QPointF(screen.topLeft())
            scale = image.width() / max(1, screen.width())
            painter.save()
            painter.setClipPath(shape)
            painter.setOpacity(strength)  # the panel colour stays dominant, so text stays readable
            painter.drawImage(QRectF(self.rect()), image,
                              QRectF(place.x() * scale, place.y() * scale,
                                     self.width() * scale, self.height() * scale))
            painter.restore()
        painter.setPen(QPen(edge, 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(shape)


def paint_shadow(painter: QPainter, rect: QRectF, radius: float, spread: int = 22, drop: int = 6) -> None:
    """A soft shadow from stacked rounded shapes; needs no graphics effect."""
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(0, 0, 0, 5))
    for step in range(spread, 0, -2):
        painter.drawRoundedRect(rect.adjusted(-step, -step + drop, step, step + drop),
                                radius + step, radius + step)


# ------------------------------------------------------------------- icons ----
def _heart(size: float) -> QPainterPath:
    path = QPainterPath(QPointF(0, size * 0.46))
    path.cubicTo(-size * 0.72, size * 0.02, -size * 0.5, -size * 0.6, 0, -size * 0.22)
    path.cubicTo(size * 0.5, -size * 0.6, size * 0.72, size * 0.02, 0, size * 0.46)
    return path


def paint_icon(painter: QPainter, name: str, tile: QRectF, colour: QColor) -> None:
    """A rounded, softly shaded tile with a solid white symbol, like System Settings."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    shade = QLinearGradient(tile.topLeft(), tile.bottomLeft())
    shade.setColorAt(0, colour.lighter(116))
    shade.setColorAt(1, colour)
    painter.setPen(Qt.NoPen)
    painter.setBrush(shade)
    painter.drawRoundedRect(tile, tile.width() * 0.26, tile.width() * 0.26)
    white = QColor("#FFFFFF")
    painter.translate(tile.center())
    painter.scale(tile.width() / 22.0, tile.width() / 22.0)  # symbols are drawn on a 22 unit grid
    painter.setBrush(white)
    if name == "battery":
        painter.drawRoundedRect(QRectF(-5.4, -2.4, 6.6, 4.8), 0.9, 0.9)
        painter.drawRoundedRect(QRectF(6.4, -1.5, 1.4, 3.0), 0.7, 0.7)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(white, 1.2))
        painter.drawRoundedRect(QRectF(-7.4, -4.4, 12.8, 8.8), 2.4, 2.4)
    elif name == "bolt":
        painter.setPen(QPen(white, 0.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolygon([QPointF(x * 13.5, y * 13.5) for x, y in (
            (0.12, -0.5), (-0.32, 0.08), (-0.03, 0.08), (-0.12, 0.5), (0.32, -0.08), (0.03, -0.08))])
    elif name == "heart":
        painter.drawPath(_heart(12.6))
    elif name == "doc":
        painter.drawRoundedRect(QRectF(-4.8, -6.2, 9.6, 12.4), 1.8, 1.8)
        painter.setPen(QPen(colour, 1.1, Qt.SolidLine, Qt.RoundCap))
        for y, end in ((-2.8, 2.5), (0.0, 2.5), (2.8, 0.4)):
            painter.drawLine(QPointF(-2.5, y), QPointF(end, y))
    elif name == "clock":
        painter.drawEllipse(QPointF(0, 0), 6.4, 6.4)
        painter.setPen(QPen(colour, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline([QPointF(0, -3.8), QPointF(0, 0.3), QPointF(2.7, 1.9)])
    elif name == "gear":
        painter.setPen(QPen(white, 2.3, Qt.SolidLine, Qt.RoundCap))
        for tooth in range(8):
            angle = math.tau * tooth / 8
            painter.drawLine(QPointF(math.cos(angle) * 4.6, math.sin(angle) * 4.6),
                             QPointF(math.cos(angle) * 5.8, math.sin(angle) * 5.8))
        painter.setPen(QPen(white, 2.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(0, 0), 3.9, 3.9)
    painter.restore()
