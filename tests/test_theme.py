"""Tests for theme setting resolution, palettes and live switching."""

import os
import sys
import tkinter as tk
import unittest
from tkinter import ttk
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import theme  # noqa: E402
from settings_dialog import HOSTS, SettingsDialog  # noqa: E402
from widgets import ThemedScrolledText  # noqa: E402


class SettingTests(unittest.TestCase):
    """normalize_setting and resolve_mode are pure apart from the registry."""

    def test_known_values_pass_through_case_insensitively(self) -> None:
        self.assertEqual(theme.normalize_setting(" Dark "), "dark")
        self.assertEqual(theme.normalize_setting("LIGHT"), "light")
        self.assertEqual(theme.normalize_setting("system"), "system")

    def test_missing_or_unknown_values_follow_the_system(self) -> None:
        for value in (None, "", "purple", 1):
            self.assertEqual(theme.normalize_setting(value), "system")

    def test_explicit_modes_ignore_the_system(self) -> None:
        with mock.patch.object(theme, "system_prefers_dark",
                               return_value=True):
            self.assertEqual(theme.resolve_mode("light"), "light")
        with mock.patch.object(theme, "system_prefers_dark",
                               return_value=False):
            self.assertEqual(theme.resolve_mode("dark"), "dark")

    def test_system_mode_follows_windows(self) -> None:
        for dark, expected in ((True, "dark"), (False, "light")):
            with mock.patch.object(theme, "system_prefers_dark",
                                   return_value=dark):
                self.assertEqual(theme.resolve_mode("system"), expected)
                self.assertEqual(theme.resolve_mode("bogus"), expected)

    def test_unreadable_registry_means_light(self) -> None:
        if sys.platform != "win32":
            self.skipTest("registry lookup is Windows-only")
        with mock.patch("winreg.OpenKey", side_effect=OSError):
            self.assertFalse(theme.system_prefers_dark())


class PaletteTests(unittest.TestCase):
    """Both palettes must define the same colors, all as hex values."""

    def test_palettes_have_the_same_keys(self) -> None:
        self.assertEqual(set(theme.PALETTES["light"]),
                         set(theme.PALETTES["dark"]))

    def test_every_referenced_color_exists(self) -> None:
        names = set(theme.TEXT_TAG_COLORS.values())
        for table in (theme._CLASS_COLORS, theme._ROLE_COLORS):
            for options in table.values():
                names.update(options.values())
        names.update(("success", "error", "pending", "muted"))
        for palette in theme.PALETTES.values():
            self.assertLessEqual(names, set(palette))

    def test_colors_are_hex(self) -> None:
        for palette in theme.PALETTES.values():
            for value in palette.values():
                self.assertRegex(value, r"^#[0-9a-f]{6}$")


class SettingsDialogTests(unittest.TestCase):
    """The settings form saves the chosen theme in config form."""

    def test_collect_saves_lowercase_theme(self) -> None:
        dialog = SettingsDialog.__new__(SettingsDialog)
        dialog.entries = {}
        dialog.enabled_vars = {}
        dialog.theme_var = mock.Mock(get=mock.Mock(return_value="Dark"))
        self.assertEqual(dialog._collect()[theme.THEME_KEY], "dark")

    def test_theme_does_not_affect_validation(self) -> None:
        dialog = SettingsDialog.__new__(SettingsDialog)
        values = {host.enabled_key: False for host in HOSTS}
        values[theme.THEME_KEY] = "dark"
        self.assertIn("at least one", dialog.validate(values).lower())


class ApplyThemeTests(unittest.TestCase):
    """Switching themes recolors widgets that already exist."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.root.withdraw()

    def tearDown(self) -> None:
        theme.apply_theme(self.root, "light")
        self.root.destroy()

    def test_switch_recolors_existing_and_new_widgets(self) -> None:
        theme.apply_theme(self.root, "light")
        log = ThemedScrolledText(self.root)
        log.tag_config("error", foreground=theme.color("error"))
        muted = tk.Label(self.root, text="x")
        theme.set_role(muted, "muted")

        theme.apply_theme(self.root, "dark")
        dark = theme.PALETTES["dark"]
        self.assertTrue(theme.is_dark())
        self.assertEqual(log.cget("background"), dark["field"])
        self.assertEqual(log.tag_cget("error", "foreground"), dark["error"])
        self.assertEqual(muted.cget("foreground"), dark["muted"])
        self.assertEqual(
            ttk.Style(self.root).lookup("Success.TLabel", "foreground"),
            dark["success"])

        # Widgets made after the switch start dark via the option database.
        later = tk.Text(self.root)
        self.assertEqual(later.cget("background"), dark["field"])

        theme.apply_theme(self.root, "light")
        self.assertEqual(log.cget("background"),
                         theme.PALETTES["light"]["field"])

    def test_scrolled_text_uses_ttk_scrollbar(self) -> None:
        log = ThemedScrolledText(self.root)
        self.assertIsInstance(log.vbar, ttk.Scrollbar)
        # Packed first, so it keeps its width when the window is narrow.
        self.assertEqual(log.frame.pack_slaves()[0], log.vbar)


if __name__ == "__main__":
    unittest.main()
