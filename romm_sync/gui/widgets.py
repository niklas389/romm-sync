"""Shared widgets: cards, covers, spinner, status pills, QR code, hint bar."""

from __future__ import annotations

import hashlib
import weakref
from typing import Callable, Optional

from PySide6.QtCore import (
    QEvent,
    QEasingCurve,
    QObject,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QImage, QKeyEvent, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from romm_sync import paths
from romm_sync.gui import theme


def label(text: str = "", role: Optional[str] = None, wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if role:
        w.setProperty("role", role)
    w.setWordWrap(wrap)
    return w


def button(text: str, role: Optional[str] = None, on_click: Optional[Callable] = None) -> QPushButton:
    b = QPushButton(text)
    if role:
        b.setProperty("role", role)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    if on_click:
        b.clicked.connect(on_click)
    return b


def restyle(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


# -- background work ---------------------------------------------------------


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(object)


class _Job(QRunnable):
    def __init__(self, fn: Callable, signals: _Signals):
        super().__init__()
        self.fn = fn
        self.signals = signals

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as e:  # handed to the UI thread
            signal, value = self.signals.failed, e
        else:
            signal, value = self.signals.done, result
        try:
            signal.emit(value)
        except RuntimeError:
            pass  # the page that asked was closed or rebuilt meanwhile


_alive: set[_Signals] = set()


def run_async(
    fn: Callable,
    on_done: Optional[Callable] = None,
    on_error: Optional[Callable] = None,
    context: Optional[QObject] = None,
) -> None:
    """Run `fn` on a worker thread; call back on the UI thread."""
    sig = _Signals()
    _alive.add(sig)

    def finish(cb, value):
        _alive.discard(sig)
        if cb and (context is None or _is_alive(context)):
            cb(value)

    sig.done.connect(lambda v: finish(on_done, v))
    sig.failed.connect(lambda e: finish(on_error, e))
    QThreadPool.globalInstance().start(_Job(fn, sig))


def _is_alive(obj: QObject) -> bool:
    try:
        obj.objectName()
        return True
    except RuntimeError:
        return False


# -- cards -------------------------------------------------------------------


class Card(QFrame):
    """A panel that lights up while any control inside it has focus."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setProperty("role", "card")
        self.setProperty("focusWithin", False)
        QApplication.instance().focusChanged.connect(self._focus_changed)

    def _focus_changed(self, _old, new) -> None:
        try:
            inside = new is not None and (new is self or self.isAncestorOf(new))
        except RuntimeError:
            return
        if inside != self.property("focusWithin"):
            self.setProperty("focusWithin", inside)
            restyle(self)


class ChoiceCard(QFrame):
    """A big focusable tile that acts as a button (Enter, A, click)."""

    activated = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setProperty("role", "choice")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def keyPressEvent(self, e):  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()  # the release comes back here
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.setFocus()
            self.activated.emit()
        super().mouseReleaseEvent(e)


# -- covers ------------------------------------------------------------------


def _cover_cache_path(key: str):
    d = paths.cache_dir() / "covers"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha1(key.encode()).hexdigest() + ".img")


def cached_cover(path: str) -> Optional[bytes]:
    p = _cover_cache_path(path)
    return p.read_bytes() if p.exists() else None


def store_cover(path: str, data: bytes) -> None:
    _cover_cache_path(path).write_bytes(data)


# -- backdrop --------------------------------------------------------------------

_blur_cache: dict[str, QImage] = {}


def blurred(data: bytes, key: str = "", radius: float = 28.0) -> Optional[QImage]:
    """A soft, blurred copy of an image, small enough to scale up cheaply."""
    if key and key in _blur_cache:
        return _blur_cache[key]
    from PySide6.QtWidgets import QGraphicsBlurEffect, QGraphicsPixmapItem, QGraphicsScene

    src = QImage.fromData(data)
    if src.isNull():
        return None
    src = src.scaled(480, 480, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    scene = QGraphicsScene()
    item = QGraphicsPixmapItem(QPixmap.fromImage(src))
    effect = QGraphicsBlurEffect()
    effect.setBlurRadius(radius)
    effect.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
    item.setGraphicsEffect(effect)
    scene.addItem(item)
    # Render a margin inside the edges: blurring fades the borders to transparent.
    m = radius
    out = QImage(int(src.width() - 2 * m), int(src.height() - 2 * m), QImage.Format.Format_ARGB32_Premultiplied)
    if out.width() <= 0 or out.height() <= 0:
        return None
    out.fill(Qt.GlobalColor.black)
    p = QPainter(out)
    scene.render(p, QRectF(out.rect()), QRectF(m, m, out.width(), out.height()))
    p.end()
    if key:
        _blur_cache[key] = out
    return out


class Backdrop(QWidget):
    """A game's picture, blurred and dimmed, filling the space behind a page."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.image: Optional[QImage] = None
        self.path = ""
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_data(self, data: Optional[bytes], key: str = "") -> None:
        img = blurred(data, key) if data else None
        if img is not None:
            self.image = img
            self.update()

    def load(self, client, *paths: str) -> None:
        """Show the first of `paths` that loads; cached ones at once."""
        paths = tuple(p for p in paths if p)
        if not paths:
            return
        self.path = paths[0]
        for p in paths:
            data = cached_cover(p)
            if data:
                self.set_data(data, p)
                if p == paths[0]:
                    return
                break
        if client is None:
            return
        first = paths[0]

        def fetch():
            blob = client.fetch_asset(first)
            store_cover(first, blob)
            return blob

        def show(blob) -> None:
            if self.path == first:
                self.set_data(blob, first)

        run_async(fetch, show, lambda _e: None, context=self)

    def clear(self) -> None:
        self.image = None
        self.path = ""
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        r = QRectF(self.rect())
        p.fillRect(r, QColor(theme.BG))
        if self.image is not None:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            iw, ih = self.image.width(), self.image.height()
            scale = max(r.width() / iw, r.height() / ih)
            w, h = iw * scale, ih * scale
            p.setOpacity(0.75)
            p.drawImage(QRectF((r.width() - w) / 2, (r.height() - h) / 2, w, h), self.image)
            p.setOpacity(1.0)
        g = QLinearGradient(0, 0, 0, r.height())
        g.setColorAt(0, QColor(14, 16, 20, 95))
        g.setColorAt(0.55, QColor(14, 16, 20, 175))
        g.setColorAt(1, QColor(14, 16, 20, 245))
        p.fillRect(r, g)


_SMALL_WORDS = {"the", "a", "an", "of", "and", "der", "die", "das", "le", "la"}


def cover_initials(title: str) -> str:
    words = [w for w in title.split(":")[0].split() if w[:1].isalnum()]
    big = [w for w in words if w.lower() not in _SMALL_WORDS] or words
    return "".join(w[0] for w in big[:2]).upper() or "?"


class Cover(QWidget):
    """Game cover with rounded corners; a coloured initial while none is loaded."""

    def __init__(self, title: str, w: int, h: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.title = title or "?"
        self.image: Optional[QImage] = None
        self.setFixedSize(w, h)
        self.radius = max(8, w // 14)

    def set_image_data(self, data: Optional[bytes]) -> None:
        if not data:
            return
        img = QImage.fromData(data)
        if not img.isNull():
            self.image = img
            self.update()

    def load(self, client, path: str) -> None:
        if not path:
            return
        data = cached_cover(path)
        if data:
            self.set_image_data(data)
            return

        def fetch():
            blob = client.fetch_asset(path)
            store_cover(path, blob)
            return blob

        run_async(fetch, self.set_image_data, lambda _e: None, context=self)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(r, self.radius, self.radius)
        p.setClipPath(clip)
        if self.image:
            scaled = self.image.scaled(
                self.size() * self.devicePixelRatioF(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(self.devicePixelRatioF())
            sw = scaled.width() / self.devicePixelRatioF()
            sh = scaled.height() / self.devicePixelRatioF()
            p.drawImage(QRectF((r.width() - sw) / 2, (r.height() - sh) / 2, sw, sh), scaled)
        else:
            hue = int(hashlib.md5(self.title.encode()).hexdigest()[:4], 16) % 360
            g = QLinearGradient(0, 0, r.width(), r.height())
            g.setColorAt(0, QColor.fromHsl(hue, 120, 70))
            g.setColorAt(1, QColor.fromHsl((hue + 40) % 360, 110, 35))
            p.fillRect(r, g)
            f = QFont(self.font())
            f.setPixelSize(int(r.height() * 0.32))
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor(255, 255, 255, 220))
            initials = cover_initials(self.title)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, initials)


# -- status ------------------------------------------------------------------

STATUS_STYLE = {
    "in_sync": ("Up to date", theme.OK),
    "uploaded": ("Uploaded", theme.OK),
    "downloaded": ("Downloaded", theme.INFO),
    "empty": ("No save yet", theme.MUTED),
    "changed": ("Changed here", theme.WARN),
    "offline": ("Offline", theme.WARN),
    "error": ("Error", theme.BAD),
    "conflict_skipped": ("Conflict", theme.WARN),
    "deleted_on_server": ("Deleted on RomM", theme.WARN),
    "never": ("Never synced", theme.MUTED),
    "syncing": ("Syncing…", theme.ACCENT),
}


class Pill(QLabel):
    def __init__(self, status: str = "never", text: Optional[str] = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setProperty("role", "pill")
        self.set_status(status, text)

    def set_status(self, status: str, text: Optional[str] = None) -> None:
        name, colour = STATUS_STYLE.get(status, (status, theme.MUTED))
        c = QColor(colour)
        self.setText(f"●  {text or name}")
        self.setStyleSheet(
            f"color: {colour}; background: rgba({c.red()},{c.green()},{c.blue()},38);"
        )


class Spinner(QWidget):
    """An arc that turns; or a check / cross once finished."""

    def __init__(self, size: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.angle = 0
        self.state = "spin"
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(16)

    def _tick(self) -> None:
        self.angle = (self.angle + 6) % 360
        self.update()

    def set_state(self, state: str) -> None:
        """spin | ok | warn | bad"""
        self.state = state
        if state == "spin":
            self.timer.start(16)
        else:
            self.timer.stop()
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width()
        w = max(3.0, s / 12)
        r = QRectF(w, w, s - 2 * w, s - 2 * w)
        p.setPen(QPen(QColor(theme.RAISED), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(r)
        if self.state == "spin":
            p.setPen(QPen(QColor(theme.ACCENT), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(r, int(-self.angle * 16), int(100 * 16))
            return
        colour = {"ok": theme.OK, "warn": theme.WARN, "bad": theme.BAD}[self.state]
        p.setPen(QPen(QColor(colour), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(r)
        path = QPainterPath()
        if self.state == "ok":
            path.moveTo(s * 0.30, s * 0.52)
            path.lineTo(s * 0.45, s * 0.66)
            path.lineTo(s * 0.71, s * 0.38)
        elif self.state == "bad":
            path.moveTo(s * 0.36, s * 0.36)
            path.lineTo(s * 0.64, s * 0.64)
            path.moveTo(s * 0.64, s * 0.36)
            path.lineTo(s * 0.36, s * 0.64)
        else:
            path.moveTo(s * 0.5, s * 0.30)
            path.lineTo(s * 0.5, s * 0.56)
            path.moveTo(s * 0.5, s * 0.70)
            path.lineTo(s * 0.5, s * 0.71)
        p.drawPath(path)


class QrCode(QWidget):
    """A QR code (needs the optional `qrcode` package; hides itself without it)."""

    def __init__(self, size: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.matrix: list[list[bool]] = []
        self.setFixedSize(size, size)

    @staticmethod
    def available() -> bool:
        try:
            import qrcode  # noqa: F401
        except ImportError:
            return False
        return True

    def set_text(self, text: str) -> None:
        try:
            import qrcode
        except ImportError:
            self.hide()
            return
        qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(text)
        qr.make(fit=True)
        self.matrix = qr.get_matrix()
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        if not self.matrix:
            return
        p = QPainter(self)
        n = len(self.matrix)
        cell = self.width() / n
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 12, 12)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillPath(clip, QColor("white"))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        black = QColor("#111")
        for y, row in enumerate(self.matrix):
            for x, on in enumerate(row):
                if on:
                    p.fillRect(QRectF(x * cell, y * cell, cell + 0.5, cell + 0.5), black)


class HintBar(QWidget):
    """Bottom bar with controller / keyboard hints, e.g. [A] Select  [B] Back."""

    def __init__(self, m: theme.Metrics, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("HintBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.m = m
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(m.px(24), m.px(10), m.px(24), m.px(10))
        self.row.setSpacing(m.px(22))

    def set_hints(self, hints: list[tuple[str, str]]) -> None:
        clear_layout(self.row)
        self.row.addStretch(1)
        for glyph, text in hints:
            self.row.addWidget(self._hint(glyph, text))

    def _hint(self, glyph: str, text: str) -> QWidget:
        key = HINT_KEYS.get(glyph)
        w = _ClickableHint(key) if key is not None else QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(self.m.px(8))
        g = QLabel(glyph)
        size = self.m.px(26)
        g.setFixedHeight(size)
        g.setMinimumWidth(size)
        g.setAlignment(Qt.AlignmentFlag.AlignCenter)
        colour = {"A": theme.OK, "B": theme.BAD, "Y": theme.WARN, "X": theme.INFO}.get(glyph, theme.MUTED)
        g.setStyleSheet(
            f"background: {theme.RAISED}; border: 2px solid {colour}; color: {colour};"
            f" border-radius: {size // 2}px; font-weight: 800; font-size: {self.m.px(12)}px;"
            f" padding: 0 {self.m.px(6)}px;"
        )
        t = QLabel(text)
        t.setProperty("role", "muted")
        h.addWidget(g)
        h.addWidget(t)
        return w


# Hints a mouse can click: they do what the controller button does.
HINT_KEYS = {"B": Qt.Key.Key_Escape, "Y": Qt.Key.Key_F5}


def press_key(key: Qt.Key) -> None:
    """Act as if `key` was pressed where the keyboard focus is."""
    target = QApplication.focusWidget() or QApplication.activeWindow()
    if target is None:
        return
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(target, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))


class _ClickableHint(QWidget):
    def __init__(self, key: Qt.Key, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.key = key
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # the focus stays where it is

    def mouseReleaseEvent(self, e):  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            press_key(self.key)
        super().mouseReleaseEvent(e)


def back_button(on_click: Callable, text: str = "Back") -> QPushButton:
    """A visible way back, for mouse and touch (B and Escape do the same)."""
    return button(f"‹  {text}", "ghost", on_click)


class _TapGuard(QObject):
    """Tell a tap from a scroll in touch-scrolled areas.

    A finger that scrolls a list still sends a press and a release to the card
    or button it started on, and as that widget moves along with the finger,
    the release lands inside it: a click. Here a release counts only when the
    finger stayed in place and the list was not moving; otherwise the widget
    gets a release outside itself, which cancels the click."""

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self.viewports: "weakref.WeakSet[QWidget]" = weakref.WeakSet()
        self.press = None  # (widget, global position, cancelled)
        self.sending = False

    def _viewport(self, w: QWidget) -> Optional[QWidget]:
        while w is not None:
            if w in self.viewports:
                return w
            w = w.parentWidget()
        return None

    @staticmethod
    def _moving(viewport: QWidget) -> bool:
        from PySide6.QtWidgets import QScroller

        if not QScroller.hasScroller(viewport):
            return False
        return QScroller.scroller(viewport).state() in (
            QScroller.State.Dragging,
            QScroller.State.Scrolling,
        )

    @staticmethod
    def slop() -> int:
        return max(QApplication.styleHints().startDragDistance() * 2, 20)

    def _same_press(self, obj: QWidget, e) -> bool:
        """The press is the one recorded, passed on to a parent of its widget."""
        if self.press is None or self.press[1] != e.globalPosition():
            return False
        return obj is self.press[0] or obj.isAncestorOf(self.press[0])

    def eventFilter(self, obj, e):  # noqa: N802
        if self.sending or not isinstance(obj, QWidget):
            return False
        t = e.type()
        if t == QEvent.Type.MouseButtonPress and e.button() == Qt.MouseButton.LeftButton:
            vp = self._viewport(obj)
            if vp is None:
                self.press = None
            elif not self._same_press(obj, e):
                # A touch during a fling stops the list; it is not a tap.
                self.press = (obj, e.globalPosition(), self._moving(vp))
        elif t == QEvent.Type.MouseButtonRelease and e.button() == Qt.MouseButton.LeftButton:
            press, self.press = self.press, None
            if press is None or press[0] is not obj:
                return False
            _w, start, cancelled = press
            moved = (e.globalPosition() - start).manhattanLength() > self.slop()
            vp = self._viewport(obj)
            if cancelled or moved or (vp is not None and self._moving(vp)):
                outside = QPointF(-100000.0, -100000.0)
                release = QMouseEvent(
                    QEvent.Type.MouseButtonRelease, outside, outside,
                    e.button(), e.buttons(), e.modifiers(),
                )
                self.sending = True
                try:
                    QApplication.sendEvent(obj, release)
                finally:
                    self.sending = False
                return True
        return False


def _tap_guard() -> _TapGuard:
    app = QApplication.instance()
    guard = getattr(app, "_romm_tap_guard", None)
    if guard is None:
        guard = _TapGuard(app)
        app.installEventFilter(guard)
        app._romm_tap_guard = guard
    return guard


def touch_scroll(area: QWidget, big: bool = False) -> None:
    """Scroll by dragging with a finger; in big mode (Game Mode) also by dragging
    with the left button, which is how some touch screens arrive there. A drag
    never clicks what it started on (see _TapGuard)."""
    from PySide6.QtWidgets import QAbstractScrollArea, QScroller, QScrollerProperties

    viewport = area.viewport() if isinstance(area, QAbstractScrollArea) else area
    _tap_guard().viewports.add(viewport)
    QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
    if big:
        QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.LeftMouseButtonGesture)
    scroller = QScroller.scroller(viewport)
    props = scroller.scrollerProperties()
    off = QScrollerProperties.OvershootPolicy.OvershootAlwaysOff
    props.setScrollMetric(QScrollerProperties.ScrollMetric.HorizontalOvershootPolicy, off)
    props.setScrollMetric(QScrollerProperties.ScrollMetric.VerticalOvershootPolicy, off)
    scroller.setScrollerProperties(props)


def clear_layout(layout) -> None:
    """Remove and delete everything in a layout (hidden at once, deleted later)."""
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def fade_in(w: QWidget, ms: int = 220) -> None:
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", w)
    anim.setDuration(ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    anim.finished.connect(lambda: w.setGraphicsEffect(None))
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)


def hline() -> QFrame:
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet(f"background: {theme.BORDER};")
    return f


def expanding() -> QSizePolicy:
    return QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

