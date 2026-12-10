from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from config import Config


@pytest.fixture(scope="module")
def qt_app():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])


def test_delay_trigger_waits_for_confirmation_and_restores_value(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

    from ui.main_window import MainWindow

    class Panel(QWidget):
        _add_parameter = MainWindow._add_parameter
        _show_parameter = MainWindow._show_parameter
        _commit_parameter = MainWindow._commit_parameter
        _setting = MainWindow._setting

        def __init__(self):
            super().__init__()
            self.config = Config()
            self.parameters = {}
            self.worker = SimpleNamespace()
            self._save = Mock()
            self._request_test_access = Mock()
            layout = QVBoxLayout(self)
            self._add_parameter(layout, "delay", "答题延时")
            self.other = QPushButton("移出焦点")
            layout.addWidget(self.other)

    panel = Panel()
    panel.show()
    slider, text, _ = panel.parameters["delay"]
    try:
        text.setFocus()
        text.selectAll()
        QTest.keyClicks(text, "114514")
        qt_app.processEvents()
        assert text.text() == "114514"
        assert panel.config.delay == 0.8
        panel._request_test_access.assert_not_called()
        QTest.keyClick(text, Qt.Key.Key_Return)
        qt_app.processEvents()
        assert text.text() == "0.8" and slider.value() == 8
        panel._request_test_access.assert_called_once_with()
        panel._save.assert_not_called()

        text.selectAll()
        QTest.keyClicks(text, "5.7")
        assert panel.config.delay == 0.8
        panel.other.setFocus()
        qt_app.processEvents()
        assert text.text() == "5.7" and slider.value() == 57
        slider.setValue(100)
        assert text.text() == "10.0" and panel.config.delay == 10.0
    finally:
        panel.close()


def test_login_trigger_fires_on_enter_without_saving_the_marker(qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog

    from ui.login_dialog import LoginDialog

    dialog = LoginDialog(Config(license_key="previous"))
    dialog.show()
    try:
        dialog.license_field.setFocus()
        dialog.license_field.selectAll()
        QTest.keyClicks(dialog.license_field, "114514")
        assert dialog.isVisible() and not dialog.test_requested
        QTest.keyClick(dialog.license_field, Qt.Key.Key_Return)
        qt_app.processEvents()
        assert dialog.test_requested and dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.license_field.text() == "previous"
    finally:
        dialog.close()
