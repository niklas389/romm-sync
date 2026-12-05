"""Controller and keyboard navigation.

Qt 6 has no gamepad module, and in Steam's Game Mode a launched program gets
gamepad input, not mouse and keyboard. So this reads gamepads straight from
Linux evdev (/dev/input/event*), with no extra library, and turns them into
key presses:

    D-pad / left stick -> arrow keys     A -> Enter      B -> Escape
    LB / RB -> previous / next page      Start -> Menu   Y -> F5

Arrow keys (from a pad or a keyboard) move focus spatially to the nearest
control in that direction, so every screen works with a pad, a keyboard or a
mouse alike.
"""

from __future__ import annotations

import errno
import fcntl
import glob
import os
import struct
import time
from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSocketNotifier, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLineEdit,
    QScrollArea,
    QWidget,
)

# -- evdev ---------------------------------------------------------------------

EV_KEY, EV_ABS = 0x01, 0x03
BTN_SOUTH, BTN_EAST, BTN_C, BTN_NORTH, BTN_WEST = 0x130, 0x131, 0x132, 0x133, 0x134
BTN_TL, BTN_TR, BTN_SELECT, BTN_START = 0x136, 0x137, 0x13A, 0x13B
BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT = 0x220, 0x221, 0x222, 0x223
ABS_X, ABS_Y, ABS_HAT0X, ABS_HAT0Y = 0x00, 0x01, 0x10, 0x11

_EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux
_ABSINFO = struct.Struct("iiiiii")

KEY_PAGE_PREV = Qt.Key.Key_PageUp
KEY_PAGE_NEXT = Qt.Key.Key_PageDown

BUTTON_KEYS = {
    BTN_SOUTH: Qt.Key.Key_Return,
    BTN_EAST: Qt.Key.Key_Escape,
    BTN_WEST: Qt.Key.Key_F5,  # Y on Xbox-style pads (xpad reports it as BTN_WEST)
    BTN_TL: KEY_PAGE_PREV,
    BTN_TR: KEY_PAGE_NEXT,
    BTN_START: Qt.Key.Key_Menu,
    BTN_DPAD_UP: Qt.Key.Key_Up,
    BTN_DPAD_DOWN: Qt.Key.Key_Down,
    BTN_DPAD_LEFT: Qt.Key.Key_Left,
    BTN_DPAD_RIGHT: Qt.Key.Key_Right,
}


def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("E") << 8) | nr


def _eviocgbit(ev: int, length: int) -> int:
    return _ioc(2, 0x20 + ev, length)


def _eviocgabs(axis: int) -> int:
    return _ioc(2, 0x40 + axis, _ABSINFO.size)


def _has_bit(buf: bytes, bit: int) -> bool:
    return len(buf) > bit // 8 and bool(buf[bit // 8] & (1 << (bit % 8)))


def _is_gamepad(fd: int) -> bool:
    buf = bytearray(96)
    try:
        fcntl.ioctl(fd, _eviocgbit(EV_KEY, len(buf)), buf, True)
    except OSError:
        return False
    return _has_bit(bytes(buf), BTN_SOUTH)


class _Pad:
    def __init__(self, path: str, fd: int, owner: "Gamepads"):
        self.path = path
        self.fd = fd
        self.owner = owner
        self.axes: dict[int, tuple[int, int]] = {}
        for axis in (ABS_X, ABS_Y):
            buf = bytearray(_ABSINFO.size)
            try:
                fcntl.ioctl(fd, _eviocgabs(axis), buf, True)
                _value, lo, hi, *_ = _ABSINFO.unpack(bytes(buf))
                if hi > lo:
                    self.axes[axis] = (lo, hi)
            except OSError:
                pass
        self.stick: dict[int, int] = {ABS_X: 0, ABS_Y: 0}
        self.notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read)
        self.notifier.activated.connect(self.read)

    def close(self) -> None:
        self.notifier.setEnabled(False)
        self.notifier.deleteLater()
        try:
            os.close(self.fd)
        except OSError:
            pass

    def read(self) -> None:
        try:
            data = os.read(self.fd, _EVENT.size * 64)
        except BlockingIOError:
            return
        except OSError as e:
            if e.errno in (errno.ENODEV, errno.EIO):
                self.owner.drop(self)
            return
        for off in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
            _s, _us, etype, code, value = _EVENT.unpack_from(data, off)
            if etype == EV_KEY and code in BUTTON_KEYS:
                self.owner.button(BUTTON_KEYS[code], value != 0)
            elif etype == EV_ABS and code in (ABS_HAT0X, ABS_HAT0Y):
                neg, pos = (
                    (Qt.Key.Key_Left, Qt.Key.Key_Right)
                    if code == ABS_HAT0X
                    else (Qt.Key.Key_Up, Qt.Key.Key_Down)
                )
                self.owner.button(neg, value < 0)
                self.owner.button(pos, value > 0)
            elif etype == EV_ABS and code in self.axes:
                lo, hi = self.axes[code]
                centre, half = (lo + hi) / 2, (hi - lo) / 2
                norm = (value - centre) / half
                state = -1 if norm < -0.55 else 1 if norm > 0.55 else 0
                if state != self.stick[code]:
                    self.stick[code] = state
                    neg, pos = (
                        (Qt.Key.Key_Left, Qt.Key.Key_Right)
                        if code == ABS_X
                        else (Qt.Key.Key_Up, Qt.Key.Key_Down)
                    )
                    self.owner.button(neg, state < 0)
                    self.owner.button(pos, state > 0)


class Gamepads(QObject):
    """Watches /dev/input for gamepads and posts key presses to the focused widget."""

    REPEATABLE = {Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right}

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.pads: dict[str, _Pad] = {}
        self.held: Optional[Qt.Key] = None
        self.last_press: dict[Qt.Key, float] = {}
        self.repeat = QTimer(self)
        self.repeat.timeout.connect(self._repeat)
        self.scan_timer = QTimer(self)
        self.scan_timer.timeout.connect(self.scan)
        self.scan_timer.start(3000)
        self.scan()

    @property
    def connected(self) -> bool:
        return bool(self.pads)

    def scan(self) -> None:
        for path in sorted(glob.glob("/dev/input/event*")):
            if path in self.pads:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                continue
            if _is_gamepad(fd):
                self.pads[path] = _Pad(path, fd, self)
            else:
                os.close(fd)

    def drop(self, pad: _Pad) -> None:
        self.pads.pop(pad.path, None)
        pad.close()

    def button(self, key: Qt.Key, pressed: bool) -> None:
        if pressed:
            # In Game Mode a press can arrive twice: from the real pad and from
            # Steam's virtual pad. Ignore the echo.
            now = time.monotonic()
            if now - self.last_press.get(key, 0.0) < 0.06:
                return
            self.last_press[key] = now
            if not _send(key):
                return
            if key in self.REPEATABLE:
                self.held = key
                self.repeat.start(380)
        elif self.held == key:
            self.held = None
            self.repeat.stop()

    def _repeat(self) -> None:
        if self.held is None:
            self.repeat.stop()
            return
        self.repeat.setInterval(110)
        _send(self.held)


def _send(key: Qt.Key) -> bool:
    """Post a key press to the active window's focused widget. Only while one of
    our windows is active, so a pad never drives us behind the game."""
    window = QApplication.activeWindow()
    if window is None:
        return False
    target = QApplication.focusWidget() or window
    for etype in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.postEvent(target, QKeyEvent(etype, key, Qt.KeyboardModifier.NoModifier))
    return True


# -- spatial focus ------------------------------------------------------------

ARROWS = {
    Qt.Key.Key_Up: (0, -1),
    Qt.Key.Key_Down: (0, 1),
    Qt.Key.Key_Left: (-1, 0),
    Qt.Key.Key_Right: (1, 0),
}


def _focusable(w: QWidget, window: QWidget) -> bool:
    return (
        w.isVisibleTo(window)
        and w.isEnabled()
        and bool(w.focusPolicy() & Qt.FocusPolicy.TabFocus)
        and not w.property("skipNav")
    )


def _rect_in(w: QWidget, window: QWidget) -> QRect:
    return QRect(w.mapTo(window, QPoint(0, 0)), w.size())


def move_focus(direction: tuple[int, int], current: QWidget) -> bool:
    window = current.window()
    here = _rect_in(current, window)
    cx, cy = here.center().x(), here.center().y()
    dx, dy = direction
    best, best_score = None, None
    for w in window.findChildren(QWidget):
        if w is current or not _focusable(w, window) or current.isAncestorOf(w):
            continue
        r = _rect_in(w, window)
        # Must lie beyond the current widget's edge in that direction.
        if dx > 0 and r.left() < here.right() - 4:
            continue
        if dx < 0 and r.right() > here.left() + 4:
            continue
        if dy > 0 and r.top() < here.bottom() - 4:
            continue
        if dy < 0 and r.bottom() > here.top() + 4:
            continue
        wx, wy = r.center().x(), r.center().y()
        if dx:
            primary = abs(wx - cx)
            overlap = not (r.bottom() < here.top() or r.top() > here.bottom())
            secondary = 0 if overlap else abs(wy - cy)
        else:
            primary = abs(wy - cy)
            overlap = not (r.right() < here.left() or r.left() > here.right())
            secondary = 0 if overlap else abs(wx - cx)
        score = primary + secondary * 3
        if best_score is None or score < best_score:
            best, best_score = w, score
    if best is None:
        return False
    best.setFocus(Qt.FocusReason.OtherFocusReason)
    reveal(best)
    return True


def reveal(w: QWidget) -> None:
    p = w.parentWidget()
    while p is not None:
        if isinstance(p, QScrollArea):
            p.ensureWidgetVisible(w, 24, 24)
            return
        p = p.parentWidget()


class NavigationFilter(QObject):
    """Application-wide: arrows move focus, Enter clicks buttons."""

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.BackButton
            and isinstance(obj, QWidget)
        ):
            # The mouse's side "back" button does what B / Escape does.
            from romm_sync.gui.widgets import press_key

            press_key(Qt.Key.Key_Escape)
            return True
        if event.type() != QEvent.Type.KeyPress or not isinstance(obj, QWidget):
            return False
        key = event.key()
        focus = QApplication.focusWidget()
        if focus is None or obj is not focus:
            return False
        if key in ARROWS:
            if isinstance(focus, QLineEdit) and key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                return False
            if isinstance(focus, QAbstractSpinBox) and key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                return False
            if isinstance(focus, QAbstractItemView):
                model = focus.model()
                row = focus.currentIndex().row()
                last = (model.rowCount() - 1) if model else -1
                if (key == Qt.Key.Key_Up and row > 0) or (
                    key == Qt.Key.Key_Down and 0 <= row < last
                ):
                    return False
                if key == Qt.Key.Key_Down and row < 0 and last >= 0:
                    return False
            return move_focus(ARROWS[key], focus)
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if isinstance(focus, QAbstractButton):
                if focus.isEnabled():
                    focus.animateClick()
                return True
            if isinstance(focus, QComboBox):
                focus.showPopup()
                return True
        return False
