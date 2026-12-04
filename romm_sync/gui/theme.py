"""Look and feel: one dark theme, sized for both a desk and a handheld.

"Big mode" (Steam Game Mode / Big Picture, or --big) makes everything larger
and runs full screen, so it reads well at arm's length and on a 7" screen.
"""

from __future__ import annotations

import os

BG = "#0e1014"
SURFACE = "#171a21"
RAISED = "#1f232c"
RAISED_HOVER = "#272c37"
BORDER = "#2b303b"
TEXT = "#eceef3"
MUTED = "#98a1b3"
FAINT = "#5f6776"
ACCENT = "#8b5cf6"
ACCENT_HOVER = "#9d74f8"
ACCENT_SOFT = "#2a2140"
FOCUS = "#c4b5fd"
OK = "#34d399"
WARN = "#fbbf24"
BAD = "#f87171"
INFO = "#60a5fa"


def is_big_mode() -> bool:
    """True inside Steam's gamepad UI (Game Mode on SteamOS, or Big Picture)."""
    if os.environ.get("ROMM_SYNC_BIG") in ("1", "true", "yes"):
        return True
    if os.environ.get("ROMM_SYNC_BIG") in ("0", "false", "no"):
        return False
    return bool(
        os.environ.get("SteamGamepadUI")
        or os.environ.get("GAMESCOPE_WAYLAND_DISPLAY")
        or os.environ.get("XDG_CURRENT_DESKTOP", "").lower() == "gamescope"
    )


class Metrics:
    def __init__(self, big: bool):
        f = float(os.environ.get("ROMM_SYNC_SCALE", "1.35" if big else "1.0"))
        self.big = big
        self.f = f

    def px(self, v: float) -> int:
        return int(round(v * self.f))


def stylesheet(m: Metrics) -> str:
    px = m.px
    return f"""
* {{
    font-size: {px(15)}px;
    color: {TEXT};
    outline: none;
}}
QWidget#Root, QMainWindow, QDialog {{ background: {BG}; }}
QLabel {{ background: transparent; }}
QLabel[role="h1"] {{ font-size: {px(30)}px; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: {px(21)}px; font-weight: 650; }}
QLabel[role="h3"] {{ font-size: {px(17)}px; font-weight: 600; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="faint"] {{ color: {FAINT}; font-size: {px(13)}px; }}
QLabel[role="code"] {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: {px(40)}px; font-weight: 700; letter-spacing: {px(4)}px; color: {FOCUS};
}}
QLabel[role="mono"] {{
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: {px(13)}px; color: {MUTED};
}}

/* Navigation rail */
QWidget#Rail {{ background: {SURFACE}; border-right: 1px solid {BORDER}; }}
QPushButton[role="nav"] {{
    text-align: left; padding: {px(12)}px {px(16)}px; border-radius: {px(12)}px;
    background: transparent; color: {MUTED}; font-weight: 600; border: 2px solid transparent;
}}
QPushButton[role="nav"]:hover {{ background: {RAISED}; color: {TEXT}; }}
QPushButton[role="nav"]:checked {{ background: {ACCENT_SOFT}; color: {TEXT}; }}
QPushButton[role="nav"]:focus {{ border: 2px solid {FOCUS}; }}

/* Buttons */
QPushButton {{
    background: {RAISED}; border: 2px solid {BORDER}; border-radius: {px(12)}px;
    padding: {px(10)}px {px(18)}px; font-weight: 600; min-height: {px(24)}px;
}}
QPushButton:hover {{ background: {RAISED_HOVER}; }}
QPushButton:focus {{ border: 2px solid {FOCUS}; }}
QPushButton:disabled {{ color: {FAINT}; background: {SURFACE}; }}
QPushButton[role="primary"] {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}
QPushButton[role="primary"]:hover {{ background: {ACCENT_HOVER}; }}
QPushButton[role="primary"]:focus {{ border-color: {FOCUS}; }}
QPushButton[role="primary"]:disabled {{ background: {ACCENT_SOFT}; border-color: {ACCENT_SOFT}; color: {FAINT}; }}
QPushButton[role="danger"] {{ color: {BAD}; }}
QPushButton[role="ghost"] {{ background: transparent; border-color: transparent; color: {MUTED}; }}
QPushButton[role="ghost"]:hover {{ color: {TEXT}; background: {RAISED}; }}
QPushButton[role="ghost"]:focus {{ border-color: {FOCUS}; color: {TEXT}; }}

/* Cards */
QFrame[role="card"] {{
    background: {SURFACE}; border: 2px solid {BORDER}; border-radius: {px(16)}px;
}}
QFrame[role="card"][focusWithin="true"] {{ border-color: {FOCUS}; background: {RAISED}; }}
QFrame[role="choice"] {{
    background: {SURFACE}; border: 2px solid {BORDER}; border-radius: {px(18)}px;
}}
QFrame[role="choice"]:hover {{ background: {RAISED}; }}
QFrame[role="choice"]:focus {{ border: 3px solid {FOCUS}; background: {RAISED}; }}
QFrame[role="panel"] {{ background: {SURFACE}; border-radius: {px(16)}px; border: 1px solid {BORDER}; }}

QLabel[role="badge"] {{
    background: {ACCENT_SOFT}; color: {FOCUS}; border-radius: {px(8)}px;
    padding: {px(3)}px {px(9)}px; font-size: {px(12)}px; font-weight: 700;
}}
QLabel[role="pill"] {{ border-radius: {px(8)}px; padding: {px(3)}px {px(9)}px; font-size: {px(13)}px; font-weight: 600; }}

/* Inputs */
QLineEdit, QComboBox, QSpinBox {{
    background: {BG}; border: 2px solid {BORDER}; border-radius: {px(10)}px;
    padding: {px(9)}px {px(12)}px; selection-background-color: {ACCENT};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {FOCUS}; }}
QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {BORDER}; selection-background-color: {ACCENT_SOFT}; }}
QComboBox::drop-down {{ border: none; width: {px(28)}px; }}

QCheckBox {{ spacing: {px(10)}px; color: {TEXT}; padding: {px(4)}px; border-radius: {px(8)}px; border: 2px solid transparent; }}
QCheckBox:focus {{ border-color: {FOCUS}; }}
QCheckBox::indicator {{ width: {px(20)}px; height: {px(20)}px; border-radius: {px(6)}px; border: 2px solid {BORDER}; background: {BG}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

QListWidget {{
    background: transparent; border: none;
}}
QListWidget::item {{
    background: {SURFACE}; border: 2px solid {BORDER}; border-radius: {px(12)}px;
    padding: {px(10)}px; margin: {px(4)}px 0;
}}
QListWidget::item:hover {{ background: {RAISED}; }}
QListWidget::item:selected {{ background: {ACCENT_SOFT}; border-color: {FOCUS}; color: {TEXT}; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: {px(10)}px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: {px(5)}px; min-height: {px(40)}px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}

QProgressBar {{ background: {RAISED}; border: none; border-radius: {px(4)}px; height: {px(8)}px; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: {px(4)}px; }}

QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {BORDER}; padding: {px(6)}px; }}
QWidget#HintBar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; }}
"""
