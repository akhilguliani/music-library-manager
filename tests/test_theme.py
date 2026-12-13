"""Tests for the centralized theme module."""

from dataclasses import replace

from vdj_manager.ui.theme import (
    DARK_THEME,
    ThemeColors,
    ThemeManager,
    _darken,
    _lighten,
    generate_stylesheet,
)


class TestThemeColors:
    """Tests for ThemeColors dataclass."""

    def test_dark_theme_has_all_fields(self):
        """DARK_THEME should have all color fields populated."""
        for field in ThemeColors.__dataclass_fields__:
            value = getattr(DARK_THEME, field)
            colors = value if isinstance(value, tuple) else (value,)
            assert colors, f"{field} should not be empty"
            for color in colors:
                assert isinstance(color, str) and color.startswith("#"), field

    def test_frozen(self):
        """ThemeColors should be immutable."""
        import pytest

        with pytest.raises(AttributeError):
            DARK_THEME.bg_primary = "#000000"  # type: ignore[misc]


class TestThemeManager:
    """Tests for the ThemeManager singleton."""

    def test_singleton(self):
        """ThemeManager should return the same instance."""
        a = ThemeManager()
        b = ThemeManager()
        assert a is b

    def test_default_theme_is_dark(self):
        """Default theme should be DARK_THEME."""
        mgr = ThemeManager()
        assert mgr.theme is DARK_THEME

    def test_set_theme(self):
        """Should be able to change the active theme."""
        mgr = ThemeManager()
        original = mgr.theme
        try:
            other = replace(DARK_THEME, bg_primary="#ffffff")
            mgr.theme = other
            assert mgr.theme is other
        finally:
            mgr.theme = original

    def test_status_color_success(self):
        """Success statuses should return green."""
        mgr = ThemeManager()
        for s in ("success", "ok", "complete", "completed", "done"):
            assert mgr.status_color(s) == DARK_THEME.status_success

    def test_status_color_error(self):
        """Error statuses should return red."""
        mgr = ThemeManager()
        for s in ("error", "fail", "failed", "cancelled"):
            assert mgr.status_color(s) == DARK_THEME.status_error

    def test_status_color_warning(self):
        """Warning statuses should return orange."""
        mgr = ThemeManager()
        for s in ("warning", "paused", "partial"):
            assert mgr.status_color(s) == DARK_THEME.status_warning

    def test_status_color_info(self):
        """Info statuses should return blue."""
        mgr = ThemeManager()
        for s in ("info", "loading", "running", "active"):
            assert mgr.status_color(s) == DARK_THEME.status_info

    def test_status_color_unknown(self):
        """Unknown status should return text_secondary."""
        mgr = ThemeManager()
        assert mgr.status_color("unknown") == DARK_THEME.text_secondary

    def test_status_color_case_insensitive(self):
        """Status color lookup should be case-insensitive."""
        mgr = ThemeManager()
        assert mgr.status_color("SUCCESS") == mgr.status_color("success")
        assert mgr.status_color("Error") == mgr.status_color("error")


class TestGenerateStylesheet:
    """Tests for the QSS stylesheet generator."""

    def test_returns_non_empty_string(self):
        """generate_stylesheet should return a non-empty string."""
        qss = generate_stylesheet(DARK_THEME)
        assert isinstance(qss, str)
        assert len(qss) > 100

    def test_contains_expected_selectors(self):
        """QSS should contain key widget selectors."""
        qss = generate_stylesheet(DARK_THEME)
        expected = [
            "QMainWindow",
            "QPushButton",
            "QLabel",
            "QLineEdit",
            "QTabBar",
            "QTableView",
            "QScrollBar",
            "QProgressBar",
            "QMenu",
            "MiniPlayer",
            "QStatusBar",
        ]
        for sel in expected:
            assert sel in qss, f"Expected selector '{sel}' in stylesheet"

    def test_contains_theme_colors(self):
        """QSS should reference actual theme color values."""
        qss = generate_stylesheet(DARK_THEME)
        assert DARK_THEME.bg_primary in qss
        assert DARK_THEME.text_primary in qss
        assert DARK_THEME.accent in qss
        assert DARK_THEME.status_success in qss

    def test_default_theme(self):
        """generate_stylesheet() with no args should use DARK_THEME."""
        qss_default = generate_stylesheet()
        qss_dark = generate_stylesheet(DARK_THEME)
        assert qss_default == qss_dark

    def test_another_theme_produces_different_qss(self):
        """The stylesheet follows the theme it is given."""
        other = replace(DARK_THEME, bg_primary="#fafafa")
        qss = generate_stylesheet(other)
        assert qss != generate_stylesheet(DARK_THEME)
        assert "#fafafa" in qss

    def test_hover_and_pressed_states(self):
        """QSS should include hover and pressed pseudo-states."""
        qss = generate_stylesheet(DARK_THEME)
        assert ":hover" in qss
        assert ":pressed" in qss
        assert ":disabled" in qss

    def test_no_unresolved_placeholders(self):
        """QSS should not contain unresolved f-string placeholders like {t.xxx}."""
        import re

        qss = generate_stylesheet(DARK_THEME)
        # f-string placeholders would look like {t.something} or {variable}
        unresolved = re.findall(r"\{t\.\w+\}", qss)
        assert unresolved == [], f"Found unresolved placeholders: {unresolved}"

    def test_table_item_hover_and_selected(self):
        """QSS should include QTableView::item hover and selected states."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QTableView::item:hover" in qss
        assert "QTableView::item:selected" in qss

    def test_list_widget_item_states(self):
        """QSS should include QListWidget::item hover and selected states."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QListWidget::item:hover" in qss
        assert "QListWidget::item:selected" in qss

    def test_input_hover_states(self):
        """QSS should include hover states for input widgets."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QLineEdit:hover" in qss
        assert "QSpinBox:hover" in qss
        assert "QDoubleSpinBox:hover" in qss
        assert "QComboBox:hover" in qss

    def test_input_disabled_states(self):
        """QSS should include disabled states for input widgets."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QLineEdit:disabled" in qss
        assert "QSpinBox:disabled" in qss

    def test_scrollbar_pressed_state(self):
        """QSS should include pressed state for scrollbar handles."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QScrollBar::handle:vertical:pressed" in qss
        assert "QScrollBar::handle:horizontal:pressed" in qss

    def test_splitter_handle_orientation(self):
        """QSS should include horizontal and vertical splitter handle styling."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QSplitter::handle:horizontal" in qss
        assert "QSplitter::handle:vertical" in qss
        assert "QSplitter::handle:pressed" in qss

    def test_accent_button_pressed_and_disabled(self):
        """QSS should include pressed and disabled states for accent buttons."""
        qss = generate_stylesheet(DARK_THEME)
        assert 'QPushButton[class="accent"]:pressed' in qss
        assert 'QPushButton[class="accent"]:disabled' in qss

    def test_danger_button_hover_and_pressed(self):
        """QSS should include hover and pressed states for danger buttons."""
        qss = generate_stylesheet(DARK_THEME)
        assert 'QPushButton[class="danger"]:hover' in qss
        assert 'QPushButton[class="danger"]:pressed' in qss

    def test_tab_disabled_state(self):
        """QSS should include disabled state for tabs."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QTabBar::tab:disabled" in qss

    def test_groupbox_title_uses_accent(self):
        """QGroupBox title should use accent color."""
        qss = generate_stylesheet(DARK_THEME)
        # The accent color should appear in the QGroupBox::title rule
        assert "QGroupBox::title" in qss
        assert DARK_THEME.accent in qss

    def test_slider_pressed_state(self):
        """QSS should include pressed state for slider handle."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QSlider::handle:horizontal:pressed" in qss

    def test_menu_item_disabled(self):
        """QSS should include disabled state for menu items."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QMenu::item:disabled" in qss

    def test_mini_player_pressed(self):
        """QSS should include pressed state for MiniPlayer buttons."""
        qss = generate_stylesheet(DARK_THEME)
        assert "MiniPlayer QPushButton:pressed" in qss

    def test_checkbox_hover_and_disabled(self):
        """QSS should include hover and disabled states for checkboxes."""
        qss = generate_stylesheet(DARK_THEME)
        assert "QCheckBox:hover" in qss
        assert "QCheckBox:disabled" in qss


class TestLightenDarken:
    """Tests for the _lighten and _darken color helper functions."""

    def test_lighten_returns_hex(self):
        """_lighten should return a 7-char hex color string."""
        result = _lighten("#000000", 0.5)
        assert result.startswith("#")
        assert len(result) == 7

    def test_darken_returns_hex(self):
        """_darken should return a 7-char hex color string."""
        result = _darken("#ffffff", 0.5)
        assert result.startswith("#")
        assert len(result) == 7

    def test_lighten_black(self):
        """Lightening black by 0.5 should produce mid-gray."""
        result = _lighten("#000000", 0.5)
        # Each channel: 0 + (255 - 0) * 0.5 = 127 = 0x7f
        assert result == "#7f7f7f"

    def test_darken_white(self):
        """Darkening white by 0.5 should produce mid-gray."""
        result = _darken("#ffffff", 0.5)
        # Each channel: 255 * (1 - 0.5) = 127 = 0x7f
        assert result == "#7f7f7f"

    def test_lighten_zero_factor_unchanged(self):
        """Lightening with factor 0 should return the same color."""
        color = "#5588cc"
        result = _lighten(color, 0.0)
        assert result == color

    def test_darken_zero_factor_unchanged(self):
        """Darkening with factor 0 should return the same color."""
        color = "#5588cc"
        result = _darken(color, 0.0)
        assert result == color

    def test_lighten_full_factor_white(self):
        """Lightening with factor 1.0 should produce white."""
        result = _lighten("#5588cc", 1.0)
        assert result == "#ffffff"

    def test_darken_full_factor_black(self):
        """Darkening with factor 1.0 should produce black."""
        result = _darken("#5588cc", 1.0)
        assert result == "#000000"

    def test_lighten_short_hex(self):
        """_lighten should handle 3-character hex shorthand."""
        result = _lighten("#fff", 0.0)
        assert result == "#ffffff"

    def test_darken_short_hex(self):
        """_darken should handle 3-character hex shorthand."""
        result = _darken("#fff", 0.0)
        assert result == "#ffffff"

    def test_lighten_makes_brighter(self):
        """Lightened color should have higher channel values."""
        original = "#445566"
        lighter = _lighten(original, 0.3)
        # Parse channels
        orig_r = int(original[1:3], 16)
        light_r = int(lighter[1:3], 16)
        assert light_r > orig_r

    def test_darken_makes_darker(self):
        """Darkened color should have lower channel values."""
        original = "#aabbcc"
        darker = _darken(original, 0.3)
        orig_r = int(original[1:3], 16)
        dark_r = int(darker[1:3], 16)
        assert dark_r < orig_r


class TestContrast:
    """Readable text keeps WCAG AA contrast on the backgrounds it is shown on."""

    PANEL_BACKGROUNDS = ("bg_primary", "bg_secondary", "bg_input", "bg_surface")

    def test_contrast_ratio_known_values(self):
        from vdj_manager.ui.theme import contrast_ratio

        assert round(contrast_ratio("#000000", "#ffffff"), 1) == 21.0
        assert contrast_ratio("#777", "#777777") == 1.0

    def test_text_and_status_colours_reach_4_5_to_1(self):
        from vdj_manager.ui.theme import contrast_ratio

        t = DARK_THEME
        for name in (
            "text_primary",
            "text_secondary",
            "text_tertiary",
            "text_muted",
            "status_success",
            "status_error",
            "status_warning",
            "status_info",
        ):
            for bg in self.PANEL_BACKGROUNDS:
                ratio = contrast_ratio(getattr(t, name), getattr(t, bg))
                assert ratio >= 4.5, f"{name} on {bg}: {ratio:.2f}"

    def test_focus_outline_reaches_3_to_1_everywhere(self):
        from vdj_manager.ui.theme import contrast_ratio

        t = DARK_THEME
        for bg in (*self.PANEL_BACKGROUNDS, "bg_hover", "bg_selected", "waveform_bg"):
            assert contrast_ratio(t.border_focus, getattr(t, bg)) >= 3.0, bg

    def test_accent_button_text_is_readable(self):
        from vdj_manager.ui.theme import contrast_ratio

        assert contrast_ratio("#ffffff", DARK_THEME.accent_pressed) >= 4.5

    def test_cue_badge_text_is_readable_on_every_cue_colour(self):
        from vdj_manager.ui.theme import contrast_ratio, readable_on

        for color in DARK_THEME.cue_colors:
            assert contrast_ratio(readable_on(color), color) >= 4.5, color
        assert readable_on("#ffeb3b") == "#000000"  # white on yellow was 1.2:1

    def test_stylesheet_has_focus_rules(self):
        qss = generate_stylesheet(DARK_THEME)
        for selector in (
            "QPushButton:focus",
            "QCheckBox:focus",
            "QSlider:focus",
            "QTableView:focus",
        ):
            assert selector in qss


def test_multi_line_text_boxes_are_themed():
    """The progress log (QTextEdit) was left on the system palette: a white
    box with light text in the dark theme."""
    qss = generate_stylesheet(DARK_THEME)
    rule = qss[qss.index("/* ---- Inputs ---- */") :].split("{", 1)[0]
    assert "QTextEdit" in rule and "QPlainTextEdit" in rule


def test_tab_key_leaves_every_table():
    """Qt tables move Tab from cell to cell by default: with 16,000 rows the
    keyboard focus never got past the track table."""
    from PySide6.QtWidgets import QApplication

    from vdj_manager.ui.widgets.cue_table_widget import CueTableWidget
    from vdj_manager.ui.widgets.database_panel import DatabasePanel
    from vdj_manager.ui.widgets.results_table import ConfigurableResultsTable, ResultsTable

    _app = QApplication.instance() or QApplication([])
    owners = [
        CueTableWidget(),
        ResultsTable(),
        ConfigurableResultsTable(columns=[{"name": "Track", "key": "file_path"}]),
    ]
    panel = DatabasePanel()
    tables = [panel.track_table, *(owner.table for owner in owners)]
    assert not any(table.tabKeyNavigation() for table in tables)
