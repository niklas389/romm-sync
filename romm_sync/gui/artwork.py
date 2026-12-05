"""Library artwork for the romm-sync Steam shortcut, drawn with Qt.

Without artwork, a non-Steam game shows as a grey tile in Game Mode. These are
the images Steam reads from userdata/<account>/config/grid/:

    <appid>p.png      portrait capsule   600 x 900   (library grid)
    <appid>.png       wide capsule       920 x 430   (recent games)
    <appid>_hero.png  hero               1920 x 620  (game page banner)
    <appid>_logo.png  logo               transparent, drawn over the hero
    <appid>_icon.png  icon               256 x 256
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtSvg import QSvgRenderer

from romm_sync.gui import theme

ICON_SVG = Path(__file__).resolve().parent / "assets" / "romm-sync.svg"
TITLE = "romm-sync"
SUBTITLE = "Save sync for RomM"


def _image(w: int, h: int, transparent: bool = False) -> QImage:
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent if transparent else QColor(theme.BG))
    return img


def _background(p: QPainter, w: int, h: int) -> None:
    base = QLinearGradient(0, 0, w, h)
    base.setColorAt(0, QColor("#1a1330"))
    base.setColorAt(1, QColor(theme.BG))
    p.fillRect(0, 0, w, h, base)
    glow = QRadialGradient(w * 0.78, h * 0.2, max(w, h) * 0.7)
    c = QColor(theme.ACCENT)
    c.setAlpha(110)
    glow.setColorAt(0, c)
    glow.setColorAt(1, QColor(0, 0, 0, 0))
    p.fillRect(0, 0, w, h, glow)


def _icon(p: QPainter, rect: QRectF) -> None:
    QSvgRenderer(str(ICON_SVG)).render(p, rect)


def _text(p: QPainter, rect: QRectF, text: str, px: int, color: str, bold: bool, align) -> None:
    f = QFont()
    f.setPixelSize(px)
    f.setBold(bold)
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(rect, int(align), text)


def _painter(img: QImage) -> QPainter:
    p = QPainter(img)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    return p


def portrait() -> QImage:
    w, h = 600, 900
    img = _image(w, h)
    p = _painter(img)
    _background(p, w, h)
    _icon(p, QRectF(150, 230, 300, 300))
    _text(p, QRectF(0, 570, w, 80), TITLE, 64, theme.TEXT, True, Qt.AlignmentFlag.AlignHCenter)
    _text(p, QRectF(0, 650, w, 50), SUBTITLE, 30, theme.MUTED, False, Qt.AlignmentFlag.AlignHCenter)
    p.end()
    return img


def wide(w: int = 920, h: int = 430) -> QImage:
    img = _image(w, h)
    p = _painter(img)
    _background(p, w, h)
    s = h * 0.5
    x = w * 0.09
    _icon(p, QRectF(x, (h - s) / 2, s, s))
    tx = x + s + w * 0.05
    left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom
    _text(p, QRectF(tx, 0, w - tx, h / 2 + 8), TITLE, int(h * 0.16), theme.TEXT, True, left)
    _text(p, QRectF(tx, h / 2 + 12, w - tx, h * 0.12), SUBTITLE, int(h * 0.075), theme.MUTED, False,
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    p.end()
    return img


def hero() -> QImage:
    w, h = 1920, 620
    img = _image(w, h)
    p = _painter(img)
    _background(p, w, h)
    # Large faint icon on the right; Steam draws the logo on the left.
    p.setOpacity(0.12)
    _icon(p, QRectF(w - 820, -60, 740, 740))
    p.end()
    return img


def logo() -> QImage:
    w, h = 1000, 260
    img = _image(w, h, transparent=True)
    p = _painter(img)
    _icon(p, QRectF(0, 20, 220, 220))
    _text(p, QRectF(260, 0, w - 260, h), TITLE, 120, theme.TEXT, True,
          Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    p.end()
    return img


def icon(size: int = 256) -> QImage:
    img = _image(size, size, transparent=True)
    p = _painter(img)
    _icon(p, QRectF(0, 0, size, size))
    p.end()
    return img


def render_all(folder: Path) -> dict[str, Path]:
    """Draw every image into `folder`. Must run on the UI thread."""
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, make in (("p", portrait), ("", wide), ("_hero", hero), ("_logo", logo), ("_icon", icon)):
        path = folder / f"romm-sync{name}.png"
        if not make().save(str(path)):
            raise OSError(f"could not write {path}")
        out[name] = path
    return out


def installer(images: dict[str, Path]):
    """The `artwork` callback for steam.add_to_steam: copies the drawn images
    into Steam's grid folder under the shortcut's id. Safe on any thread."""

    def install(grid: Path, appid: int) -> None:
        for suffix, src in images.items():
            shutil.copyfile(src, grid / f"{appid}{suffix}.png")

    return install


# -- games -------------------------------------------------------------------------


def _load(data: Optional[bytes]) -> Optional[QImage]:
    if not data:
        return None
    img = QImage.fromData(data)
    return None if img.isNull() else img


def _fill(p: QPainter, img: QImage, rect: QRectF, focus_y: float = 0.4) -> None:
    """Draw `img` to cover `rect`, cropping what does not fit."""
    scale = max(rect.width() / img.width(), rect.height() / img.height())
    w, h = img.width() * scale, img.height() * scale
    x = rect.x() + (rect.width() - w) / 2
    y = rect.y() + (rect.height() - h) * focus_y
    p.drawImage(QRectF(x, y, w, h), img)


def _contain(p: QPainter, img: QImage, rect: QRectF) -> None:
    scale = min(rect.width() / img.width(), rect.height() / img.height())
    w, h = img.width() * scale, img.height() * scale
    p.drawImage(QRectF(rect.x() + (rect.width() - w) / 2, rect.y() + (rect.height() - h) / 2, w, h), img)


def _dim(p: QPainter, w: int, h: int, top: int, bottom: int) -> None:
    g = QLinearGradient(0, 0, 0, h)
    g.setColorAt(0, QColor(14, 16, 20, top))
    g.setColorAt(1, QColor(14, 16, 20, bottom))
    p.fillRect(0, 0, w, h, g)


def game_images(
    folder: Path,
    title: str,
    cover: Optional[bytes],
    backdrop: Optional[bytes],
    logo: Optional[bytes],
) -> dict[str, Path]:
    """Steam library images for one game, from its RomM media. Must run on the UI thread.

    Returns suffix -> file for what could be made (see the module doc for names)."""
    from romm_sync.gui.widgets import blurred

    folder.mkdir(parents=True, exist_ok=True)
    cov, back, log_img = _load(cover), _load(backdrop), _load(logo)
    real_backdrop = back is not None and backdrop != cover
    out: dict[str, Path] = {}

    def save(suffix: str, img: QImage) -> None:
        path = folder / f"art{suffix or '_wide'}.png"
        if img.save(str(path)):
            out[suffix] = path

    if cov is not None:
        img = _image(600, 900)
        p = _painter(img)
        _fill(p, cov, QRectF(0, 0, 600, 900), 0.5)
        p.end()
        save("p", img)

    # The hero: background art; else the cover, blurred.
    hero_src = back if real_backdrop else None
    soft = None
    if hero_src is None and (backdrop or cover):
        soft = blurred(backdrop or cover, "")
    if hero_src is not None or soft is not None:
        img = _image(1920, 620)
        p = _painter(img)
        if hero_src is not None:
            _fill(p, hero_src, QRectF(0, 0, 1920, 620), 0.35)
        else:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            _fill(p, soft, QRectF(0, 0, 1920, 620), 0.5)
            _dim(p, 1920, 620, 90, 150)
        p.end()
        save("_hero", img)

    if log_img is not None:
        save("_logo", log_img.convertToFormat(QImage.Format.Format_ARGB32))

    # The wide capsule: background with the logo, or the cover and the title.
    w, h = 920, 430
    img = _image(w, h)
    p = _painter(img)
    if real_backdrop:
        _fill(p, back, QRectF(0, 0, w, h), 0.35)
        _dim(p, w, h, 40, 120)
    elif soft is not None:
        _fill(p, soft, QRectF(0, 0, w, h), 0.5)
        _dim(p, w, h, 80, 160)
    else:
        _background(p, w, h)
    if log_img is not None:
        _contain(p, log_img, QRectF(w * 0.15, h * 0.18, w * 0.7, h * 0.64))
    elif cov is not None and not real_backdrop:
        ch = h * 0.8
        _fill(p, cov, QRectF(w * 0.06, (h - ch) / 2, ch * 0.75, ch), 0.5)
        _text(p, QRectF(w * 0.06 + ch * 0.75 + 36, 0, w * 0.55, h), title, 48, theme.TEXT, True,
              Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)
    else:
        _text(p, QRectF(40, 0, w - 80, h), title, 56, theme.TEXT, True,
              Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap)
    p.end()
    save("", img)
    return out
