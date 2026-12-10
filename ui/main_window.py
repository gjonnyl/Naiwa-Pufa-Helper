"""Qt widgets and asynchronous bridges for DOM and HTTPS operations."""

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from html import escape
from pathlib import Path

from PySide6.QtCore import QDateTime, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QSplitter,
    QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from config import Config, SITE_URL, TEST_LICENSE, app_dir
from core.api_client import answer_client
from core.bing_search import SearchResult, search, search_url
from core.device import device_id
from core.exam_worker import Action, ExamWorker, Mode, submission_due
from core.selectors import QuestionRecorder, page_script, parse_question
from ui.login_dialog import LoginDialog

LOGGER = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    authorization_failed = Signal(str)

    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.config.test_mode |= self.config.license_key == TEST_LICENSE
        self.worker = ExamWorker(config.delay, skip_delay=config.skip_delay,
                                 auto_next=config.auto_next, bing_fallback=config.bing_fallback)
        self.recorder = QuestionRecorder(app_dir() / "recorded_questions.json")
        self.page_epoch = 0
        self.next_probe = 0.0
        self.probing = False
        self.submission_armed = False
        self.submission_exam = ""
        self.confirm_until = 0.0
        self.countdown = None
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
        if not config.test_mode and (not config.license_key or not config.api_base_url):
            QTimer.singleShot(0, self.edit_license)

    def _build(self):
        central = QWidget(objectName="shell")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(14, 14, 14, 14)

        top = QHBoxLayout()
        self.mode_badge = QLabel("[测试模式]", objectName="modeBadge")
        self.clock_label = QLabel()
        top.addWidget(self.mode_badge)
        top.addStretch()
        top.addWidget(self.clock_label)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter)
        self.profile = QWebEngineProfile("NaiwaAssistant", self)
        self.profile.setPersistentStoragePath(str(app_dir() / "browser"))
        self.profile.setCachePath(str(app_dir() / "browser-cache"))
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies
        )
        watch = QWebEngineScript()
        watch.setName("Naiwa manual selection")
        watch.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        watch.setWorldId(QWebEngineScript.ScriptWorldId.ApplicationWorld.value)
        watch.setSourceCode(page_script("watch"))
        self.profile.scripts().insert(watch)

        browser_panel = QWidget()
        browser_layout = QVBoxLayout(browser_panel)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        navigation = QHBoxLayout()
        navigation.addWidget(self._nav_button("后退", lambda: self.browser.back()))
        navigation.addWidget(self._nav_button("刷新", lambda: self.browser.reload()))
        navigation.addWidget(self._nav_button("回到登录页", lambda: self.browser.setUrl(QUrl(SITE_URL))))
        navigation.addStretch()
        browser_layout.addLayout(navigation)
        self.browser = QWebEngineView(self.profile, browser_panel)
        browser_layout.addWidget(self.browser, 1)
        self.browser.page().newWindowRequested.connect(
            lambda request: request.openIn(self.browser.page())
        )
        self.browser.loadStarted.connect(self._loading_started)
        self.browser.loadFinished.connect(self._loading_finished)
        self.browser.urlChanged.connect(self._invalidate_page)

        panel = QFrame(objectName="panel")
        panel.setMinimumWidth(302)
        controls = QVBoxLayout(panel)
        controls.setContentsMargins(18, 20, 18, 18)
        controls.setSpacing(9)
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
        commands = QHBoxLayout()
        self.single_button = QPushButton("单题查询")
        self.single_button.clicked.connect(lambda: self._start(Mode.SINGLE))
        commands.addWidget(self.single_button)
        self.support_button = QPushButton("呼叫支援")
        self.support_button.clicked.connect(lambda: self._start(Mode.SUPPORT))
        commands.addWidget(self.support_button)
        controls.addLayout(commands)

        for key, title in (("auto_next", "自动翻页"), ("bing_fallback", "启用必应兜底")):
            option = QCheckBox(title)
            option.setChecked(getattr(self.config, key))
            option.toggled.connect(lambda value, name=key: self._setting(name, value))
            controls.addWidget(option)

        for key, title in (("delay", "答题延时"), ("skip_delay", "无解跳过延时"),
                           ("submit_minutes", "自动交卷阈值")):
            row = QHBoxLayout()
            label = QLabel(title)
            spin = QSpinBox() if key == "submit_minutes" else QDoubleSpinBox()
            if key == "submit_minutes":
                spin.setRange(1, 150)
                spin.setSuffix(" 分钟")
            else:
                spin.setRange(0.1, 10.0)
                spin.setDecimals(1)
                spin.setSingleStep(0.1)
                spin.setSuffix(" 秒")
            spin.setValue(getattr(self.config, key))
            spin.setKeyboardTracking(False)
            spin.valueChanged.connect(lambda value, name=key: self._setting(name, value))
            label.setBuddy(spin)
            row.addWidget(label, 1)
            row.addWidget(spin)
            controls.addLayout(row)

        self.tabs = QTabWidget()
        self.activity = QPlainTextEdit(readOnly=True)
        self.activity.setMaximumBlockCount(500)
        self.tabs.addTab(self.activity, "实时日志")
        bing_panel = QWidget()
        bing_layout = QVBoxLayout(bing_panel)
        bing_layout.setContentsMargins(4, 4, 4, 4)
        self.bing_text = QPlainTextEdit(readOnly=True)
        self.bing_text.setPlaceholderText("使用「呼叫支援」可查询当前题目。")
        self.bing_link = QLabel()
        self.bing_link.setOpenExternalLinks(True)
        bing_layout.addWidget(self.bing_text, 1)
        bing_layout.addWidget(self.bing_link)
        self.tabs.addTab(bing_panel, "必应小侦探")
        self.tabs.setMinimumHeight(125)
        controls.addWidget(self.tabs, 1)

        tools = QToolButton(text="录题工具", checkable=True)
        tools.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tools.setArrowType(Qt.ArrowType.RightArrow)
        controls.addWidget(tools)
        recording = QWidget()
        recording_layout = QHBoxLayout(recording)
        recording_layout.setContentsMargins(0, 0, 0, 0)
        record = QPushButton("录入此题")
        record.clicked.connect(self._record)
        recording_layout.addWidget(record)
        export = QPushButton("导出新题")
        export.clicked.connect(self._export)
        recording_layout.addWidget(export)
        recording.hide()
        tools.toggled.connect(recording.setVisible)
        tools.toggled.connect(lambda opened: tools.setArrowType(
            Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow))
        controls.addWidget(recording)
        edit = QPushButton("更换卡密")
        edit.clicked.connect(self.edit_license)
        controls.addWidget(edit)

        side = QScrollArea()
        side.setWidgetResizable(True)
        side.setFrameShape(QFrame.Shape.NoFrame)
        side.setWidget(panel)
        splitter.addWidget(browser_panel)
        splitter.addWidget(side)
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
            QLabel#modeBadge { color: #125e65; font-weight: 700; }
            QPushButton#navigation { background: transparent; border: 0; padding: 5px 10px; }
            QPushButton#navigation:hover { background: #eaf4f6; }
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

    @staticmethod
    def _nav_button(text, callback):
        button = QPushButton(text, objectName="navigation")
        button.clicked.connect(callback)
        return button

    def _setting(self, key, value):
        setattr(self.config, key, value)
        if key != "submit_minutes":
            setattr(self.worker, key, value)
        if key == "auto_next" and value:
            self.worker.held_key = None
        self._save()

    def _run_script(self, operation, callback, question=None, answer=(), **settings):
        if not self.closing:
            self.browser.page().runJavaScript(
                page_script(operation, question, answer, **settings),
                QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                callback,
            )

    def _record(self):
        epoch = self.page_epoch

        def save_current(raw):
            if self.closing or self.page_epoch != epoch:
                return
            question = parse_question(raw)
            if question is None:
                self._log("未找到可以录入的题目。")
                return
            self.tabs.setCurrentIndex(0)
            try:
                fresh = self.recorder.record(question)
            except OSError:
                self._log("无法保存录题记录。")
                return
            self._log("已录入当前题目。" if fresh else "当前题目已录入。")

        self._run_script("scan", save_current)

    def _export(self):
        if not self.recorder.rows:
            self._log("当前没有可导出的新题。")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出新题", "新题.csv", "CSV (*.csv)"
        )
        if filename:
            path = Path(filename)
            if not path.suffix:
                path = path.with_suffix(".csv")
            try:
                count = self.recorder.export(path)
            except OSError:
                QMessageBox.warning(self, "导出新题", "无法写入 CSV 文件。")
                return
            self.tabs.setCurrentIndex(0)
            self._log(f"已导出 {count} 道题。")

    def _save(self):
        try:
            self.config.save()
            return True
        except OSError:
            LOGGER.exception("Could not save local settings")
            self._log("无法保存本地配置。")
            return False

    def edit_license(self):
        self._pause()
        self.credentials_version += 1
        self._refresh()
        dialog = LoginDialog(self.config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.worker.reset_credentials()
        self.client = None
        self.config.test_mode = dialog.test_mode
        if not dialog.test_mode:
            self.config.license_key = dialog.license_field.text().strip()
            self.config.api_base_url = dialog.url_field.text().strip()
        if self._save():
            self._log("已进入测试模式。" if dialog.test_mode else "卡密已保存，将在首次查询时验证。")
        self._refresh()

    def _pause(self):
        self.worker.pause()
        self._disarm_submission()

    def _disarm_submission(self):
        self.submission_armed = False
        self.submission_exam = ""
        self.confirm_until = 0.0

    def _toggle_auto(self):
        if self.worker.mode is not Mode.IDLE or self.submission_armed or self.confirm_until:
            self._pause()
            self._log("已暂停。")
            self._refresh()
        else:
            self._start(Mode.AUTO)

    def _start(self, mode: Mode):
        if mode is not Mode.SUPPORT:
            try:
                self.client = answer_client(self.config, self.device)
            except ValueError as error:
                QMessageBox.warning(self, "答题服务配置", str(error))
                return
        self.worker.start(mode)
        if mode is Mode.AUTO:
            self.submission_armed = True
            self.submission_exam = ""
            self._log(f"已开始自动答题，剩余 {self.config.submit_minutes} 分钟时自动交卷。")
        elif mode is Mode.SUPPORT:
            self.tabs.setCurrentIndex(1)
            self._log("正在查询必应。")
        else:
            self._log("正在查询当前题目。")
        self._refresh()

    def _invalidate_page(self):
        self.page_epoch += 1
        self.probing = False
        self.countdown = None
        self._pause()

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
        if self.confirm_until:
            label, color = "正在确认交卷", "#a8670a"
        elif mode is Mode.IDLE and self.submission_armed:
            label, color = "等待定时交卷", "#3a7ca3"
        elif mode is Mode.IDLE:
            label, color = "已暂停", "#6f8589"
        elif wait > 0:
            label, color = f"限流等待 {int(wait + 0.999)} 秒", "#a8670a"
        elif self.loading:
            label, color = "网页加载中", "#3a7ca3"
        elif mode in (Mode.SINGLE, Mode.SUPPORT):
            label, color = ("查询必应中" if mode is Mode.SUPPORT else "单题查询中"), "#3a7ca3"
        else:
            label, color = "自动答题中", "#248456"
        self.status_text.setText(label)
        self.lamp.setStyleSheet(f"background: {color}; border-radius: 5px")
        active = mode is not Mode.IDLE or self.submission_armed or bool(self.confirm_until)
        ready = mode is Mode.IDLE and not self.loading and self.request is None and not self.confirm_until
        self.mode_badge.setVisible(self.config.test_mode)
        self.clock_label.setVisible(self.countdown is not None)
        if self.countdown is not None:
            hours, remainder = divmod(self.countdown, 3600)
            minutes, seconds = divmod(remainder, 60)
            self.clock_label.setText(f"剩余 {hours:02d}:{minutes:02d}:{seconds:02d}")
        self.start_button.setText("暂停" if active else "开始答题")
        self.start_button.setEnabled(active or (not self.loading and self.request is None))
        self.single_button.setEnabled(ready)
        self.support_button.setEnabled(ready)

    def _tick(self):
        now = self.worker.clock()
        if not self.loading and not self.probing and now >= self.next_probe:
            self.next_probe = now + 0.4
            self._probe(now)
        if self.request is not None:
            future, action, version = self.request
            if future.done():
                self.request = None
                if version == self.credentials_version:
                    try:
                        result = future.result()
                    except Exception as error:
                        result = error
                    if action.kind == "search":
                        if self.worker.pending == action:
                            self._show_search(result)
                        self._dispatch(self.worker.searched(action, result))
                    else:
                        self._dispatch(self.worker.replied(action, result))
        if not self.loading and self.request is None and not self.confirm_until:
            self._dispatch(self.worker.tick())
        self._refresh()

    def _show_search(self, result):
        if not isinstance(result, SearchResult):
            self.bing_text.setPlainText("必应搜索请求失败。")
            return
        answer = "、".join(result.answer) or "无可靠候选"
        parts = [f"候选 {answer}　置信度 {result.confidence:.0%}"]
        labels = {"focus": "蓝字提要", "bold": "重点", "featured": "精选", "result": "搜索摘要"}
        parts.extend(f"{labels[part.source]}  {part.text}" for part in result.snippets)
        if not result.snippets:
            parts.append("必应未返回可识别的摘要。")
        self.bing_text.setPlainText("\n\n".join(parts))

    def _probe(self, now):
        epoch = self.page_epoch
        if self.confirm_until and now >= self.confirm_until:
            self._disarm_submission()
            self._log("未检测到交卷确认，请检查网页上的交卷状态。")
            return
        self.probing = True

        def monitored(raw):
            if self.closing or self.page_epoch != epoch:
                return
            self.probing = False
            question = parse_question(raw)
            self.countdown = question.remaining_seconds if question else None
            if not self.submission_armed or not question:
                return
            if self.submission_exam and question.exam_key != self.submission_exam:
                self._disarm_submission()
                return
            self.submission_exam = question.exam_key
            if submission_due(question, self.config.submit_minutes):
                self.worker.pause()
                self.submission_armed = False
                self.confirm_until = self.worker.clock() + 5.0
                self.probing = True
                self._log("已达到交卷阈值，正在提交试卷。")
                self._run_script("submit", submitted, exam=question.exam_key,
                                 threshold=self.config.submit_minutes * 60)

        def submitted(result):
            if self.closing or self.page_epoch != epoch:
                return
            self.probing = False
            if self.confirm_until and result != "submitting":
                self._disarm_submission()
                self._log("未能点击交卷，请检查网页上的提交按钮。")

        def confirmed(result):
            if self.closing or self.page_epoch != epoch:
                return
            self.probing = False
            if not self.confirm_until or result == "waiting":
                return
            self._disarm_submission()
            if result == "confirmed":
                self._log("已点击交卷确认，请以网页显示的结果为准。")
            else:
                self._log("无法识别交卷确认框，请检查网页。")

        if self.confirm_until:
            self._run_script("confirm", confirmed, exam=self.submission_exam)
        else:
            self._run_script("monitor", monitored)

    def _dispatch(self, action: Action | None):
        if action is None or self.closing:
            return
        if action.kind in ("scan", "apply", "advance"):
            self._run_script(
                action.kind, lambda result: self._on_page_result(action, result),
                action.question, action.answer, mark=action.mark,
                advance=self.worker.mode is Mode.AUTO and self.config.auto_next,
            )
        elif action.kind in ("ask", "search"):
            if action.kind == "search":
                url = search_url(action.question)
                self.bing_link.setText(f'<a href="{escape(url, quote=True)}">直达必应</a>')
                self.bing_text.setPlainText("正在查询必应…")
            lookup = search if action.kind == "search" else self.client.ask
            future = self.executor.submit(lookup, action.question)
            self.request = future, action, self.credentials_version
        elif action.kind == "authorization":
            self._disarm_submission()
            self._log(action.message)
            self._refresh()
            self.authorization_failed.emit(action.message)
        elif action.kind == "answer":
            self._log(f"查询结果 {'、'.join(action.answer)}")
        elif action.kind == "answered":
            if action.mark:
                status = {"exact": "精确命中", "fuzzy": "模糊命中", "bing": "必应命中", "miss": "无解"}
                self._log(f"当前题{status[action.mark]}。")
        elif action.kind in ("notice", "completed"):
            if action.kind == "notice" and self.worker.mode is Mode.IDLE:
                self._disarm_submission()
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
        self._pause()
        self._save()
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)
