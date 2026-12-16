"""Tests for ConfigurableResultsTable and ResultsTable.export_to_csv."""

import csv
import tempfile
from pathlib import Path

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from vdj_manager.ui.widgets.results_table import (
    ConfigurableResultsTable,
    ResultsTable,
    status_qcolor,
)


@pytest.fixture(scope="module")
def qapp():
    """Create QApplication for the test module."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestConfigurableResultsTable:
    """Tests for ConfigurableResultsTable."""

    def test_creation_with_columns(self, qapp):
        columns = [
            {"name": "File", "key": "file"},
            {"name": "Status", "key": "status"},
        ]
        table = ConfigurableResultsTable(columns)
        assert table.table.columnCount() == 2
        assert table.table.horizontalHeaderItem(0).text() == "File"
        assert table.table.horizontalHeaderItem(1).text() == "Status"

    def test_add_result(self, qapp):
        columns = [
            {"name": "File", "key": "file"},
            {"name": "Size", "key": "size"},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "song.mp3", "size": "1024"})

        assert table.row_count() == 1
        assert table.table.item(0, 0).text() == "song.mp3"
        assert table.table.item(0, 1).text() == "1024"

    def test_add_result_missing_key(self, qapp):
        columns = [
            {"name": "File", "key": "file"},
            {"name": "Extra", "key": "extra"},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "song.mp3"})

        assert table.row_count() == 1
        assert table.table.item(0, 0).text() == "song.mp3"
        assert table.table.item(0, 1).text() == "-"

    def test_color_function(self, qapp):
        def status_color(value):
            if value == "OK":
                return QColor("green")
            elif value == "FAIL":
                return QColor("red")
            return None

        columns = [
            {"name": "File", "key": "file"},
            {"name": "Status", "key": "status", "color_fn": status_color},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "good.mp3", "status": "OK"})
        table.add_result({"file": "bad.mp3", "status": "FAIL"})

        assert table.table.item(0, 1).foreground().color() == QColor("green")
        assert table.table.item(1, 1).foreground().color() == QColor("red")

    def test_tooltip_key(self, qapp):
        columns = [
            {"name": "File", "key": "file", "tooltip_key": "full_path"},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "song.mp3", "full_path": "/music/song.mp3"})

        assert table.table.item(0, 0).toolTip() == "/music/song.mp3"

    def test_clear(self, qapp):
        columns = [{"name": "File", "key": "file"}]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "a.mp3"})
        table.add_result({"file": "b.mp3"})
        assert table.row_count() == 2

        table.clear()
        assert table.row_count() == 0

    def test_get_all_results(self, qapp):
        columns = [
            {"name": "File", "key": "file"},
            {"name": "Status", "key": "status"},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "a.mp3", "status": "OK"})
        table.add_result({"file": "b.mp3", "status": "FAIL"})

        results = table.get_all_results()
        assert len(results) == 2
        assert results[0] == {"file": "a.mp3", "status": "OK"}
        assert results[1] == {"file": "b.mp3", "status": "FAIL"}

    def test_export_to_csv(self, qapp):
        columns = [
            {"name": "File", "key": "file"},
            {"name": "Status", "key": "status"},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "a.mp3", "status": "OK"})
        table.add_result({"file": "b.mp3", "status": "FAIL"})

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            csv_path = f.name

        count = table.export_to_csv(csv_path)
        assert count == 2

        with open(csv_path) as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        assert len(rows) == 2
        assert rows[0]["file"] == "a.mp3"
        assert rows[1]["status"] == "FAIL"
        Path(csv_path).unlink()

    def test_export_to_csv_empty(self, qapp):
        columns = [{"name": "File", "key": "file"}]
        table = ConfigurableResultsTable(columns)
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            csv_path = f.name

        count = table.export_to_csv(csv_path)
        assert count == 0
        Path(csv_path).unlink()

    def test_fixed_width_column(self, qapp):
        columns = [
            {"name": "File", "key": "file"},
            {"name": "Size", "key": "size", "width": 100},
        ]
        table = ConfigurableResultsTable(columns)
        assert table.table.columnWidth(1) == 100

    def test_file_path_shows_filename_with_tooltip(self, qapp):
        """file_path column should show filename only, full path as tooltip."""
        columns = [
            {"name": "Track", "key": "file_path"},
            {"name": "Status", "key": "status"},
        ]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file_path": "/music/library/song.mp3", "status": "ok"})

        assert table.table.item(0, 0).text() == "song.mp3"
        assert table.table.item(0, 0).toolTip() == "/music/library/song.mp3"

    def test_status_color_coding_ok(self, qapp):
        """Status 'ok' should be green."""
        columns = [{"name": "Status", "key": "status"}]
        table = ConfigurableResultsTable(columns)
        table.add_result({"status": "ok"})

        assert table.table.item(0, 0).foreground().color() == status_qcolor("success")

    def test_status_color_coding_error(self, qapp):
        """Status starting with 'error' should be red with tooltip."""
        columns = [{"name": "Status", "key": "status"}]
        table = ConfigurableResultsTable(columns)
        table.add_result({"status": "error: file not found"})

        assert table.table.item(0, 0).foreground().color() == status_qcolor("error")
        assert table.table.item(0, 0).toolTip() == "error: file not found"

    def test_status_color_coding_failed(self, qapp):
        """Status 'failed' should be orange."""
        columns = [{"name": "Status", "key": "status"}]
        table = ConfigurableResultsTable(columns)
        table.add_result({"status": "failed"})

        assert table.table.item(0, 0).foreground().color() == status_qcolor("warning")

    def test_status_color_coding_cached(self, qapp):
        """Status 'cached' should be green."""
        columns = [{"name": "Status", "key": "status"}]
        table = ConfigurableResultsTable(columns)
        table.add_result({"status": "cached"})

        assert table.table.item(0, 0).foreground().color() == status_qcolor("success")

    def test_sorting_enabled(self, qapp):
        """Table should have sorting enabled."""
        columns = [{"name": "File", "key": "file"}]
        table = ConfigurableResultsTable(columns)
        assert table.table.isSortingEnabled()

    def test_row_count_label_updates(self, qapp):
        """Row count label should update on add_result."""
        columns = [{"name": "File", "key": "file"}]
        table = ConfigurableResultsTable(columns)
        assert table.row_count_label.text() == "0 results"

        table.add_result({"file": "a.mp3"})
        assert table.row_count_label.text() == "1 result"

        table.add_result({"file": "b.mp3"})
        assert table.row_count_label.text() == "2 results"

    def test_clear_resets_row_count_label(self, qapp):
        """Clear should reset row count label."""
        columns = [{"name": "File", "key": "file"}]
        table = ConfigurableResultsTable(columns)
        table.add_result({"file": "a.mp3"})
        table.add_result({"file": "b.mp3"})
        table.clear()
        assert table.row_count_label.text() == "0 results"


class TestResultsTableExportCsv:
    """Tests for ResultsTable.export_to_csv."""

    def test_export_csv(self, qapp):
        table = ResultsTable()
        table.add_result(
            "/music/song.mp3",
            {
                "success": True,
                "current_lufs": -14.0,
                "gain_db": 0.5,
            },
        )

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            csv_path = f.name

        count = table.export_to_csv(csv_path)
        assert count == 1

        with open(csv_path) as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        assert len(rows) == 1
        assert rows[0]["file"] == "song.mp3"
        assert rows[0]["status"] == "OK"
        Path(csv_path).unlink()

    def test_export_csv_empty(self, qapp):
        table = ResultsTable()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            csv_path = f.name

        count = table.export_to_csv(csv_path)
        assert count == 0
        Path(csv_path).unlink()


class TestManyRows:
    """Adding a row must not get slower as the table fills: with Qt's
    defaults 10,000 results cost two minutes of main-thread time."""

    @pytest.fixture(params=["loudness", "configurable"])
    def table_and_add(self, qapp, request):
        if request.param == "loudness":
            widget = ResultsTable()
            return widget, lambda i: widget.add_result(f"/music/{i}.mp3", {"current_lufs": -9.0})
        widget = ConfigurableResultsTable(
            columns=[{"name": "Track", "key": "file_path"}, {"name": "Status", "key": "status"}]
        )
        return widget, lambda i: widget.add_result({"file_path": f"/m/{i}.mp3", "status": "ok"})

    def test_columns_are_sized_from_the_visible_rows_only(self, table_and_add):
        widget, _add = table_and_add
        assert widget.table.horizontalHeader().resizeContentsPrecision() == 0

    def test_scrolls_to_the_newest_row_once_per_burst(self, qapp, table_and_add):
        widget, add = table_and_add
        widget.resize(400, 200)
        widget.show()
        scrolls = []
        widget._scroll.timeout.connect(lambda: scrolls.append(1))

        for i in range(200):
            add(i)
        assert scrolls == []  # nothing per row
        qapp.processEvents()

        bar = widget.table.verticalScrollBar()
        assert len(scrolls) == 1 and bar.maximum() > 0 and bar.value() == bar.maximum()
