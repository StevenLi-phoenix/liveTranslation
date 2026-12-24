from __future__ import annotations

import logging
import os
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton, QSizePolicy, QSystemTrayIcon, QWidget

from . import __version__, paths, platforms
from .config import Config, read_key, write_key
from .core.prompt import TARGETS
from .engine import Engine
from .platforms import Target
from .reader import Reader
from .session import Session
from .spotter import Spotter
from .translator import LLM, Cache, LLMConfig

log = logging.getLogger(__name__)
OLLAMA = "http://localhost:11434/v1"


def icon(state: str = "off", size: int = 64) -> QIcon:
    """气泡里一个“文”字。空心 = 关，实心 = 开，红点 = 有问题，灰 = 准备中。笔画直接画，不依赖字体。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    g = QPainter(pm)
    g.setRenderHint(QPainter.RenderHint.Antialiasing)
    g.scale(size / 64, size / 64)
    blue, white = QColor(24, 120, 255) if state != "wait" else QColor(140, 146, 156), QColor(255, 255, 255)
    p = QPainterPath()
    p.addRoundedRect(QRectF(4, 5, 56, 45), 13, 13)
    tail = QPainterPath(QPointF(17, 46))
    for q in ((15, 61), (33, 48)):
        tail.lineTo(*q)
    p = p.united(tail)
    g.setPen(QPen(blue, 5))
    g.setBrush(blue if state in ("on", "app") else white)
    g.drawPath(p)
    g.setPen(QPen(white if state in ("on", "app") else blue, 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for a, b in (((32, 13), (32, 17)), ((18, 22), (46, 22)), ((40, 23), (20, 42)), ((24, 23), (44, 42))):
        g.drawLine(QPointF(*a), QPointF(*b))
    if state == "problem":
        g.setPen(Qt.PenStyle.NoPen)
        g.setBrush(QColor(235, 64, 52))
        g.drawEllipse(QPointF(53, 11), 10, 10)
    g.end()
    return QIcon(pm)


class Signals(QObject):
    toggle = Signal()
    peek = Signal(bool)
    ready = Signal(object)
    tried = Signal(str, bool)
    models = Signal(list)


class Settings(QWidget):
    def __init__(self, app: App) -> None:
        super().__init__()
        self.app, c = app, app.config
        self.setWindowTitle("实时翻译")
        self.setWindowIcon(icon("app"))
        self.setMinimumWidth(460)
        form = QFormLayout(self)
        form.setContentsMargins(24, 20, 24, 20)
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.status = QLabel(wordWrap=True)
        form.addRow(self.status)
        self.target = QComboBox()
        for k, v in TARGETS.items():
            self.target.addItem(v, k)
        self.target.setCurrentIndex(max(0, self.target.findData(c.target)))
        form.addRow("译成", self.target)

        self.base = QLineEdit(c.base, placeholderText="https://…/v1")
        local = QPushButton("用本机 Ollama")
        local.clicked.connect(lambda: (self.base.setText(OLLAMA), self.save(), self.fetch()))
        row = QHBoxLayout()
        row.addWidget(self.base, 1)
        row.addWidget(local)
        form.addRow("接口地址", row)
        self.model = QComboBox(editable=True)
        self.model.setEditText(c.model)
        self.model.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        form.addRow("模型", self.model)
        self.key = QLineEdit(read_key(), echoMode=QLineEdit.EchoMode.Password, placeholderText="本机模型不用填")
        form.addRow("API Key", self.key)
        self.try_ = QPushButton("试一下")
        self.result = QLabel(wordWrap=True)
        row = QHBoxLayout()
        row.addWidget(self.try_)
        row.addWidget(self.result, 1)
        form.addRow("", row)

        self.sync = QCheckBox("移动文字防抖", checked=c.sync, toolTip="文字移动时画面延后约 0.06 秒，译文与画面同步。动作游戏可关闭。")
        form.addRow("", self.sync)
        self.terms = QPlainTextEdit(c.glossary, placeholderText="Eve = 伊芙")
        self.terms.setFixedHeight(72)
        form.addRow("固定译法", self.terms)
        self.cache = QPushButton()
        self.cache.clicked.connect(lambda: (app.cache.clear(), self.refresh()))
        form.addRow("译文缓存", self.cache)
        keys = QLabel("Alt+Shift+T　翻译当前窗口 / 关闭　　　按住 Alt+Q　看原文")
        keys.setStyleSheet("color: gray")
        form.addRow(keys)

        self.target.currentIndexChanged.connect(self.save)
        self.sync.toggled.connect(self.save)
        self.terms.textChanged.connect(self.save)
        self.base.editingFinished.connect(lambda: (self.save(), self.fetch()))
        self.model.editTextChanged.connect(self.save)
        self.key.editingFinished.connect(self.save_key)
        self.try_.clicked.connect(self.attempt)
        app.signals.tried.connect(self.show_result)
        app.signals.models.connect(self.show_models)
        self.refresh()

    def refresh(self) -> None:
        self.cache.setText(f"清空 {len(self.app.cache.map)} 条")
        self.status.setText(self.app.problem)
        self.status.setStyleSheet("background: #fdecea; color: #a12a1f; padding: 8px; border-radius: 6px")
        self.status.setVisible(bool(self.app.problem))

    def save(self, *_: object) -> None:
        c = self.app.config
        c.target, c.base, c.model, c.sync, c.glossary = self.target.currentData(), self.base.text().strip(), self.model.currentText().strip(), self.sync.isChecked(), self.terms.toPlainText()
        c.save()
        self.app.push()

    def save_key(self) -> None:
        k = self.key.text().strip()
        if k != self.app.key:
            self.app.key = k
            if not write_key(k):
                self.show_result("系统没有可用的密钥库，这个 Key 只在本次运行有效", False)
            self.app.push()

    def fetch(self) -> None:
        """接口地址填好后自动列出模型，省得手打。"""
        llm = self.app.engine_translator()
        if llm.config.base:
            threading.Thread(target=lambda: self.app.signals.models.emit(llm.models()), daemon=True).start()

    def show_models(self, names: list[str]) -> None:
        cur = self.model.currentText()
        self.model.blockSignals(True)
        self.model.clear()
        self.model.addItems(names)
        self.model.setEditText(cur)
        self.model.blockSignals(False)
        if not cur and names:
            self.model.setEditText(names[0])

    def attempt(self) -> None:
        self.save()
        self.save_key()
        self.try_.setEnabled(False)
        self.show_result("翻译中…", True)
        llm, target = self.app.engine_translator(), self.app.config.target

        def go() -> None:
            t = time.perf_counter()
            try:
                if not llm.config.ready:
                    raise RuntimeError("先填接口地址和模型")
                r = llm.translate(["Press any key to start"], [], target, "", {})[0]
                msg = (f"{r}　{time.perf_counter() - t:.1f} 秒", True) if r else ("模型没有按格式返回译文，换一个试试", False)
            except RuntimeError as e:
                msg = (str(e), False)
            except Exception as e:  # noqa: BLE001
                log.info("试译失败：%s", type(e).__name__)
                msg = ("连不上这个地址", False)
            self.app.signals.tried.emit(*msg)

        threading.Thread(target=go, daemon=True).start()

    def show_result(self, s: str, ok: bool) -> None:
        self.try_.setEnabled(s != "翻译中…")
        self.result.setText(s)
        self.result.setStyleSheet("" if ok else "color: #c0392b")


class App(QObject):
    def __init__(self, qt: QApplication) -> None:
        super().__init__()
        self.qt = qt
        self.platform = platforms.load()
        self.config, self.key = Config.load(), read_key()
        self.cache = Cache(paths.DATA / "cache.jsonl")
        self.signals = Signals()
        self.session: Session | None = None
        self.engine: Engine | None = None
        self.last_front: Target | None = None
        self.pending: Target | None = None
        self.problem = ""
        self.settings: Settings | None = None
        self.tray = QSystemTrayIcon(icon("wait"), self)
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self.build_menu)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(lambda r: self.toggle() if r == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.build_menu()
        self.tray.show()
        self.signals.toggle.connect(self.toggle)
        self.signals.peek.connect(lambda on: self.session.peek(on) if self.session else None)
        self.signals.ready.connect(self.ready)
        if failed := self.platform.hotkeys(self.signals.toggle.emit, self.signals.peek.emit):
            self.fail(f"快捷键 {'、'.join(failed)} 被别的程序占用，可以从托盘图标开关")
        # 点托盘时最前面的是任务栏，所以平时记住上一个窗口
        self.watch = QTimer(self, interval=400)
        self.watch.timeout.connect(self.remember)
        self.watch.start()
        threading.Thread(target=self.load, daemon=True).start()
        if not (self.config.base and self.config.model) or not QSystemTrayIcon.isSystemTrayAvailable():
            self.open_settings()

    def load(self) -> None:
        t = time.perf_counter()
        spotter = None
        try:
            spotter = Spotter(paths.models())
        except Exception:
            log.exception("QTS 加载失败")
        try:
            reader = Reader()
            reader.warm()
        except Exception as e:
            log.exception("OCR 加载失败")
            self.signals.ready.emit(e)
            return
        log.info("就绪，用时 %.1f 秒", time.perf_counter() - t)
        self.signals.ready.emit((reader, spotter))

    def ready(self, r: object) -> None:
        if isinstance(r, Exception):
            self.fail("识别模型加载失败，请重新安装")
            return
        reader, spotter = r  # type: ignore[misc]
        self.engine = Engine(reader, spotter, self.engine_translator(), self.cache)
        self.session = Session(self.engine, self.platform)
        self.session.problem.connect(self.fail)
        if spotter is None:
            self.fail("跟踪模型缺失，移动文字将不跟随")
        self.push()
        self.update_icon()
        if self.pending:
            self.begin(self.pending)

    def engine_translator(self) -> LLM:
        return LLM(LLMConfig(self.config.base, self.config.model, self.key))

    def push(self) -> None:
        if self.engine and self.session:
            self.engine.translator = self.engine_translator()
            self.engine.options.target = self.config.target
            self.engine.options.glossary = self.config.terms()
            self.session.sync = self.config.sync

    def remember(self) -> None:
        if not (self.session and self.session.running) and (f := self.platform.front()):
            self.last_front = f

    def toggle(self) -> None:
        if self.session and self.session.running:
            self.session.stop()
            self.update_icon()
            return
        if not (self.config.base and self.config.model):
            self.fail("先填一个翻译服务：接口地址和模型")
            self.open_settings()
            return
        t = self.platform.front() or (self.last_front and self.platform.find(self.last_front.id))
        if not t:
            self.fail(self.platform.hint)
            return
        self.problem = ""
        if self.session:
            self.begin(t)
        else:
            self.pending = t  # 还在加载，好了就开始

    def begin(self, t: Target) -> None:
        self.pending = None
        assert self.session
        self.session.start(t)
        self.update_icon()

    def fail(self, s: str) -> None:
        log.warning("%s", s)
        self.problem = s
        self.update_icon()
        if self.settings and self.settings.isVisible():
            self.settings.refresh()
        else:
            self.tray.showMessage("实时翻译", s, icon("problem"), 6000)

    def update_icon(self) -> None:
        on = bool(self.session and self.session.running)
        self.tray.setIcon(icon("problem" if self.problem else "on" if on else "off" if self.session else "wait"))
        self.tray.setToolTip("实时翻译：" + (self.problem or ("开" if on else "关" if self.session else "准备中")))

    def build_menu(self) -> None:
        self.menu.clear()
        err = self.problem or (self.engine.stats.error if self.engine else None)
        if err:
            a = QAction(err, self.menu)
            a.triggered.connect(self.open_settings)
            self.menu.addAction(a)
            self.menu.addSeparator()
        on = bool(self.session and self.session.running)
        for text, f in ((("停止翻译" if on else "翻译刚才的窗口") + "\tAlt+Shift+T", self.toggle), ("设置…", self.open_settings), ("退出", self.quit)):
            a = QAction(text, self.menu)
            a.triggered.connect(f)
            self.menu.addAction(a)

    def open_settings(self) -> None:
        if not self.settings:
            self.settings = Settings(self)
        self.settings.refresh()
        self.settings.show()
        self.settings.raise_()
        self.settings.activateWindow()
        self.settings.fetch()

    def quit(self) -> None:
        if self.session:
            self.session.stop()
        self.tray.hide()
        self.qt.quit()


def run(open_settings: bool = False) -> int:
    qt = QApplication.instance() or QApplication([])
    qt.setApplicationName("LiveTranslation")
    qt.setApplicationVersion(__version__)
    qt.setQuitOnLastWindowClosed(False)
    qt.setWindowIcon(icon("app"))
    # 只开一份；再次启动 = 打开设置
    name = f"livetranslation-{os.environ.get('USERNAME') or os.environ.get('USER') or 'user'}"
    s = QLocalSocket()
    s.connectToServer(name)
    if s.waitForConnected(300):
        s.write(b"settings")
        s.waitForBytesWritten(300)
        return 0
    QLocalServer.removeServer(name)
    server = QLocalServer()
    server.listen(name)
    app = App(qt)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), app.open_settings()))
    if open_settings:
        app.open_settings()
    return qt.exec()
