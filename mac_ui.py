"""Mac-style look for Qt Widgets: theme, controls, sidebar and window frame.

Nothing here knows about batteries or plugs.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from PySide6.QtCore import (
    QPoint, QPointF, QRectF, QSize, Qt, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QGuiApplication, QKeySequence, QPainter, QPalette, QPen, QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QCheckBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QLayout,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QSpinBox, QStyle,
    QStyledItemDelegate, QStyleOptionSpinBox, QVBoxLayout, QWidget,
)

from mac_effects import Glass, Motion, PageStack, SmoothScrollArea, paint_icon

TITLE_HEIGHT = 52
SIDEBAR_WIDTH = 208
GAP = 8      # between the sidebar panel and the window edge
INSET = 14   # from a group's edge to its text; headings and notes line up with it
MARGIN = 24  # around every page


# ------------------------------------------------------------------- theme ----
class _HighContrast(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                ("lpszDefaultScheme", wintypes.LPWSTR)]


def high_contrast() -> bool:
    """True while a Windows contrast theme is on; its colours must then win."""
    info = _HighContrast(cbSize=ctypes.sizeof(_HighContrast))
    ok = ctypes.windll.user32.SystemParametersInfoW(0x0042, info.cbSize, ctypes.byref(info), 0)
    return bool(ok and info.dwFlags & 1)


def blend(a: QColor, b: QColor, amount: float) -> QColor:
    return QColor.fromRgbF(*(x + (y - x) * amount for x, y in zip(a.getRgbF()[:3], b.getRgbF()[:3])))


# Apple's system colours. "accent" is controlAccentColor; "selected" is the deeper
# selectedContentBackgroundColor that macOS uses behind the chosen row of a list or menu.
LIGHT = {
    "window": "#F0F0F0", "sidebar": "#E6E6E6", "card": "#FFFFFF", "field": "#FFFFFF",
    "text": "#262626", "muted": "#6B6B6B", "border": "#DEDEDE", "field_border": "#C6C6C6",
    "accent": "#007AFF", "selected": "#0064E1", "button": "#FFFFFF", "track": "#D6D6D6",
    "good": "#15692D", "warn": "#8A5A00", "bad": "#B81D25",
}
DARK = {
    "window": "#1E1E1E", "sidebar": "#2A2A2A", "card": "#282828", "field": "#1E1E1E",
    "text": "#E6E6E6", "muted": "#A0A0A0", "border": "#3A3A3A", "field_border": "#4F4F4F",
    "accent": "#0A84FF", "selected": "#0059D1", "button": "#4A4A4A", "track": "#565656",
    "good": "#30D158", "warn": "#FFB340", "bad": "#FF8078",
}


def _face(colour: QColor, glint: float, shade: float) -> str:
    """A button face lit from above: a thin light top edge, then a soft fall to a darker foot."""
    top, foot = blend(colour, QColor("#FFFFFF"), glint), blend(colour, QColor("#000000"), shade)
    return (f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {top.name()}, stop:0.07 {top.name()}, "
            f"stop:0.1 {colour.name()}, stop:1 {foot.name()})")


def theme(app: QApplication | None = None, dark: bool | None = None) -> dict:
    """The macOS light or dark colours, or the system's own in a contrast theme."""
    app = app or QApplication.instance()
    forced = dark
    if app and dark is None:
        dark = forced = app.property("forcedDark")  # set by apply_style, so painted parts always match
    if app and dark is None and high_contrast():
        palette = app.palette()
        window, text = palette.window().color(), palette.windowText().color()
        base, accent = palette.base().color(), palette.highlight().color()
        t = {"window": window, "sidebar": window, "card": window, "field": base, "text": text,
             "muted": text, "border": text, "field_border": text, "accent": accent,
             "button": base, "track": base, "good": text, "warn": text, "bad": text,
             "accent_fill": accent, "selected": accent, "on_accent": palette.highlightedText().color(),
             "dark": window.lightnessF() < 0.5}
    else:
        if dark is None:
            dark = bool(app and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        t = {name: QColor(value) for name, value in (DARK if dark else LIGHT).items()}
        t.update(accent_fill=t["accent"], on_accent=QColor("#FFFFFF"), dark=dark)
    t["hover"] = blend(t["button"], t["text"], 0.06)
    t["press"] = blend(t["button"], t["text"], 0.14)
    t["fill_hover"] = blend(t["accent_fill"], t["on_accent"], 0.08)
    t["fill_press"] = blend(t["accent_fill"], QColor("#000000"), 0.2)
    t["disabled_text"] = blend(t["muted"], t["card"], 0.4)
    t["selection"] = blend(t["card"], t["accent"], 0.22)
    plain = app is not None and forced is None and high_contrast()
    black = QColor("#000000")
    glint = 0.0 if plain else 0.16 if t["dark"] else 0.0
    t["button_face"] = _face(t["button"], glint, 0.0 if plain else 0.03)
    t["button_face_hover"] = _face(t["hover"], glint, 0.0 if plain else 0.03)
    t["button_edge"] = blend(t["button"], black, 0.22) if t["dark"] and not plain else t["field_border"]
    t["primary_face"] = _face(t["accent_fill"], 0.0 if plain else 0.18, 0.0 if plain else 0.06)
    t["primary_face_hover"] = _face(t["fill_hover"], 0.0 if plain else 0.18, 0.0 if plain else 0.06)
    t["primary_edge"] = t["accent_fill"] if plain else blend(t["accent_fill"], black, 0.16)
    for tone in ("good", "warn", "bad", "muted"):
        t[f"{tone}_back"] = blend(t["card"], t[tone], 0.14)
    return t


STYLE = """\
QWidget { color: %(text)s; }
QMainWindow, QDialog, QMessageBox { background: %(window)s; }
QWidget#page, QWidget#content { background: transparent; }
QListWidget#sidebarList { background: transparent; border: none; outline: none; padding: 0; }
QFrame#card { background: %(card)s; border: 1px solid %(border)s; border-radius: 12px; }
QFrame#separator { background: %(border)s; border: none; }
QLabel { background: transparent; }
QLabel:disabled { color: %(disabled_text)s; }
QLabel#pageTitle { font-size: 20px; font-weight: 700; }
QLabel#alertText { font-size: 12px; }
QLabel#sectionTitle { font-size: 13px; font-weight: 600; }
QLabel#mutedLabel, QLabel#valueLabel { color: %(muted)s; }
QLabel#noteLabel { color: %(muted)s; font-size: 12px; }
QLabel#noteLabel:disabled { color: %(disabled_text)s; }
QLabel#badge { border-radius: 9px; padding: 3px 9px; font-size: 11px; font-weight: 700;
    color: %(muted)s; background: %(muted_back)s; }
QLabel#badge[tone="good"] { color: %(good)s; background: %(good_back)s; }
QLabel#badge[tone="warn"] { color: %(warn)s; background: %(warn_back)s; }
QLabel#badge[tone="bad"] { color: %(bad)s; background: %(bad_back)s; }
QPushButton {
    background: %(button_face)s; border: 1px solid %(button_edge)s; border-radius: 6px;
    padding: 3px 12px; min-height: 17px; min-width: 48px;
}
QPushButton:hover { background: %(button_face_hover)s; }
QPushButton:pressed { background: %(press)s; }
QPushButton:focus { border: 2px solid %(accent)s; padding: 2px 11px; }
QPushButton:disabled { color: %(disabled_text)s; background: transparent; border-color: %(border)s; }
QPushButton#primaryButton, QPushButton:default {
    background: %(primary_face)s; color: %(on_accent)s; border: 1px solid %(primary_edge)s; font-weight: 500;
}
QPushButton#primaryButton:hover, QPushButton:default:hover { background: %(primary_face_hover)s; }
QPushButton#primaryButton:pressed, QPushButton:default:pressed { background: %(fill_press)s; }
QPushButton#primaryButton:focus { border: 2px solid %(text)s; }
QPushButton#primaryButton:disabled {
    color: %(disabled_text)s; background: transparent; border: 1px solid %(border)s;
}
QPushButton#menuRow {
    background: transparent; border: none; border-radius: 6px; text-align: left; padding: 5px 10px;
}
QPushButton#menuRow:hover, QPushButton#menuRow:focus { background: %(selected)s; color: %(on_accent)s; }
QPushButton#menuRow:disabled { color: %(disabled_text)s; background: transparent; }
QLineEdit, QAbstractSpinBox, QListWidget#field {
    background: %(field)s; border: 1px solid %(field_border)s; border-radius: 6px;
    padding: 4px 7px; min-height: 18px;
    selection-background-color: %(accent_fill)s; selection-color: %(on_accent)s;
}
QLineEdit:focus, QAbstractSpinBox:focus, QListWidget#field:focus {
    border: 2px solid %(accent)s; padding: 3px 6px;
}
QLineEdit:disabled, QAbstractSpinBox:disabled {
    color: %(disabled_text)s; background: transparent; border-color: %(border)s;
}
QAbstractSpinBox { padding-right: 20px; }
QAbstractSpinBox:focus { padding-right: 19px; }
QAbstractSpinBox QLineEdit, QAbstractSpinBox QLineEdit:focus {
    background: transparent; border: none; padding: 0; min-height: 0;
}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
    subcontrol-origin: border; width: 20px; border: none; background: transparent;
}
QAbstractSpinBox::up-button { subcontrol-position: top right; }
QAbstractSpinBox::down-button { subcontrol-position: bottom right; }
QAbstractSpinBox::up-arrow, QAbstractSpinBox::down-arrow { image: none; width: 0; height: 0; }
QListWidget#field::item { padding: 3px 4px; border-radius: 4px; }
QListWidget#field::item:selected { background: %(selected)s; color: %(on_accent)s; }
QTableWidget { background: transparent; border: none; outline: none; }
QTableWidget::item { padding: 6px 0; border-bottom: 1px solid %(border)s; }
QTableWidget::item:selected { background: %(selection)s; color: %(text)s; }
QTableCornerButton::section { background: transparent; border: none; }
QHeaderView { background: transparent; border: none; }
QHeaderView::section {
    background: transparent; color: %(muted)s; border: none;
    border-bottom: 1px solid %(border)s; padding: 6px 3px;
}
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 11px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 2px; }
QScrollBar::handle { background: %(track)s; border-radius: 3px; }
QScrollBar::handle:hover { background: %(muted)s; }
QScrollBar::handle:vertical { min-height: 28px; }
QScrollBar::handle:horizontal { min-width: 28px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QMenu { background: %(card)s; border: 1px solid %(field_border)s; padding: 5px; }
QMenu#macMenu { border-radius: 9px; }
QMenu::item { padding: 5px 22px 5px 12px; border-radius: 5px; background: transparent; }
QMenu::item:selected { background: %(selected)s; color: %(on_accent)s; }
QMenu::item:disabled { color: %(disabled_text)s; background: transparent; }
QMenu::separator { height: 1px; background: %(border)s; margin: 5px 10px; }
QToolTip { background: %(card)s; color: %(text)s; border: 1px solid %(field_border)s; padding: 4px 6px; }
"""


def stylesheet(app: QApplication | None = None, dark: bool | None = None) -> str:
    return STYLE % {name: value.name() if isinstance(value, QColor) else value
                    for name, value in theme(app, dark).items()}


def ui_font(pixels: int, weight: QFont.Weight = QFont.Normal) -> QFont:
    """A heading or number font: Segoe UI Variable on Windows 11, Segoe UI before it."""
    font = QFont()
    font.setFamilies(["Segoe UI Variable Display", "Segoe UI"])
    font.setPixelSize(pixels)
    font.setWeight(weight)
    return font


def apply_style(app: QApplication, dark: bool | None = None) -> None:
    """Colour the whole app. Call again whenever Windows switches between light and dark."""
    app.setProperty("forcedDark", dark)
    if app.style().name().lower() != "fusion":
        app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI"])
    font.setPointSizeF(10)
    app.setFont(font)
    palette = QPalette()
    if dark is not None or not high_contrast():
        t = theme(app, dark)
        for role, name in (
            (QPalette.Window, "window"), (QPalette.WindowText, "text"), (QPalette.Base, "card"),
            (QPalette.AlternateBase, "window"), (QPalette.Text, "text"), (QPalette.Button, "button"),
            (QPalette.ButtonText, "text"), (QPalette.Highlight, "selected"),
            (QPalette.HighlightedText, "on_accent"), (QPalette.Accent, "accent"),
            (QPalette.PlaceholderText, "muted"), (QPalette.ToolTipBase, "card"),
            (QPalette.ToolTipText, "text"), (QPalette.Link, "accent"), (QPalette.Mid, "track"),
        ):
            palette.setColor(role, t[name])
        for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
            palette.setColor(QPalette.Disabled, role, t["disabled_text"])
    app.setPalette(palette)
    app.setStyleSheet(stylesheet(app, dark))


# ---------------------------------------------------------------- controls ----
class Switch(QCheckBox):
    """A check box drawn as a sliding switch."""

    def __init__(self, name: str = ""):
        super().__init__()
        self.setAccessibleName(name)
        self.setCursor(Qt.PointingHandCursor)
        self._slide = Motion(self, lambda _value: self.update(), 180)
        self._squash = Motion(self, lambda _value: self.update(), 120)
        self.toggled.connect(lambda on: self._slide.go(float(on)))
        self.pressed.connect(lambda: self._squash.go(1.0))
        self.released.connect(lambda: self._squash.go(0.0))

    def sizeHint(self) -> QSize:
        return QSize(40, 26)

    minimumSizeHint = sizeHint

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        palette = self.palette()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.45)
        track = QRectF(0, 0, 38, 22)
        track.moveCenter(QRectF(self.rect()).center())
        off, on = palette.color(QPalette.Mid), palette.color(QPalette.Accent)
        painter.setPen(QPen(palette.color(QPalette.WindowText), 1) if high_contrast() else Qt.NoPen)
        painter.setBrush(blend(off, on, self._slide.value))
        painter.drawRoundedRect(track, 11, 11)
        painter.setPen(QPen(QColor(0, 0, 0, 40), 0.5))
        painter.setBrush(QColor("#FFFFFF"))
        # The knob stretches towards the middle while it is held down.
        wide = 18 + 5 * self._squash.value
        left = track.left() + 2 + (track.width() - 4 - wide) * self._slide.value
        painter.drawRoundedRect(QRectF(left, track.top() + 2, wide, 18), 9, 9)
        if self.hasFocus():
            painter.setPen(QPen(palette.color(QPalette.Accent), 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(track.adjusted(-0.5, -1, 0.5, 1), 12, 12)


class _Stepper:
    """Draws the small up and down chevrons; style sheets can only do that with image files."""

    def __init__(self):
        super().__init__()
        self.lineEdit().setTextMargins(6, 0, 0, 0)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        group = QPalette.Active if self.isEnabled() else QPalette.Disabled
        painter.setPen(QPen(self.palette().color(group, QPalette.WindowText), 1.4,
                            Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for control, direction in ((QStyle.SC_SpinBoxUp, -1), (QStyle.SC_SpinBoxDown, 1)):
            rect = self.style().subControlRect(QStyle.CC_SpinBox, option, control, self)
            middle = QRectF(rect).center() - QPointF(1, direction)
            painter.drawPolyline([middle + QPointF(-3, -1.5 * direction),
                                  middle + QPointF(0, 1.5 * direction),
                                  middle + QPointF(3, -1.5 * direction)])


class SpinBox(_Stepper, QSpinBox):
    pass


class DoubleSpinBox(_Stepper, QDoubleSpinBox):
    pass


class RowLabel(QLabel):
    """A row's label. Clicking it flips the row's switch, like a check box's own text."""

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if (event.button() == Qt.LeftButton and isinstance(self.buddy(), Switch)
                and self.buddy().isEnabled() and self.rect().contains(event.position().toPoint())):
            self.buddy().click()


def heading_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    label.setContentsMargins(INSET + 2, 10, INSET + 2, 0)  # 2: the group's own border
    return label


def muted_label(text: str = "", wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName("mutedLabel")
    label.setWordWrap(wrap)
    return label


def note_label(text: str = "") -> QLabel:
    """Small print below a group or under a row's label."""
    label = muted_label(text)
    label.setObjectName("noteLabel")
    return label


def footnote(label: QLabel) -> QLabel:
    """Line small print up with the text inside the group above it."""
    label.setContentsMargins(INSET + 2, 0, INSET + 2, 0)
    return label


def value_label(text: str = "–") -> QLabel:
    """A row's value: quiet, on the right, and selectable so it can be copied."""
    label = QLabel(text)
    label.setObjectName("valueLabel")
    label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


class Group(QFrame):
    """A rounded panel of rows, separated by thin lines."""

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self._rows = QVBoxLayout(self)
        self._rows.setContentsMargins(1, 1, 1, 1)
        self._rows.setSpacing(0)

    def add(self, content: QWidget | QLayout) -> QWidget:
        """Add a full-width row."""
        if self._rows.count():
            line = QFrame()
            line.setObjectName("separator")
            line.setFixedHeight(1)
            inset = QHBoxLayout()
            inset.setContentsMargins(INSET, 0, INSET, 0)
            inset.addWidget(line)
            self._rows.addLayout(inset)
        row = QWidget()
        row.setObjectName("page")
        box = QVBoxLayout(row)
        box.setContentsMargins(INSET, 7, INSET, 7)
        if isinstance(content, QLayout):
            box.addLayout(content)
        else:
            box.addWidget(content)
        row.setMinimumHeight(42)
        self._rows.addWidget(row)
        return row

    def row(self, text: str, *controls: QWidget, note: QLabel | str = "") -> RowLabel:
        """Add a row: label on the left, controls on the right. The last control is the main one."""
        label = RowLabel(text)
        label.setWordWrap(True)
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addWidget(label)
        if note:
            words.addWidget(note_label(note) if isinstance(note, str) else note)
        line = QHBoxLayout()
        line.setSpacing(10)
        line.addLayout(words, 1)
        for control in controls:
            line.addWidget(control, 0, Qt.AlignVCenter)
        if controls:
            label.setBuddy(controls[-1])
            if isinstance(controls[-1], Switch) and not controls[-1].accessibleName():
                controls[-1].setAccessibleName(text)
        self.add(line)
        return label


def mac_menu(menu: QMenu) -> QMenu:
    """Round the corners of a pop-up menu."""
    menu.setObjectName("macMenu")
    menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WA_TranslucentBackground)
    return menu


# ----------------------------------------------------------------- sidebar ----
class _SidebarDelegate(QStyledItemDelegate):
    """Draws a shaded icon tile and the page name. The list draws the moving highlight."""

    def sizeHint(self, _option, _index) -> QSize:
        return QSize(SIDEBAR_WIDTH - 22, 34)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        palette = option.widget.palette()
        ink = palette.color(QPalette.WindowText)
        row = QRectF(option.rect).adjusted(0, 1, 0, -1)
        if option.widget.pill().contains(row.center()):
            ink = palette.color(QPalette.HighlightedText)
            if option.state & QStyle.State_HasFocus and option.state & QStyle.State_KeyboardFocusChange:
                painter.setPen(QPen(ink, 1.5))
                painter.drawRoundedRect(row.adjusted(2, 2, -2, -2), 6, 6)
        elif option.state & QStyle.State_MouseOver:
            shade = QColor(ink)
            shade.setAlphaF(0.07)
            painter.setPen(Qt.NoPen)
            painter.setBrush(shade)
            painter.drawRoundedRect(row, 8, 8)
        icon, colour = index.data(Qt.UserRole)
        paint_icon(painter, icon, QRectF(row.left() + 8, row.center().y() - 11, 22, 22), QColor(colour))
        painter.setFont(option.font)
        painter.setPen(ink)
        painter.drawText(row.adjusted(39, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft,
                         index.data(Qt.DisplayRole))
        painter.restore()


class _SidebarList(QListWidget):
    """A list whose highlight slides from one row to the next."""

    def __init__(self):
        super().__init__()
        self._slide = Motion(self, lambda _value: self.viewport().update(), 200)
        self.currentRowChanged.connect(self._follow)

    def _follow(self, row: int) -> None:
        self._slide.go(self.visualItemRect(self.item(row)).top() if row >= 0 else 0.0)

    def pill(self) -> QRectF:
        if self.currentRow() < 0:
            return QRectF()
        row = self.visualItemRect(self.currentItem())
        return QRectF(row.left(), self._slide.value + 1, row.width(), row.height() - 2)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.currentRow() >= 0:
            self._slide.jump(self.visualItemRect(self.currentItem()).top())

    def paintEvent(self, event) -> None:
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.palette().color(QPalette.Highlight))
        painter.drawRoundedRect(self.pill(), 8, 8)
        painter.end()
        super().paintEvent(event)


class _TitleBar(QLabel):
    """The page title. A hairline fades in below it once the page is scrolled."""

    def __init__(self):
        super().__init__()
        self.line = Motion(self, lambda _value: self.update(), 160)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setOpacity(self.line.value)
        painter.fillRect(0, self.height() - 1, self.width(), 1, theme()["border"])


def _glass_tint() -> tuple:
    t = theme()
    # A dark wallpaper would turn a light sidebar muddy, so light mode takes only a hint of it.
    return t["sidebar"], t["border"], 0.0 if high_contrast() else 0.2 if t["dark"] else 0.06


class _Light(QAbstractButton):
    def __init__(self, colour: str, symbol: str, name: str, parent: "TrafficLights"):
        super().__init__(parent)
        self._colour, self._symbol, self._group = QColor(colour), symbol, parent
        self.setFixedSize(20, 20)
        self.setFocusPolicy(Qt.NoFocus)  # title bar buttons are never in the Tab order
        self.setAccessibleName(name)
        self.setToolTip(name)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        lit = self.window().isActiveWindow() or self._group.hovered
        fill = self._colour if lit else self.palette().color(QPalette.Mid)
        if self.isDown():
            fill = fill.darker(125)
        painter.setPen(QPen(fill.darker(115), 0.8))
        painter.setBrush(fill)
        painter.drawEllipse(QPointF(10, 10), 6.3, 6.3)
        if not self._group.hovered:
            return
        painter.setPen(QPen(QColor(0, 0, 0, 160), 1.3, Qt.SolidLine, Qt.RoundCap))
        if self._symbol == "x":
            painter.drawLine(QPointF(7.8, 7.8), QPointF(12.2, 12.2))
            painter.drawLine(QPointF(12.2, 7.8), QPointF(7.8, 12.2))
        else:
            painter.drawLine(QPointF(7, 10), QPointF(13, 10))
            if self._symbol == "+":
                painter.drawLine(QPointF(10, 7), QPointF(10, 13))


class TrafficLights(QWidget):
    """The red, yellow and green window buttons."""

    def __init__(self):
        super().__init__()
        self.hovered = False
        self.close_button = _Light("#FF5F57", "x", "Close to the tray", self)
        self.minimise = _Light("#FEBC2E", "-", "Minimise", self)
        self.maximise = _Light("#28C840", "+", "Maximise or restore", self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for light in (self.close_button, self.minimise, self.maximise):
            layout.addWidget(light)
        self.close_button.clicked.connect(lambda: self.window().close())
        self.minimise.clicked.connect(lambda: self.window().showMinimized())
        self.maximise.clicked.connect(self._toggle_maximised)

    def _toggle_maximised(self) -> None:
        window = self.window()
        window.showNormal() if window.isMaximized() else window.showMaximized()

    def _hover(self, on: bool) -> None:
        self.hovered = on
        for light in self.findChildren(_Light):
            light.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._hover(True)

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hover(False)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._hover(False)


class SidebarPages(QWidget):
    """Pages chosen from a sidebar, with the page title in the window's top strip."""

    currentChanged = Signal(int)

    def __init__(self):
        super().__init__()
        self._scrolled = False
        self.lights = TrafficLights()
        self.list = _SidebarList()
        self.list.setObjectName("sidebarList")
        self.list.setItemDelegate(_SidebarDelegate(self.list))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setMouseTracking(True)
        self.list.setAccessibleName("Pages")
        self.list.currentRowChanged.connect(self._show)

        self.sidebar = Glass(_glass_tint)
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)
        top = QHBoxLayout()
        top.setContentsMargins(4, 0, 0, 2)
        top.addWidget(self.lights, 0, Qt.AlignLeft | Qt.AlignVCenter)
        strip = QWidget()
        strip.setObjectName("page")
        strip.setFixedHeight(TITLE_HEIGHT - GAP)
        strip.setLayout(top)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(10, 0, 10, 10)
        side.setSpacing(0)
        side.addWidget(strip)
        side.addWidget(self.list, 1)

        self.title = _TitleBar()
        self.title.setObjectName("pageTitle")
        self.title.setFixedHeight(TITLE_HEIGHT)
        self.title.setContentsMargins(MARGIN, 4, MARGIN, 0)
        self.stack = PageStack()
        content = QVBoxLayout()
        content.setSpacing(0)
        content.addWidget(self.title)
        content.addWidget(self.stack, 1)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        rail = QVBoxLayout()
        rail.setContentsMargins(GAP, GAP, 0, GAP)
        rail.addWidget(self.sidebar)
        layout.addLayout(rail)
        layout.addLayout(content, 1)
        for keys, step in (("Ctrl+Tab", 1), ("Ctrl+Shift+Tab", -1), ("Ctrl+PgDown", 1), ("Ctrl+PgUp", -1)):
            QShortcut(QKeySequence(keys), self, lambda step=step: self._step(step))

    def addPage(self, page: QWidget, name: str, icon: str, colour: str,
                tip: str = "", title: str = "") -> None:
        page.setProperty("title", title or name)
        self.stack.addWidget(page)
        area = page.findChild(SmoothScrollArea)
        if area:
            area.verticalScrollBar().valueChanged.connect(lambda _value: self._sync_line())
        item = QListWidgetItem(name)
        item.setData(Qt.UserRole, (icon, colour))
        item.setToolTip(tip)
        self.list.addItem(item)
        if self.list.count() == 1:
            self.list.setCurrentRow(0)

    def _show(self, row: int) -> None:
        if row < 0:
            return
        self.stack.show_page(row)
        self.title.setText(self.stack.currentWidget().property("title"))
        self._sync_line()
        self.currentChanged.emit(row)

    def _sync_line(self) -> None:
        area = self.currentWidget().findChild(SmoothScrollArea)
        scrolled = bool(area and area.verticalScrollBar().value() > 0)
        if scrolled != self._scrolled:
            self._scrolled = scrolled
            self.title.line.go(float(scrolled))

    def _step(self, step: int) -> None:
        self.list.setCurrentRow((self.list.currentRow() + step) % self.list.count())

    def currentWidget(self) -> QWidget:
        return self.stack.currentWidget()

    def setCurrentWidget(self, page: QWidget) -> None:
        self.list.setCurrentRow(self.stack.indexOf(page))


# ------------------------------------------------------------------ window ----
WM_NCCALCSIZE, WM_NCHITTEST = 0x0083, 0x0084
HTCLIENT, HTCAPTION = 1, 2
# Hit-test codes by (horizontal, vertical) edge: -1 is left or top, 1 is right or bottom.
EDGES = {(-1, 0): 10, (1, 0): 11, (0, -1): 12, (-1, -1): 13, (1, -1): 14,
         (0, 1): 15, (-1, 1): 16, (1, 1): 17}


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


def _user32():
    """A private handle, so these signatures cannot affect other code's ctypes calls."""
    user32 = ctypes.WinDLL("user32")
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo)]
    return user32


class MacWindow(QMainWindow):
    """A window without the Windows title bar that Windows still drags, snaps and resizes itself."""

    EDGE = 5

    def __init__(self):
        super().__init__()
        self._native = QGuiApplication.platformName() == "windows"
        self._api = _user32() if self._native else None
        self.setWindowFlag(Qt.FramelessWindowHint)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._native:
            return
        # Give the frameless window back its sizing frame and caption: Windows then keeps the
        # shadow, rounded corners, snapping and animations. WM_NCCALCSIZE hides the frame itself.
        handle, wanted = int(self.winId()), 0x00C00000 | 0x00040000 | 0x00020000 | 0x00010000 | 0x00080000
        style = self._api.GetWindowLongPtrW(handle, -16)
        if style & wanted != wanted:
            self._api.SetWindowLongPtrW(handle, -16, style | wanted)
            self._api.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == event.Type.ActivationChange:
            for light in self.findChildren(_Light):
                light.update()

    def centre_on_screen(self, width: int, height: int) -> None:
        """Place the window ourselves: with monitors at different scaling, the automatic first
        position can end up half off the screen and at the wrong size."""
        area = QGuiApplication.primaryScreen().availableGeometry()
        width, height = min(width, area.width()), min(height, area.height())
        self.setGeometry(area.x() + (area.width() - width) // 2,
                         area.y() + (area.height() - height) // 2, width, height)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        for glass in self.findChildren(Glass):
            glass.update()  # its tint depends on where the window is

    def hit_test(self, pos: QPoint) -> int:
        """What Windows should treat this point as: a resize edge, the title bar or content."""
        if not self.isMaximized():
            across = -1 if pos.x() < self.EDGE else 1 if pos.x() >= self.width() - self.EDGE else 0
            down = -1 if pos.y() < self.EDGE else 1 if pos.y() >= self.height() - self.EDGE else 0
            if (across, down) != (0, 0):
                return EDGES[across, down]
        if pos.y() < TITLE_HEIGHT and not isinstance(self.childAt(pos), QAbstractButton):
            return HTCAPTION
        return HTCLIENT

    def nativeEvent(self, event_type, message):
        if getattr(self, "_native", False) and event_type == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_NCCALCSIZE:
                if self._api.IsZoomed(msg.hWnd):
                    self._fit_maximised(msg)
                return True, 0
            if msg.message == WM_NCHITTEST:
                point = wintypes.POINT(ctypes.c_short(msg.lParam & 0xFFFF).value,
                                       ctypes.c_short(msg.lParam >> 16 & 0xFFFF).value)
                self._api.ScreenToClient(msg.hWnd, ctypes.byref(point))
                scale = self.devicePixelRatioF()
                return True, self.hit_test(QPoint(int(point.x // scale), int(point.y // scale)))
        return False, 0

    def _fit_maximised(self, msg) -> None:
        """Windows lets a maximised frame hang over the screen edges; keep the content inside."""
        info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
        rect = wintypes.RECT.from_address(msg.lParam)
        if not self._api.GetMonitorInfoW(self._api.MonitorFromRect(ctypes.byref(rect), 2), ctypes.byref(info)):
            return
        work, screen = info.rcWork, info.rcMonitor
        rect.left, rect.top = max(rect.left, work.left), max(rect.top, work.top)
        rect.right, rect.bottom = min(rect.right, work.right), min(rect.bottom, work.bottom)
        if (work.top, work.bottom) == (screen.top, screen.bottom):
            rect.bottom -= 1  # leave a line where an auto-hidden taskbar can be reached
