"""Colours and type from the design mockup (live meeting view)."""

BG = "#14161A"
BAR = "#181B20"
SURFACE = "#1C1F25"
BORDER = "#2A2E36"
BUTTON_BORDER = "#3A404A"
TEXT = "#E8EAED"
TEXT_BODY = "#C9D0DA"
TEXT_MUTED = "#A3ACB9"
ACCENT = "#5EC8B8"          # teal: listening, primary buttons, live cursor
ACCENT_TEXT = "#7FE0CF"
ACCENT_BG = "#1C2A28"
ON_ACCENT = "#0B1F1C"
SPEAKER = "#9DBBF5"
TERM = "#F2B35E"
ERROR = "#F28B82"
PILL = "#23272F"

FONT_FAMILY = '"Inter", "Segoe UI", system-ui, sans-serif'

STYLESHEET = f"""
QWidget {{ background: {BG}; color: {TEXT}; font-family: {FONT_FAMILY}; font-size: 13px; }}
#Header, #Footer {{ background: {BAR}; }}
#Header {{ border-bottom: 1px solid {BORDER}; }}
#Footer {{ border-top: 1px solid {BORDER}; }}
#Title {{ font-size: 16px; font-weight: 600; background: transparent; }}
#Subtitle, #FooterText {{ font-size: 12px; color: {TEXT_MUTED}; background: transparent; }}
#SectionLabel {{ font-size: 11px; font-weight: 600; letter-spacing: 1px; color: {TEXT_MUTED}; }}
#Pill {{ background: {PILL}; color: {TEXT_BODY}; border-radius: 14px; padding: 6px 12px; font-size: 12px; font-weight: 500; }}
#StatusPill {{ border-radius: 14px; padding: 6px 12px; font-size: 12px; font-weight: 500; }}
#Speaker {{ font-size: 13px; font-weight: 600; color: {SPEAKER}; background: transparent; }}
#Caption {{ font-size: 16px; color: {TEXT_BODY}; background: transparent; }}
#CaptionLive {{ font-size: 16px; color: {TEXT}; font-weight: 500; background: transparent; }}
QPushButton {{ min-height: 36px; padding: 0 14px; border: 1px solid {BUTTON_BORDER}; border-radius: 8px;
              background: transparent; color: {TEXT}; }}
QPushButton:hover {{ background: {SURFACE}; }}
QPushButton:checked {{ background: {ACCENT_BG}; border-color: {ACCENT}; color: {ACCENT_TEXT}; }}
#IconButton {{ min-height: 28px; min-width: 28px; padding: 0; border: 0; border-radius: 6px; color: {TEXT_MUTED}; font-size: 15px; }}
#IconButton:hover {{ background: {PILL}; color: {TEXT}; }}
QScrollArea {{ border: 0; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar::handle:vertical {{ background: {BUTTON_BORDER}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
"""
