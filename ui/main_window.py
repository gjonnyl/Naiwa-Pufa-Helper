"""Qt widgets and asynchronous bridges for DOM and HTTPS operations."""

import logging
from concurrent.futures import Future, ThreadPoolExecutor

from PySide6.QtCore import QDateTime, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QSlider, QSplitter, QVBoxLayout, QWidget,
)

from config import Config, SITE_URL, app_dir
from core.api_client import ApiClient
from core.device import device_id
from core.exam_worker import Action, ExamWorker, Mode
from core.selectors import page_script, parse_question
from core.signer import signing_key
from ui.login_dialog import LoginDialog

LOGGER = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    authorization_failed = Signal(str)

    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.worker = ExamWorker(config.delay)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="naiwa-ask")
        self.request: tuple[Future, Action, int] | None = None
        self.credentials_version = 0
        self.loading = False
        self.closing = False
        self.client = None
        self.device = device_id()
        self.setWindowTitle("Naiwa Assistant")
        self.resize(1320, 830)
        self.setMinimumSize(860, 570)
        self._build()
        self.authorization_failed.connect(self._show_authorization)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self.browser.setUrl(QUrl(SITE_URL))
        self._refresh()
        if not config.license_key or not config.api_base_url:
            QTimer.singleShot(0, self.edit_license)

    def _build(self):
        central = QWidget(objectName="shell")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(14, 14, 14, 14)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter)
        self.profile = QWebEngineProfile("NaiwaAssistant", self)
        self.profile.setPersistentStoragePath(str(app_dir() / "browser"))
        self.profile.setCachePath(str(app_dir() / "browser-cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        self.browser = QWebEngineView(self.profile, splitter)
        self.browser.page().newWindowRequested.connect(
            lambda request: request.openIn(self.browser.page())
        )
        self.browser.loadStarted.connect(self._loading_started)
        self.browser.loadFinished.connect(self._loading_finished)
        self.browser.urlChanged.connect(self._invalidate_page)

        panel = QFrame(objectName="panel")
        panel.setMinimumWidth(282)
        controls = QVBoxLayout(panel)
        controls.setContentsMargins(18, 20, 18, 18)
        controls.setSpacing(12)
        title = QLabel("答题控制", objectName="title")
        controls.addWidget(title)
        indicator = QHBoxLayout()
        self.lamp = QLabel()
        self.lamp.setFixedSize(10, 10)
        self.status_text = QLabel()
        indicator.addWidget(self.lamp)
        indicator.addWidget(self.status_text, 1)
        controls.addLayout(indicator)

        self.start_button = QPushButton("开始答题", objectName="primary")
        self.start_button.clicked.connect(self._toggle_auto)
        controls.addWidget(self.start_button)
        self.single_button = QPushButton("单题查询")
        self.single_button.clicked.connect(lambda: self._start(Mode.SINGLE))
        controls.addWidget(self.single_button)

        self.delay_label = QLabel()
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(5, 50)
        self.slider.setValue(round(self.config.delay * 10))
        self.delay_label.setBuddy(self.slider)
        self.slider.valueChanged.connect(self._set_delay)
        self.slider.sliderReleased.connect(self._save)
        controls.addWidget(self.delay_label)
        controls.addWidget(self.slider)
        self._set_delay(self.slider.value())

        controls.addWidget(QLabel("实时日志"))
        self.activity = QPlainTextEdit(readOnly=True)
        self.activity.setMaximumBlockCount(500)
        controls.addWidget(self.activity, 1)
        edit = QPushButton("更换卡密")
        edit.clicked.connect(self.edit_license)
        controls.addWidget(edit)

        splitter.addWidget(self.browser)
        splitter.addWidget(panel)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([966, 322])
        self.setStyleSheet("""
            QWidget#shell { background: #d8e8ec; }
            QFrame#panel {
                background: rgba(243, 250, 252, 220);
                border: 1px solid #f7fcfd; border-radius: 18px;
            }
            QLabel { color: #214752; font-size: 13px; }
            QLabel#title { font-size: 22px; font-weight: 650; }
            QPushButton, QPlainTextEdit {
                color: #214752; background: #ffffff; border: 1px solid #c6dce1;
                border-radius: 9px; padding: 8px;
            }
            QPushButton:hover { background: #e8f5f7; }
            QPushButton:disabled { color: #697f85; background: #e3edef; }
            QPushButton#primary { color: white; background: #166a73; border-color: #166a73; }
            QPushButton#primary:hover { background: #10585f; }
            QPushButton#primary:disabled { color: #697f85; background: #e3edef; border-color: #c6dce1; }
        """)

    def _log(self, message: str):
        stamp = QDateTime.currentDateTime().toString("HH:mm:ss")
        self.activity.appendPlainText(f"[{stamp}] {message}")

    def _set_delay(self, value: int):
        self.worker.delay = self.config.delay = value / 10
        self.delay_label.setText(f"答题延迟  {self.config.delay:.1f} 秒")

    def _save(self):
        try:
            self.config.save()
            return True
        except OSError:
            LOGGER.exception("Could not save local settings")
            self._log("无法保存本地配置。")
            return False

    def edit_license(self):
        self.worker.pause()
        self._refresh()
        dialog = LoginDialog(self.config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.credentials_version += 1
        self.worker.reset_credentials()
        self.client = None
        self.config.license_key = dialog.license_field.text().strip()
        self.config.api_base_url = dialog.url_field.text().strip()
        if self._save():
            self._log("卡密已保存，将在首次查询时验证。")

    def _toggle_auto(self):
        if self.worker.mode is not Mode.IDLE:
            self.worker.pause()
            self._log("已暂停。")
            self._refresh()
        else:
            self._start(Mode.AUTO)

    def _start(self, mode: Mode):
        try:
            self.client = ApiClient(self.config.api_base_url, self.config.license_key,
                                    self.device, signing_key())
        except ValueError as error:
            QMessageBox.warning(self, "答题服务配置", str(error))
            return
        self.worker.start(mode)
        self._log("已开始自动答题。" if mode is Mode.AUTO else "正在查询当前题目。")
        self._refresh()

    def _invalidate_page(self):
        self.worker.invalidate_page()

    def _loading_started(self):
        self.loading = True
        self._invalidate_page()

    def _loading_finished(self, ok: bool):
        self.loading = False
        if not ok:
            self._log("网页加载失败。")
        self._refresh()

    def _show_authorization(self, message: str):
        QMessageBox.warning(self, "卡密鉴权失败", message)

    def _refresh(self):
        wait = self.worker.rate_limit_until - self.worker.clock()
        mode = self.worker.mode
        if mode is Mode.IDLE:
            label, color = "已暂停", "#6f8589"
        elif wait > 0:
            label, color = f"限流等待 {int(wait + 0.999)} 秒", "#a8670a"
        elif self.loading:
            label, color = "网页加载中", "#3a7ca3"
        elif mode is Mode.SINGLE:
            label, color = "单题查询中", "#3a7ca3"
        else:
            label, color = "自动答题中", "#248456"
        self.status_text.setText(label)
        self.lamp.setStyleSheet(f"background: {color}; border-radius: 5px")
        self.start_button.setText("暂停" if mode is not Mode.IDLE else "开始答题")
        self.start_button.setEnabled(mode is not Mode.IDLE or not self.loading)
        self.single_button.setEnabled(mode is Mode.IDLE and not self.loading)

    def _tick(self):
        if self.request is not None:
            future, action, version = self.request
            if future.done():
                self.request = None
                if version == self.credentials_version:
                    try:
                        result = future.result()
                    except Exception as error:
                        result = error
                    self._dispatch(self.worker.replied(action, result))
        if not self.loading and self.request is None:
            self._dispatch(self.worker.tick())
        self._refresh()

    def _dispatch(self, action: Action | None):
        if action is None or self.closing:
            return
        if action.kind in ("scan", "apply", "advance"):
            self.browser.page().runJavaScript(
                page_script(action.kind, action.question, action.answer),
                QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                lambda result: self._on_page_result(action, result),
            )
        elif action.kind == "ask":
            future = self.executor.submit(self.client.ask, action.question)
            self.request = future, action, self.credentials_version
        elif action.kind == "authorization":
            self._log(action.message)
            self._refresh()
            self.authorization_failed.emit(action.message)
        elif action.kind == "answer":
            self._log(f"查询结果 {'、'.join(action.answer)}")
        elif action.kind == "answered":
            self._log("已完成当前题，进入下一题。")
        elif action.kind == "notice":
            self._log(action.message)

    def _on_page_result(self, action: Action, result):
        if self.closing:
            return
        if action.kind == "scan":
            self._dispatch(self.worker.scanned(action, parse_question(result)))
        else:
            self._dispatch(self.worker.page_result(action, result))
        self._refresh()

    def closeEvent(self, event: QCloseEvent):
        self.closing = True
        self.timer.stop()
        self.worker.pause()
        self._save()
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)
