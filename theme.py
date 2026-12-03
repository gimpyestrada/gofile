"""
Light and dark color themes for the uploader's Tkinter windows.

The app mixes two kinds of widgets, and each takes its colors differently:

- ttk widgets (most of the main window) read their colors from the shared
  ``ttk.Style``, so restyling it updates every one of them at once.
- Plain Tk widgets (the log panes, the duplicate-scan dialogs, the tooltip,
  menus) read the Tk option database only when they are created, so
  existing ones are recolored by walking the widget tree, and the option
  database is updated so later ones start in the right colors.

Colors with a meaning (success, error, muted text, ...) are looked up by
name through ``color()``, or attached to a plain Tk widget with
``set_role()``, so they follow the theme too.
"""

import ctypes
import sys
import tkinter as tk
from tkinter import ttk
from typing import Dict, Optional

THEME_KEY = "theme"
THEME_CHOICES = ("system", "light", "dark")
DEFAULT_THEME = "system"

# The light palette keeps the clam theme's own colors, so light mode looks
# as the app always has.
PALETTES: Dict[str, Dict[str, str]] = {
    "light": {
        "bg": "#dcdad5",
        "fg": "#000000",
        "surface": "#dcdad5",
        "hover": "#eeebe7",
        "pressed": "#bab5ab",
        "field": "#ffffff",
        "border": "#9e9a91",
        "bevel_light": "#eeebe7",
        "bevel_dark": "#cfcdc8",
        "trough": "#bab5ab",
        "progress": "#4a6984",
        "select_bg": "#4a6984",
        "select_fg": "#ffffff",
        "disabled_fg": "#999999",
        "muted": "#808080",
        "success": "#008000",
        "error": "#ff0000",
        "pending": "#ffa500",
        "link": "#0000ff",
        "accent": "#add8e6",
        "danger": "#f08080",
        "tooltip_bg": "#ffffe0",
        "tooltip_fg": "#000000",
    },
    "dark": {
        "bg": "#1e1f22",
        "fg": "#e3e3e3",
        "surface": "#2b2d31",
        "hover": "#383a40",
        "pressed": "#45484f",
        "field": "#141517",
        "border": "#3f4248",
        "bevel_light": "#2b2d31",
        "bevel_dark": "#2b2d31",
        "trough": "#141517",
        "progress": "#4a8fd9",
        "select_bg": "#2f5d8a",
        "select_fg": "#ffffff",
        "disabled_fg": "#6b6f76",
        "muted": "#9aa0a6",
        "success": "#5fd38d",
        "error": "#ff6b6b",
        "pending": "#f2a94e",
        "link": "#6cb6ff",
        "accent": "#2f5d8a",
        "danger": "#7a3434",
        "tooltip_bg": "#3a3d42",
        "tooltip_fg": "#e3e3e3",
    },
}

# Log text tags whose foreground carries meaning, mapped to palette colors.
TEXT_TAG_COLORS = {"success": "success", "error": "error", "url": "link"}

# Options for each plain Tk widget class, as palette color names.
_CLASS_COLORS: Dict[str, Dict[str, str]] = {
    "Tk": {"background": "bg"},
    "Toplevel": {"background": "bg"},
    "Frame": {"background": "bg"},
    "Labelframe": {"background": "bg", "foreground": "fg"},
    "Canvas": {"background": "bg", "highlightbackground": "bg"},
    "Label": {"background": "bg", "foreground": "fg"},
    "Button": {"background": "surface", "foreground": "fg",
               "activebackground": "hover", "activeforeground": "fg"},
    "Text": {"background": "field", "foreground": "fg",
             "insertbackground": "fg", "selectbackground": "select_bg",
             "selectforeground": "select_fg", "highlightbackground": "bg",
             "highlightcolor": "border"},
    "Menu": {"background": "surface", "foreground": "fg",
             "activebackground": "select_bg", "activeforeground": "select_fg",
             "selectcolor": "fg"},
}

# Colors a widget keeps on top of its class colors, by role name.
_ROLE_COLORS: Dict[str, Dict[str, str]] = {
    "muted": {"foreground": "muted"},
    "accent_button": {"background": "accent", "activebackground": "accent"},
    "danger_button": {"background": "danger", "activebackground": "danger"},
    "tooltip": {"background": "tooltip_bg", "foreground": "tooltip_fg"},
}

# DWMWA_USE_IMMERSIVE_DARK_MODE is 20 on current Windows 10/11; builds
# before 20H1 used the undocumented value 19.
_DWM_DARK_MODE_ATTRS = (20, 19)

_current: Dict[str, str] = PALETTES["light"]


def system_prefers_dark() -> bool:
    """
    Report whether Windows is set to dark mode for apps.

    Returns False off Windows, or if the setting can't be read, since
    light is what older Windows versions without the setting look like.
    """
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return value == 0
    except OSError:
        return False


def normalize_setting(setting: Optional[str]) -> str:
    """Turn a stored theme setting into one of THEME_CHOICES."""
    value = str(setting or "").strip().lower()
    # An unknown or hand-mistyped value falls back to following Windows
    # rather than stopping the app from starting.
    return value if value in THEME_CHOICES else DEFAULT_THEME


def resolve_mode(setting: Optional[str]) -> str:
    """Map a theme setting to the palette to use: "light" or "dark"."""
    value = normalize_setting(setting)
    if value == "system":
        return "dark" if system_prefers_dark() else "light"
    return value


def color(name: str) -> str:
    """Return a named color from the active palette."""
    return _current[name]


def is_dark() -> bool:
    """Report whether the dark palette is active."""
    return _current is PALETTES["dark"]


def apply_theme(root: tk.Misc, setting: Optional[str]) -> str:
    """
    Apply a theme to the whole app: ttk styles, option database, existing
    plain Tk widgets, and window title bars.

    Parameters
    ----------
    root : tkinter.Misc
        The application's root window.
    setting : str, optional
        "system", "light" or "dark", as stored in config.json.

    Returns
    -------
    str
        The palette applied, "light" or "dark".
    """
    global _current  # pylint: disable=global-statement
    mode = resolve_mode(setting)
    _current = PALETTES[mode]

    _configure_ttk(ttk.Style(root), _current)
    _configure_option_db(root, _current)
    _recolor_tree(root)

    # New dialogs pick up their title bar color as they first appear.
    root.bind_class("Toplevel", "<Map>", _on_toplevel_map, add="+")
    return mode


def set_role(widget: tk.Misc, role: str) -> None:
    """
    Give a plain Tk widget colors with a meaning, kept across theme changes.

    Parameters
    ----------
    widget : tkinter.Misc
        A plain (non-ttk) Tk widget.
    role : str
        One of "muted", "accent_button", "danger_button", "tooltip".
    """
    widget._theme_role = role  # pylint: disable=protected-access
    _recolor_widget(widget)


def style_window(window: tk.Misc) -> None:
    """Match a window's title bar to the active theme (Windows 10/11)."""
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if is_dark() else 0)
        for attr in _DWM_DARK_MODE_ATTRS:
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
            if result == 0:
                break
    except (AttributeError, OSError, tk.TclError):
        # Older Windows without the attribute keeps its default title bar.
        pass


def _on_toplevel_map(event: tk.Event) -> None:
    """Style a dialog's title bar when it is first shown."""
    style_window(event.widget)


def _configure_ttk(style: ttk.Style, p: Dict[str, str]) -> None:
    """Set the clam theme's colors for every ttk widget the app uses."""
    style.theme_use("clam")

    style.configure(
        ".", background=p["bg"], foreground=p["fg"],
        fieldbackground=p["field"], bordercolor=p["border"],
        lightcolor=p["bevel_light"], darkcolor=p["bevel_dark"],
        troughcolor=p["trough"], selectbackground=p["select_bg"],
        selectforeground=p["select_fg"], insertcolor=p["fg"],
        arrowcolor=p["fg"], focuscolor=p["border"])
    style.map(".", foreground=[("disabled", p["disabled_fg"])],
              background=[("disabled", p["bg"])])

    style.configure("TButton", background=p["surface"])
    style.map("TButton",
              background=[("disabled", p["bg"]), ("pressed", p["pressed"]),
                          ("active", p["hover"])],
              lightcolor=[("pressed", p["pressed"])],
              darkcolor=[("pressed", p["pressed"])])

    style.configure("TEntry", fieldbackground=p["field"],
                    foreground=p["fg"])
    style.map("TEntry", fieldbackground=[("readonly", p["field"]),
                                         ("disabled", p["bg"])])

    style.configure("TCombobox", background=p["surface"])
    style.map("TCombobox",
              fieldbackground=[("readonly", p["field"]),
                               ("disabled", p["bg"])],
              foreground=[("readonly", p["fg"])],
              background=[("active", p["hover"]),
                          ("pressed", p["pressed"])],
              selectbackground=[("readonly", p["field"])],
              selectforeground=[("readonly", p["fg"])])

    style.configure("TCheckbutton", indicatorbackground=p["field"],
                    indicatorforeground=p["fg"])
    style.map("TCheckbutton",
              background=[("active", p["bg"])],
              indicatorbackground=[("pressed", p["hover"]),
                                   ("active", p["field"])])

    style.configure("TLabelframe", background=p["bg"])
    style.configure("TLabelframe.Label", background=p["bg"],
                    foreground=p["fg"])

    style.configure("Horizontal.TProgressbar", background=p["progress"],
                    lightcolor=p["progress"], darkcolor=p["progress"],
                    troughcolor=p["trough"])

    style.configure("TScrollbar", background=p["surface"],
                    troughcolor=p["trough"])
    style.map("TScrollbar", background=[("pressed", p["pressed"]),
                                        ("active", p["hover"])])

    # Label styles for status text whose color means something.
    for name in ("success", "error", "pending", "muted"):
        style.configure(f"{name.capitalize()}.TLabel", foreground=p[name])


def _configure_option_db(root: tk.Misc, p: Dict[str, str]) -> None:
    """Set default colors for plain Tk widgets created from now on."""
    defaults = {
        "*Background": p["bg"],
        "*Foreground": p["fg"],
        "*activeBackground": p["hover"],
        "*activeForeground": p["fg"],
        "*highlightBackground": p["bg"],
        "*selectBackground": p["select_bg"],
        "*selectForeground": p["select_fg"],
        "*insertBackground": p["fg"],
        "*disabledForeground": p["disabled_fg"],
        "*troughColor": p["trough"],
        "*Button.background": p["surface"],
        "*Text.background": p["field"],
        "*Entry.background": p["field"],
        "*Listbox.background": p["field"],
        "*Menu.background": p["surface"],
        "*Menu.activeBackground": p["select_bg"],
        "*Menu.activeForeground": p["select_fg"],
        "*Menu.selectColor": p["fg"],
        # A readonly combobox's drop-down list is a plain Tk listbox.
        "*TCombobox*Listbox.background": p["field"],
        "*TCombobox*Listbox.foreground": p["fg"],
    }
    for pattern, value in defaults.items():
        root.option_add(pattern, value)


def _recolor_tree(widget: tk.Misc) -> None:
    """Recolor a widget and everything inside it."""
    _recolor_widget(widget)
    for child in widget.winfo_children():
        _recolor_tree(child)


def _recolor_widget(widget: tk.Misc) -> None:
    """Apply the active palette to one plain Tk widget; ttk ones skip."""
    try:
        widget_class = widget.winfo_class()
    except tk.TclError:
        return  # destroyed while we were walking

    if widget_class in ("Tk", "Toplevel"):
        style_window(widget)

    colors = dict(_CLASS_COLORS.get(widget_class, {}))
    colors.update(_ROLE_COLORS.get(getattr(widget, "_theme_role", ""), {}))
    if not colors:
        return

    # Only set options this widget has; e.g. TkinterDnD's root differs.
    supported = set(widget.keys())
    options = {opt: _current[name] for opt, name in colors.items()
               if opt in supported}
    try:
        widget.configure(**options)
        if widget_class == "Text":
            for tag, name in TEXT_TAG_COLORS.items():
                if tag in widget.tag_names():
                    widget.tag_configure(tag, foreground=_current[name])
    except tk.TclError:
        pass
