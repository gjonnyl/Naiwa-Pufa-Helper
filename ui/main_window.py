"""Qt widgets and asynchronous bridges for DOM and HTTPS operations."""

import base64
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from html import escape
from pathlib import Path

from PySide6.QtCore import QDate, QDateTime, QSignalBlocker, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon
from PySide6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QSlider, QSplitter, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from config import (
    APP_NAME, APP_VERSION, MASCOT, SETTING_LIMITS, SITE_URL, Config, app_dir, committed_setting,
)
from core.api_client import (
    ApiError, TestSession, answer_client, check_for_update, service_url, verify_test_mode,
)
from core.bing_search import SearchResult, search, search_url
from core.device import device_id
from core.exam_worker import Action, ExamWorker, Mode, submission_due
from core.selectors import QuestionRecorder, page_script, parse_question, support_text
from ui.login_dialog import LoginDialog

LOGGER = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    authorization_failed = Signal(str)

    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.test_session: TestSession | None = None
        self.admin_task = None
        self.update_task = None
        self.support_request = None
        self.parameters = {}
        self.network = ThreadPoolExecutor(max_workers=2, thread_name_prefix="naiwa-service")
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
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(MASCOT)))
        QApplication.setWindowIcon(self.windowIcon())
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
        QTimer.singleShot(0, self._check_for_updates)
        if not config.license_key or not config.api_base_url:
            QTimer.singleShot(0, self.edit_license)

    def _build(self):
        central = QWidget(objectName="shell")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(12, 0, 12, 0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        layout.addWidget(splitter, 1)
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
        try:
            mascot = "data:image/png;base64," + base64.b64encode(MASCOT.read_bytes()).decode("ascii")
        except OSError:
            mascot = ""
        watch.setSourceCode(page_script("watch", mascot=mascot))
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
        panel.setMinimumWidth(325)
        controls = QVBoxLayout(panel)
        controls.setContentsMargins(18, 20, 18, 18)
        controls.setSpacing(9)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("答题控制", objectName="title"))
        self.mode_badge = QLabel("[测试模式]", objectName="modeBadge")
        self.mode_badge.setFixedHeight(22)
        self.mode_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.mode_badge.setVisible(False)
        heading.addWidget(self.mode_badge)
        heading.addStretch()
        controls.addLayout(heading)
        indicator = QHBoxLayout()
        self.lamp = QLabel()
        self.lamp.setFixedSize(10, 10)
        self.status_text = QLabel()
        indicator.addWidget(self.lamp)
        indicator.addWidget(self.status_text, 1)
        self.clock_label = QLabel()
        indicator.addWidget(self.clock_label)
        controls.addLayout(indicator)

        self.start_button = QPushButton("开始答题", objectName="primary")
        self.start_button.clicked.connect(self._toggle_auto)
        controls.addWidget(self.start_button)
        self.single_button = QPushButton("单题查询")
        self.single_button.clicked.connect(lambda: self._start(Mode.SINGLE))
        controls.addWidget(self.single_button)

        for key, title in (("auto_next", "自动翻页"), ("bing_fallback", "启用必应搜索")):
            option = QCheckBox(title)
            option.setChecked(getattr(self.config, key))
            option.toggled.connect(lambda value, name=key: self._setting(name, value))
            controls.addWidget(option)

        for key, title in (("delay", "答题延时"), ("skip_delay", "无解跳过延时"),
                           ("submit_minutes", "自动交卷阈值")):
            self._add_parameter(controls, key, title)

        self.tabs = QTabWidget()
        self.activity = QPlainTextEdit(readOnly=True)
        self.activity.setMaximumBlockCount(500)
        self.tabs.addTab(self.activity, "实时日志")
        bing_panel = QWidget()
        bing_layout = QVBoxLayout(bing_panel)
        bing_layout.setContentsMargins(4, 4, 4, 4)
        self.bing_text = QPlainTextEdit(readOnly=True)
        self.bing_text.setPlaceholderText("点击网页内奶蛙角色，或框选题干片段进行检索。")
        self.bing_link = QLabel()
        self.bing_link.setOpenExternalLinks(True)
        bing_layout.addWidget(self.bing_text, 1)
        bing_layout.addWidget(self.bing_link)
        restore = QPushButton("恢复网页支援图标")
        restore.clicked.connect(lambda: self._run_script("restore-mascot", lambda _: None))
        bing_layout.addWidget(restore)
        self.tabs.addTab(bing_panel, "必应小侦探")
        self.tabs.setMinimumHeight(125)
        controls.addWidget(self.tabs, 1)

        self.record_section, recording = self._foldout("录题工具")
        for text, callback in (("录入此题", self._record), ("导出新题 CSV", self._export),
                               ("一键同步到后端", self._sync_bank)):
            button = QPushButton(text)
            button.clicked.connect(callback)
            recording.addWidget(button)
        controls.addWidget(self.record_section)

        self.maintenance_section, maintenance = self._foldout("维护设置")
        self.backend_field = QLineEdit(placeholderText="临时后端地址（HTTPS）")
        maintenance.addWidget(self.backend_field)
        switch = QPushButton("临时切换后端")
        switch.clicked.connect(lambda: self._request_test_access(self.backend_field.text().strip()))
        maintenance.addWidget(switch)
        reload = QPushButton("远程重载挂载题库")
        reload.clicked.connect(self._reload_bank)
        maintenance.addWidget(reload)
        controls.addWidget(self.maintenance_section)
        edit = QPushButton("更换卡密")
        edit.clicked.connect(self.edit_license)
        controls.addWidget(edit)

        side = QScrollArea()
        side.setMinimumWidth(panel.minimumWidth() + 16)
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

    @staticmethod
    def _foldout(title: str):
        section = QWidget()
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        toggle = QToolButton(text=title, checkable=True)
        toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toggle.setArrowType(Qt.ArrowType.RightArrow)
        layout.addWidget(toggle)
        contents = QWidget()
        body = QVBoxLayout(contents)
        body.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(contents)
        contents.hide()
        toggle.toggled.connect(contents.setVisible)
        toggle.toggled.connect(lambda opened: toggle.setArrowType(
            Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow))
        section.setVisible(False)
        return section, body

    def _add_parameter(self, layout, key: str, title: str):
        low, high, scale = SETTING_LIMITS[key]
        row = QHBoxLayout()
        label = QLabel(title)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        edit = QLineEdit()
        edit.setFixedWidth(62)
        edit.setAccessibleName(title)
        edit.setObjectName(key + "Input")
        label.setBuddy(edit)
        self.parameters[key] = slider, edit, scale
        self._show_parameter(key)
        slider.valueChanged.connect(
            lambda ticks: self._setting(key, ticks if scale == 1 else ticks / scale))
        edit.editingFinished.connect(lambda: self._commit_parameter(key))
        row.addWidget(label)
        row.addWidget(slider, 1)
        row.addWidget(edit)
        row.addWidget(QLabel("分" if scale == 1 else "秒"))
        layout.addLayout(row)

    def _show_parameter(self, key):
        slider, edit, scale = self.parameters[key]
        value = getattr(self.config, key)
        with QSignalBlocker(slider):
            slider.setValue(round(value * scale))
        edit.setText(str(value) if scale == 1 else f"{value:.1f}")

    def _commit_parameter(self, key):
        _, edit, _ = self.parameters[key]
        value, trigger = committed_setting(key, edit.text(), getattr(self.config, key))
        self._setting(key, value)
        if trigger:
            QTimer.singleShot(0, self._request_test_access)

    def _setting(self, key, value):
        changed = getattr(self.config, key) != value
        setattr(self.config, key, value)
        if key in self.parameters:
            self._show_parameter(key)
        if key != "submit_minutes":
            setattr(self.worker, key, value)
        if key == "auto_next" and value:
            self.worker.held_key = None
        if changed:
            self._save()

    def _run_script(self, operation, callback, question=None, answer=(), **settings):
        if not self.closing:
            self.browser.page().runJavaScript(
                page_script(operation, question, answer, **settings),
                QWebEngineScript.ScriptWorldId.ApplicationWorld.value,
                callback,
            )

    def _record(self):
        session = self.test_session
        if session is None:
            return
        epoch = self.page_epoch

        def save_current(raw):
            if self.closing or self.page_epoch != epoch or self.test_session is not session:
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
        if self.test_session is None:
            return
        if not self.recorder.rows:
            self._log("当前没有可导出的新题。")
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出新题 CSV", f"新增题库_{QDate.currentDate().toString('yyyy-MM-dd')}.csv", "CSV (*.csv)"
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
        if dialog.test_requested:
            self._request_test_access(dialog.url_field.text().strip())
            return
        self.worker.reset_credentials()
        self.client = None
        self.test_session = None
        self.config.license_key = dialog.license_field.text().strip()
        self.config.api_base_url = dialog.url_field.text().strip()
        if self._save():
            self._log("卡密已保存，将在首次查询时验证。")
        self._check_for_updates()
        self._refresh()

    def _prompt(self, title, label, password=False):
        dialog = QInputDialog(self)
        dialog.setWindowTitle(f"{APP_NAME} · {title}")
        dialog.setWindowIcon(self.windowIcon())
        dialog.setLabelText(label)
        if password:
            dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.textValue().strip()
        return ""

    def _request_test_access(self, base_url=None):
        if self.admin_task is not None or self.closing:
            return
        base_url = base_url or (self.test_session.base_url if self.test_session else self.config.api_base_url)
        if not base_url:
            base_url = self._prompt("后端服务", "请输入用于测试授权的 HTTPS 后端地址")
        if not base_url:
            return
        try:
            base_url = service_url(base_url)
        except ValueError as error:
            QMessageBox.warning(self, APP_NAME, str(error))
            return
        code = self._prompt("测试模式授权码", "测试模式授权码", password=True)
        if not code:
            return
        generation = self.credentials_version

        def received(session):
            if generation != self.credentials_version:
                return
            if session is None:
                self._log("后端未授权测试模式。")
                QMessageBox.warning(self, APP_NAME, "后端未授权测试模式。")
                return
            self._pause()
            self.credentials_version += 1
            self.worker.reset_credentials()
            self.test_session = session
            self.backend_field.setText(session.base_url)
            self._log("当前会话已获测试授权。")
            self._refresh()

        self._admin_request(lambda: verify_test_mode(base_url, code, self.device), received)

    def _admin_request(self, operation, callback):
        if self.admin_task is None:
            self.admin_task = self.network.submit(operation), callback
        else:
            self._log("已有维护操作正在执行。")

    def _reload_bank(self):
        if self.test_session is not None:
            self._admin_request(self.test_session.reload_bank,
                                lambda _: self._log("远程题库重载请求已提交。"))

    def _sync_bank(self):
        session = self.test_session
        if session is None:
            return
        rows = self.recorder.for_sync()
        if not rows:
            self._log("没有可同步的录题。")
            return
        self._admin_request(lambda: session.sync_bank(rows),
                            lambda _: self._log(f"已提交 {len(rows)} 道题进行同步。"))

    def _check_for_updates(self):
        if self.config.api_base_url and self.update_task is None and not self.closing:
            self.update_task = self.network.submit(check_for_update, self.config.api_base_url)

    def _service_results(self):
        if self.admin_task and self.admin_task[0].done():
            future, callback = self.admin_task
            self.admin_task = None
            try:
                result = future.result()
            except (ApiError, ValueError) as error:
                self._log(str(error))
                QMessageBox.warning(self, APP_NAME, str(error))
            except Exception:
                self._log("维护请求失败。")
            else:
                callback(result)

        if (self.update_task is None or not self.update_task.done()
                or QApplication.activeModalWidget() is not None):
            return
        future, self.update_task = self.update_task, None
        try:
            update = future.result()
        except (ApiError, ValueError):
            self._log("暂时无法检查更新。")
            return
        if update is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setWindowIcon(self.windowIcon())
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"发现新版本 {update.version}（当前 {APP_VERSION}）")
        box.setInformativeText(update.changelog)
        download = box.addButton("下载安装包", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is download:
            QDesktopServices.openUrl(QUrl(update.download_url))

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
                self.client = answer_client(self.config, self.device, session=self.test_session)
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
        self.support_request = None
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
        authorized = self.test_session is not None
        self.mode_badge.setVisible(authorized)
        self.record_section.setVisible(authorized)
        self.maintenance_section.setVisible(authorized)
        self.clock_label.setVisible(self.countdown is not None)
        if self.countdown is not None:
            hours, remainder = divmod(self.countdown, 3600)
            minutes, seconds = divmod(remainder, 60)
            self.clock_label.setText(f"剩余 {hours:02d}:{minutes:02d}:{seconds:02d}")
        self.start_button.setText("暂停" if active else "开始答题")
        self.start_button.setEnabled(active or (not self.loading and self.request is None))
        self.single_button.setEnabled(ready)

    def _tick(self):
        self._service_results()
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
            if self.support_request is not None:
                question, self.support_request = self.support_request, None
                self._dispatch(self.worker.request_support(question))
            else:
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
            selection = support_text(raw)
            if selection is not None and question is not None and not self.confirm_until:
                self.tabs.setCurrentIndex(1)
                self.worker.pause()
                self.support_request = replace(question, search_text=selection)
            if not self.submission_armed or not question:
                return
            if self.submission_exam and question.exam_key != self.submission_exam:
                self._disarm_submission()
                return
            self.submission_exam = question.exam_key
            if submission_due(question, self.config.submit_minutes):
                self.worker.pause()
                self.support_request = None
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
        self.network.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)
