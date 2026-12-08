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

import sys

# macOS: no font-family at all, so Qt uses the system font (San Francisco) without searching for
# missing families first (that search cost ~180 ms at startup).
FONT_FAMILY = "" if sys.platform == "darwin" else '"Inter", "Segoe UI", system-ui, sans-serif'
_FONT_RULE = f"font-family: {FONT_FAMILY}; " if FONT_FAMILY else ""

STYLESHEET = f"""
QWidget {{ background: {BG}; color: {TEXT}; {_FONT_RULE}font-size: 13px; }}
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
#FooterMain {{ font-size: 12px; color: {TEXT_BODY}; background: transparent; }}
#TermsPanel {{ border-left: 1px solid {BORDER}; }}
#AgendaPanel {{ border-right: 1px solid {BORDER}; }}
#AgendaItem {{ border-radius: 8px; padding: 8px 12px; color: {TEXT_BODY}; font-size: 13px; background: {SURFACE}; }}
#AgendaItem:hover {{ background: {PILL}; }}
#PersonName {{ font-size: 13px; color: {TEXT_BODY}; padding: 2px 0; }}
#TermCard {{ background: {SURFACE}; border-radius: 10px; }}
#TermCard QLabel, #TermCard QPushButton {{ background: transparent; }}
#TermTitle {{ font-size: 15px; font-weight: 600; color: {TERM}; }}
#TermDef {{ font-size: 13px; color: {TEXT_BODY}; }}
#TermSource {{ font-size: 11px; color: {TEXT_MUTED}; }}
#TermKnown {{ border: 0; padding: 0 4px; min-height: 36px; color: {TEXT}; font-size: 13px; text-align: left; }}
#TermKnown:hover {{ color: {ACCENT_TEXT}; background: transparent; }}
#LinkButton {{ border: 0; padding: 0 6px; min-height: 32px; color: {SPEAKER}; font-size: 13px; background: transparent; }}
#LinkButton:hover {{ text-decoration: underline; background: transparent; }}
#KnownToggle {{ border: 1px solid #2F343D; color: {TEXT_MUTED}; text-align: left; min-height: 40px; }}
#KnownTick {{ background: {ACCENT}; color: {ON_ACCENT}; border-radius: 5px; font-weight: 700; }}
#KnownName {{ color: {TEXT_MUTED}; font-size: 13px; }}
#NewCount {{ color: {TERM}; font-size: 12px; font-weight: 500; }}
#SuggestCard {{ background: {SURFACE}; border: 1px solid #2F4A46; border-radius: 12px; }}
#SuggestCard QLabel {{ background: transparent; }}
#SuggestLabel {{ font-size: 11px; font-weight: 600; letter-spacing: 1px; color: {ACCENT_TEXT}; }}
#SuggestText {{ font-size: 15px; color: {TEXT}; }}
#AskText {{ font-size: 14px; color: {ACCENT_TEXT}; background: transparent; }}
#PrimaryButton {{ background: {ACCENT}; color: {ON_ACCENT}; border: 0; font-weight: 600; }}
#PrimaryButton:hover {{ background: {ACCENT_TEXT}; }}
#EndButton {{ background: #5A2A2A; color: #FFD9D4; border: 1px solid #7A3A36; font-weight: 600; }}
#EndButton:hover {{ background: #6E3330; }}
#PrimaryButton:disabled {{ background: {PILL}; color: {TEXT_MUTED}; }}
QLineEdit {{ background: {SURFACE}; border: 1px solid {BUTTON_BORDER}; border-radius: 8px; padding: 8px 10px;
             color: {TEXT}; font-size: 13px; }}
QLineEdit:focus {{ border-color: {ACCENT}; }}
#Card {{ background: {SURFACE}; border-radius: 12px; }}
#Card QLabel, #Clear {{ background: transparent; }}
#Heading {{ font-size: 22px; font-weight: 600; background: transparent; }}
#BigScore {{ font-size: 44px; font-weight: 700; color: {TERM}; background: transparent; }}
#Body {{ font-size: 13px; color: {TEXT_BODY}; }}
#Done {{ color: {ACCENT}; font-size: 15px; font-weight: 700; }}
#Todo {{ color: {TERM}; font-size: 15px; font-weight: 700; }}
#MeetingRow {{ text-align: left; border: 0; border-radius: 8px; padding: 0 12px; min-height: 40px; color: {TEXT_BODY}; }}
#MeetingRow:hover {{ background: {PILL}; }}
#MeetingRow:checked {{ background: {ACCENT_BG}; color: {TEXT}; }}
#MeetingPast {{ text-align: left; border: 0; border-radius: 8px; padding: 0 12px; min-height: 40px; color: {TEXT_MUTED}; }}
#MeetingPast:checked {{ background: {PILL}; }}
#NoteLink {{ text-align: left; border: 0; padding: 0 4px; min-height: 30px; color: {SPEAKER}; background: transparent; }}
#NoteLink:hover {{ text-decoration: underline; }}
QCheckBox {{ spacing: 8px; background: transparent; padding: 4px 0; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {BUTTON_BORDER}; border-radius: 4px; background: {SURFACE}; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QComboBox {{ background: {SURFACE}; border: 1px solid {BUTTON_BORDER}; border-radius: 8px; padding: 6px 10px; color: {TEXT}; min-height: 22px; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; color: {TEXT}; selection-background-color: {PILL}; }}
QTextBrowser {{ background: transparent; border: 0; color: {TEXT_BODY}; font-size: 14px; }}
QTabWidget::pane {{ border: 0; border-top: 1px solid {BORDER}; }}
QTabBar::tab {{ background: transparent; color: {TEXT_MUTED}; padding: 10px 16px; border: 0;
               border-bottom: 2px solid transparent; font-size: 13px; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom-color: {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QListWidget {{ color: {TEXT_BODY}; font-size: 14px; border: 0; }}
QMenu {{ background: {SURFACE}; border: 1px solid {BUTTON_BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 16px; border-radius: 4px; }}
QMenu::item:selected {{ background: {PILL}; }}
QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BUTTON_BORDER}; padding: 4px 6px; }}
QScrollArea {{ border: 0; }}
QDateEdit {{ background: {SURFACE}; border: 1px solid {BUTTON_BORDER}; border-radius: 6px; padding: 2px 6px; color: {TEXT}; min-height: 24px; }}
QCalendarWidget QWidget {{ background: {SURFACE}; color: {TEXT}; }}
#TaskRow {{ background: transparent; border-radius: 8px; }}
#TaskRow:hover {{ background: {PILL}; }}
#TaskRow QLabel, #TaskRow QCheckBox {{ background: transparent; }}
#Overdue {{ color: {ERROR}; font-size: 12px; font-weight: 600; background: transparent; }}
#DueSoon {{ color: {TERM}; font-size: 12px; font-weight: 600; background: transparent; }}
#DueLater {{ color: {TEXT}; font-size: 12px; background: transparent; }}
#GroupLabel {{ font-size: 12px; font-weight: 600; color: {ACCENT_TEXT}; background: transparent; padding-top: 8px; }}
#SmallButton {{ min-height: 26px; padding: 0 10px; font-size: 12px; }}
#NoteItem {{ text-align: left; border: 0; border-radius: 8px; padding: 6px 10px; min-height: 44px; color: {TEXT_BODY}; background: transparent; }}
#NoteItem:hover {{ background: {PILL}; }}
#NoteItem:checked {{ background: {ACCENT_BG}; color: {TEXT}; }}
#Sidebar {{ background: transparent; }}
#Card QTabWidget::pane {{ background: transparent; }}
#Card QScrollArea, #Card QWidget#qt_scrollarea_viewport {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar::handle:vertical {{ background: {BUTTON_BORDER}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
"""
