"""Local license and answer-service settings."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QLabel, QLineEdit, QVBoxLayout,
)

from config import Config, TEST_LICENSE
from core.api_client import ask_url


class LoginDialog(QDialog):
    def __init__(self, config: Config, parent=None):
        super().__init__(parent, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.test_mode = False
        self.setWindowTitle("卡密激活")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMinimumWidth(430)
        layout = QVBoxLayout(self)
        panel = QFrame(objectName="activationCard")
        panel.setStyleSheet("""
            QFrame#activationCard {
                background: rgba(233, 246, 248, 245);
                border: 1px solid rgba(255, 255, 255, 220);
                border-radius: 22px;
            }
            QLabel { color: #183a43; }
            QLineEdit {
                background: #ffffff; color: #183a43;
                border: 1px solid #afcdd2; border-radius: 8px; padding: 8px;
            }
        """)
        layout.addWidget(panel)
        form = QVBoxLayout(panel)
        form.setContentsMargins(24, 22, 24, 22)
        title = QLabel("卡密激活")
        title.setStyleSheet("font-size: 22px; font-weight: 650;")
        form.addWidget(title)
        key_label = QLabel("卡密")
        self.license_field = QLineEdit(config.license_key)
        self.license_field.setEchoMode(QLineEdit.EchoMode.Password)
        key_label.setBuddy(self.license_field)
        form.addWidget(key_label)
        form.addWidget(self.license_field)
        url_label = QLabel("答题服务地址")
        self.url_field = QLineEdit(config.api_base_url)
        self.url_field.setPlaceholderText("https://api.example.com")
        url_label.setBuddy(self.url_field)
        form.addWidget(url_label)
        form.addWidget(self.url_field)
        self.error = QLabel()
        self.error.setStyleSheet("color: #922d30;")
        self.error.setWordWrap(True)
        self.error.hide()
        form.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存卡密")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        test_button = buttons.addButton("测试模式进入", QDialogButtonBox.ButtonRole.ActionRole)
        test_button.clicked.connect(self._accept_test)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addWidget(buttons)
        self.license_field.setFocus()

    def _accept_test(self):
        self.test_mode = True
        super().accept()

    def accept(self):
        key = self.license_field.text().strip()
        if key == TEST_LICENSE:
            self._accept_test()
            return
        try:
            if not key or not key.isascii() or not key.isprintable():
                raise ValueError("请输入有效的卡密。")
            ask_url(self.url_field.text().strip())
        except ValueError as error:
            self.error.setText(str(error))
            self.error.show()
            return
        super().accept()
