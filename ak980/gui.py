"""Главное окно: подключение (USB / 2.4G), подсветка, поклавишная подсветка, система, экран, сырые пакеты."""
from __future__ import annotations

import ctypes
import json
import random
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontDatabase, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QColorDialog, QComboBox, QDockWidget,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QSlider, QSpinBox, QSplitter, QStyle,
                               QSystemTrayIcon, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import __version__
from .keymap import HID_KEY_NAMES, KEY_CATEGORIES, build_table, describe, is_fn_key
from .layout import Layout, LayoutError, KeyDef, parse_layout
from .protocol import (CMD_DELAY_MS, ENTRY_FN, ENTRY_NONE, MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP,
                       MACRO_ACT_MOUSE_DOWN, MACRO_ACT_MOUSE_UP, MACRO_MAX_BUF, MACRO_MAX_SLOTS,
                       MACRO_MIN_DELAY_MS, MACRO_MODES, MACRO_MOUSE_NAMES, MEDIA, MOD_ALT, MOD_CTRL, MOD_GUI,
                       MOD_SHIFT, MODES, MOUSE, PDATA_LEN, RAW_CHECKSUM_AT, RAW_LEN, RESPOND_LEVEL_DETAILS,
                       SYSTEM_KEYS, WINDOWS_SHORTCUTS, DeviceInfo, Keyboard, MacroStep, ProtocolError, Transport,
                       build_macro_raw, build_macro_usb_blob, connect, entry_key, entry_macro, entry_media,
                       entry_mouse, entry_multikey, entry_system, enumerate_devices, find_screen_device,
                       frame_checksum, hid_to_vk, make_pdata, open_device, open_screen_device, usable, vk_to_hid)
from . import effects as fx
from .rgb565 import (FRAME_BYTES, MAX_FRAMES, SCREEN_H, SCREEN_W, Frame, export_bin, image_to_rgb565,
                     load_frames)
from .screen import chunk_count, delay_byte, upload_screen
from .storage import Storage

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

RGB = tuple[int, int, int]
PRESETS: list[tuple[str, RGB]] = [  # ASSUMED: «7 фиксированных пресетов» из оригинала в спецификации не перечислены
    ("Красный", (255, 0, 0)), ("Оранжевый", (255, 128, 0)), ("Жёлтый", (255, 255, 0)), ("Зелёный", (0, 255, 0)),
    ("Голубой", (0, 255, 255)), ("Синий", (0, 0, 255)), ("Фиолетовый", (160, 0, 255))]
DIR_LABELS = {2: ["0 · вперёд (→ / по часовой)", "1 · назад (← / против часовой)"],
              4: ["0 · вправо", "1 · влево", "2 · вверх", "3 · вниз"]}


def original_driver_running() -> bool:
    """Запущен ли оригинальный драйвер AJAZZ (DeviceDriver.exe, в т.ч. свёрнутый в трей): он сам опрашивает приёмник
    и может мешать записи в тот же канал."""
    if psutil is None:
        return False
    try:
        return any((p.info.get("name") or "").lower() == "devicedriver.exe" for p in psutil.process_iter(["name"]))
    except Exception:  # noqa: BLE001
        return False


HINT_ORIGINAL = ("\n\nЗапущен оригинальный драйвер AJAZZ (DeviceDriver.exe, возможно в трее) — он занимает тот же канал "
                 "приёмника. Закройте его полностью (правый клик по значку в трее → выход) и повторите.")


def css(c: RGB) -> str:
    return f"rgb({c[0]},{c[1]},{c[2]})"


def _load_app_icon() -> Optional[QIcon]:
    roots = [Path(__file__).resolve().parents[1], Path.cwd()]
    if getattr(sys, "frozen", False):
        roots.insert(0, Path(sys.executable).parent)
        if hasattr(sys, "_MEIPASS"):
            roots.insert(0, Path(sys._MEIPASS))
    for base in roots:
        for rel in ("assets/app_icon.ico", "assets/app_icon.png"):
            p = base / rel
            if p.is_file():
                ic = QIcon(str(p))
                if not ic.isNull():
                    return ic
    return None


class _Signals(QObject):
    done = Signal(object, object)


class _Task(QRunnable):
    def __init__(self, fn: Callable):
        super().__init__()
        self.fn, self.signals = fn, _Signals()

    def run(self) -> None:
        try:
            self.signals.done.emit(self.fn(), None)
        except Exception as exc:  # noqa: BLE001 — показываем любую ошибку пользователю
            self.signals.done.emit(None, exc)


_QT_KEY_TO_HID: dict[int, int] = {
    **{int(Qt.Key.Key_A) + i: 0x04 + i for i in range(26)},
    **{int(Qt.Key.Key_1) + i: 0x1E + i for i in range(9)},
    int(Qt.Key.Key_0): 0x27,
    int(Qt.Key.Key_Return): 0x28, int(Qt.Key.Key_Enter): 0x58, int(Qt.Key.Key_Escape): 0x29,
    int(Qt.Key.Key_Backspace): 0x2A, int(Qt.Key.Key_Tab): 0x2B, int(Qt.Key.Key_Space): 0x2C,
    int(Qt.Key.Key_Minus): 0x2D, int(Qt.Key.Key_Equal): 0x2E, int(Qt.Key.Key_BracketLeft): 0x2F,
    int(Qt.Key.Key_BracketRight): 0x30, int(Qt.Key.Key_Backslash): 0x31, int(Qt.Key.Key_Semicolon): 0x33,
    int(Qt.Key.Key_Apostrophe): 0x34, int(Qt.Key.Key_QuoteLeft): 0x35, int(Qt.Key.Key_Comma): 0x36,
    int(Qt.Key.Key_Period): 0x37, int(Qt.Key.Key_Slash): 0x38, int(Qt.Key.Key_CapsLock): 0x39,
    **{int(Qt.Key.Key_F1) + i: 0x3A + i for i in range(12)},
    **{int(Qt.Key.Key_F13) + i: 0x68 + i for i in range(12)},
    int(Qt.Key.Key_Print): 0x46, int(Qt.Key.Key_ScrollLock): 0x47, int(Qt.Key.Key_Pause): 0x48,
    int(Qt.Key.Key_Insert): 0x49, int(Qt.Key.Key_Home): 0x4A, int(Qt.Key.Key_PageUp): 0x4B,
    int(Qt.Key.Key_Delete): 0x4C, int(Qt.Key.Key_End): 0x4D, int(Qt.Key.Key_PageDown): 0x4E,
    int(Qt.Key.Key_Right): 0x4F, int(Qt.Key.Key_Left): 0x50, int(Qt.Key.Key_Down): 0x51,
    int(Qt.Key.Key_Up): 0x52, int(Qt.Key.Key_NumLock): 0x53,
    int(Qt.Key.Key_Menu): 0x65,
    int(Qt.Key.Key_Control): 0xE0, int(Qt.Key.Key_Shift): 0xE1, int(Qt.Key.Key_Alt): 0xE2,
    int(Qt.Key.Key_Meta): 0xE3, int(Qt.Key.Key_AltGr): 0xE6,
}


def qt_key_to_hid(event) -> int:
    """Определяет USB HID-код клавиши по QKeyEvent (через VK из 0x451A20 + fallback Qt.Key)."""
    vk = int(event.nativeVirtualKey() or 0)
    if vk:
        if vk == 0x10:
            return 0xE5 if int(event.nativeScanCode() or 0) == 0x36 else 0xE1
        if vk == 0x11:
            return 0xE0
        if vk == 0x12:
            return 0xE2
        hid = vk_to_hid(vk)
        if hid:
            return hid
    return _QT_KEY_TO_HID.get(int(event.key()), 0)


class _MacroRecorderBox(QLabel):
    """Поле перехвата нажатий клавиатуры и кликов мыши во время записи макроса."""
    captured = Signal(int, int)     # kind (2..5), code (HID или 1/2/3 для мыши)

    def __init__(self):
        super().__init__("Нажмите «Начать запись», затем нажимайте клавиши или кнопки мыши в этом поле.")
        self.recording = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setWordWrap(True)
        self.setMinimumHeight(44)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._apply_style()

    def set_recording(self, active: bool) -> None:
        self.recording = active
        if active:
            self.setText("● Идёт запись: нажимайте клавиши или кликайте мышью здесь…")
            self.setFocus()
        else:
            self.setText("Нажмите «Начать запись», затем нажимайте клавиши или кнопки мыши в этом поле.")
        self._apply_style()

    def _apply_style(self) -> None:
        if self.recording:
            self.setStyleSheet("border:2px solid #d92d20;border-radius:4px;padding:6px;background:#fff5f5;color:#912018")
        else:
            self.setStyleSheet("border:1px dashed #888;border-radius:4px;padding:6px;background:#fafafa;color:#444")

    def event(self, ev):
        if self.recording and ev.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            if not ev.isAutoRepeat():
                hid = qt_key_to_hid(ev)
                if hid:
                    kind = MACRO_ACT_KEY_DOWN if ev.type() == QEvent.Type.KeyPress else MACRO_ACT_KEY_UP
                    self.captured.emit(kind, hid)
            ev.accept()
            return True
        return super().event(ev)

    def _mouse_code(self, btn) -> int:
        return {Qt.MouseButton.LeftButton: 1, Qt.MouseButton.MiddleButton: 2,
                Qt.MouseButton.RightButton: 3}.get(btn, 0)

    def mousePressEvent(self, ev) -> None:
        if self.recording:
            code = self._mouse_code(ev.button())
            if code:
                self.captured.emit(MACRO_ACT_MOUSE_DOWN, code)
                ev.accept()
                return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self.recording:
            code = self._mouse_code(ev.button())
            if code:
                self.captured.emit(MACRO_ACT_MOUSE_UP, code)
                ev.accept()
                return
        super().mouseReleaseEvent(ev)


class KeyboardView(QWidget):
    """Клик/протяжка левой кнопкой — красить, правая — стереть."""
    painted = Signal(int, bool)   # light_index, erase

    def __init__(self, layout: Layout, drag_paint: bool = True):
        super().__init__()
        self.layout_ = layout
        self.colors: dict[int, RGB] = {}
        self.selected_light_index: Optional[int] = None
        self._drag_paint = drag_paint
        self.setMinimumSize(640, 240)

    def set_layout(self, layout: Layout) -> None:
        self.layout_, self.colors, self.selected_light_index = layout, {}, None
        self.update()

    def _xf(self):
        L = self.layout_
        lw, lh = max(L.width, 1), max(L.height, 1)
        s = min(self.width() / lw, self.height() / lh)
        return s, (self.width() - lw * s) / 2, (self.height() - lh * s) / 2

    def _hit(self, pos) -> Optional[KeyDef]:
        s, ox, oy = self._xf()
        if s <= 0:
            return None
        x, y = (pos.x() - ox) / s, (pos.y() - oy) / s
        return next((k for k in self.layout_.keys if k.left <= x < k.left + k.width and k.top <= y < k.top + k.height), None)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s, ox, oy = self._xf()
        font = QFont(self.font())
        font.setPointSizeF(max(6.0, 8 * s))
        p.setFont(font)
        for k in self.layout_.keys:
            col = self.colors.get(k.light_index)
            fill = QColor(*col) if col else QColor(60, 60, 64)
            selected = k.light_index == self.selected_light_index
            p.setPen(QPen(QColor(80, 170, 255), 2.5) if selected else QPen(QColor(20, 20, 20), 1))
            p.setBrush(fill)
            rect = (ox + k.left * s, oy + k.top * s, k.width * s, k.height * s)
            p.drawRoundedRect(*rect, 4, 4)
            lum = 0.299 * fill.red() + 0.587 * fill.green() + 0.114 * fill.blue()
            p.setPen(QColor(0, 0, 0) if lum > 140 else QColor(235, 235, 235))
            p.drawText(int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]), Qt.AlignmentFlag.AlignCenter, k.name)

    def _paint_at(self, event) -> None:
        k = self._hit(event.position())
        buttons = event.buttons()
        if k and buttons & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton):
            self.painted.emit(k.light_index, bool(buttons & Qt.MouseButton.RightButton))

    def mousePressEvent(self, event) -> None:
        self._paint_at(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_paint:
            self._paint_at(event)


class MainWindow(QMainWindow):
    logged = Signal(str)
    progressed = Signal(int)

    def __init__(self, layout: Layout, storage: Storage, dry_run: bool = False):
        super().__init__()
        self.setWindowTitle(f"AK980 Config {__version__}")
        self._app_icon = _load_app_icon()
        if self._app_icon is not None:
            self.setWindowIcon(self._app_icon)
        self.resize(980, 760)
        self.layout_, self.storage = layout, storage
        self.pool = QThreadPool.globalInstance()
        self._dev_pool = QThreadPool(self)
        self._dev_pool.setMaxThreadCount(1)     # строгая очередь команд к HID без гонок между потоками
        self._poll_pool = QThreadPool(self)
        self._poll_pool.setMaxThreadCount(1)    # фоновый опрос HID без подвисаний интерфейса
        self._tasks = set()
        self.profile_id = storage.active_profile()
        self._loading_ui = False
        self._force_quit = False
        self.tray_icon: Optional[QSystemTrayIcon] = None
        self.transport = Transport(log=self.logged.emit, dry_run=dry_run,
                                   delay_ms=max(layout.cmd_delay_ms or CMD_DELAY_MS, CMD_DELAY_MS))
        self.kb = Keyboard(self.transport)
        self.dev, self.info, self._known = None, None, set()
        self.link_kind = "feature"
        self.uploading = False
        self._cancel = False
        self._closing = False
        self._poll_busy = False
        self._want_reconnect = False
        self._reconnect_attempts = 0
        self._next_reconnect_at = 0.0
        self._last_autoconnect_err = ""
        self._screen_target = None
        self._screen_source_path: Optional[Path] = None
        self.overrides: dict[int, dict[int, bytes]] = {
            0: storage.load_keymap(0, self.profile_id),
            1: storage.load_keymap(1, self.profile_id),
        }
        self.sel_key: Optional[KeyDef] = None
        self.devices: list[DeviceInfo] = []
        self.light_color: RGB = (255, 255, 255)
        self.paint_color: RGB = (255, 0, 0)
        self.frames: list[Frame] = []
        self._gif_playing = False
        self._busy = False
        self._macro_steps: list[MacroStep] = []
        self._current_macro_id: Optional[int] = None
        self._macro_last_ts: Optional[float] = None

        self._build_log()
        self._build_tabs()
        self._build_menu()
        self._build_tray()
        self.logged.connect(self._append_log)
        self.progressed.connect(lambda v: self.progress_bar.setValue(v))
        self._load_app_config(dry_run)
        self.dry_chk.setChecked(dry_run)
        self._load_saved_light()
        self.status = self.statusBar()
        self.refresh_devices(initial=True)
        if not dry_run and self.auto_chk.isChecked():
            cands = self._candidates()
            if cands:
                self._want_reconnect = True
                self.connect_devices(cands, interactive=False)
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self._poll)
        self.timer.start()
        self._hotplug_timer = QTimer(self, singleShot=True, interval=250)
        self._hotplug_timer.timeout.connect(self._poll)
        self._update_state()

    # ---------- общие помощники ----------
    def run_async(self, fn: Callable, on_ok: Optional[Callable] = None, what: str = "",
                  on_finally: Optional[Callable] = None, on_error: Optional[Callable] = None,
                  pool: Optional[QThreadPool] = None) -> None:
        task = _Task(fn)
        self._tasks.add(task)

        def done(result, err) -> None:
            self._tasks.discard(task)
            if self._closing:
                return
            if on_finally:
                on_finally()
            if err is not None:
                self._append_log(f"ERR {what}: {err}")
                self.status.showMessage(f"{what}: {err}", 8000)
                if self.connected and (getattr(err, "io_error", False) or self.transport.device is None):
                    self._handle_io_disconnect()
                if on_error:
                    on_error(err)
            else:
                if what:
                    self.status.showMessage(f"{what}: готово", 4000)
                if on_ok:
                    on_ok(result)

        task.signals.done.connect(done, Qt.ConnectionType.QueuedConnection)
        (pool or self._dev_pool).start(task)

    def _exec_with_recovery(self, info: Optional[DeviceInfo], link_kind: str,
                            fn: Callable[[], object]) -> tuple[object, Optional[object]]:
        try:
            return fn(), None
        except ProtocolError as exc:
            if not exc.io_error or info is None or self.transport.dry_run:
                raise
            self.transport.log("Связь прервана — пробую переоткрыть интерфейс и повторить команду…")
            with self.transport.session():
                old_dev = self.transport.device
                self.transport.device = None
                if old_dev is not None:
                    try:
                        old_dev.close()
                    except Exception:  # noqa: BLE001
                        pass
                new_dev = open_device(info)
                self.transport.device = new_dev
                self.transport.mode = link_kind
                try:
                    self.kb.handshake()
                    return fn(), new_dev
                except Exception:
                    self.transport.device = None
                    try:
                        new_dev.close()
                    except Exception:  # noqa: BLE001
                        pass
                    raise

    def run_device_cmd(self, fn: Callable[[], object], on_ok: Optional[Callable] = None,
                       what: str = "", on_finally: Optional[Callable] = None,
                       on_error: Optional[Callable] = None) -> None:
        info, link_kind = self.info, self.link_kind

        def work() -> tuple[object, Optional[object]]:
            return self._exec_with_recovery(info, link_kind, fn)

        def ok(pair: tuple[object, Optional[object]]) -> None:
            res, new_dev = pair
            if new_dev is not None:
                self.dev = new_dev
                self._append_log("Связь с клавиатурой восстановлена")
                self._update_state()
            if on_ok:
                on_ok(res)

        self.run_async(work, ok, what=what, on_finally=on_finally, on_error=on_error, pool=self._dev_pool)

    def _handle_io_disconnect(self) -> None:
        self._append_log("Связь с клавиатурой потеряна (ошибка ввода-вывода)")
        want = self.auto_chk.isChecked() and not self.transport.dry_run
        self._drop_device()
        if want:
            self._want_reconnect = True
            self._reconnect_attempts = 0
            self._next_reconnect_at = time.monotonic() + 2.0

    def _append_log(self, text: str) -> None:
        self.log.appendPlainText(text)

    @property
    def connected(self) -> bool:
        return self.dev is not None

    def _ready(self) -> bool:
        if self.uploading:
            QMessageBox.information(self, "Идёт загрузка экрана", "Дождитесь окончания загрузки или отмените её.")
            return False
        if self.connected or self.transport.dry_run:
            return True
        QMessageBox.information(self, "Нет подключения", "Сначала подключите клавиатуру на вкладке «Подключение» "
                                "(или включите режим «Без устройства» для проверки пакетов).")
        return False

    # ---------- построение интерфейса ----------
    def _build_log(self) -> None:
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=3000)
        fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fixed.setPointSize(9)
        self.log.setFont(fixed)
        clear, save = QPushButton("Очистить"), QPushButton("Сохранить…")
        clear.clicked.connect(self.log.clear)
        save.clicked.connect(self._save_log)
        row = QHBoxLayout()
        row.addWidget(QLabel("Журнал пакетов (TX/RX)"))
        row.addStretch()
        row.addWidget(clear)
        row.addWidget(save)
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.addLayout(row)
        lay.addWidget(self.log)
        dock = QDockWidget("Журнал", self)
        dock.setWidget(box)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)

    def _save_log(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить журнал", "ak980_log.txt", "Текст (*.txt)")
        if path:
            Path(path).write_text(self.log.toPlainText(), encoding="utf-8")

    def _build_menu(self) -> None:
        menu = self.menuBar().addMenu("Файл")
        act = QAction("Открыть раскладку (rgb-keyboard.xml)…", self)
        act.triggered.connect(self._open_layout)
        exp = QAction("Экспорт профиля (JSON)…", self)
        exp.triggered.connect(self._export_profile)
        imp = QAction("Импорт профиля (JSON)…", self)
        imp.triggered.connect(self._import_profile)
        quit_ = QAction("Выход", self)
        quit_.triggered.connect(self._quit_app)
        menu.addAction(act)
        menu.addSeparator()
        menu.addAction(exp)
        menu.addAction(imp)
        menu.addSeparator()
        menu.addAction(quit_)

    def _build_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = self._app_icon or self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(f"AK980 Config {__version__}")
        menu = QMenu(self)
        act_show = QAction("Показать / скрыть окно", self)
        act_show.triggered.connect(self._toggle_visible)
        act_quit = QAction("Выход", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda reason: self._toggle_visible()
                               if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray_icon = tray

    def _toggle_visible(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _quit_app(self) -> None:
        self._force_quit = True
        self.close()

    def _build_tabs(self) -> None:
        root = QWidget()
        root_lay = QVBoxLayout(root)
        root_lay.setContentsMargins(6, 6, 6, 0)

        pbar = QHBoxLayout()
        pbar.addWidget(QLabel("Профиль:"))
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(160)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        pbar.addWidget(self.profile_combo)
        for text, fn in (("+", self._new_profile), ("Переименовать", self._rename_profile),
                         ("Удалить", self._delete_profile), ("Экспорт…", self._export_profile),
                         ("Импорт…", self._import_profile)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            pbar.addWidget(b)
        pbar.addStretch()
        root_lay.addLayout(pbar)
        self._refresh_profile_combo()

        tabs = self.tabs = QTabWidget()
        tabs.addTab(self._tab_connection(), "Подключение")
        self.light_tab = self._tab_light()
        tabs.addTab(self.light_tab, "Подсветка")
        tabs.currentChanged.connect(self._tab_changed)
        tabs.addTab(self._tab_userlight(), "Поклавишная подсветка")
        tabs.addTab(self._tab_keys(), "Клавиши")
        tabs.addTab(self._tab_macros(), "Макросы")
        tabs.addTab(self._tab_system(), "Система")
        tabs.addTab(self._tab_screen(), "Экран")
        tabs.addTab(self._tab_raw(), "Сырые пакеты")
        root_lay.addWidget(tabs)
        self.setCentralWidget(root)

    def _tab_connection(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.state_lbl = QLabel()
        self.state_lbl.setStyleSheet("font-size:15px;font-weight:bold")
        lay.addWidget(self.state_lbl)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Авто (USB и 2.4G)", None)
        for m in MODES:
            self.mode_combo.addItem(m.label, m.key)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.dev_combo = QComboBox()
        form = QFormLayout()
        form.addRow("Режим подключения", self.mode_combo)
        form.addRow("HID-интерфейс", self.dev_combo)
        lay.addLayout(form)

        row = QHBoxLayout()
        self.btn_refresh, self.btn_connect = QPushButton("Обновить список"), QPushButton("Подключиться")
        self.btn_auto, self.btn_disc = QPushButton("Автоподбор интерфейса"), QPushButton("Отключиться")
        self.btn_hs = QPushButton("Handshake / пинг")
        self.btn_diag = QPushButton("Диагностика HID")
        self.btn_diag.clicked.connect(self._diagnostics)
        self.btn_refresh.clicked.connect(lambda: self.refresh_devices())
        self.btn_connect.clicked.connect(self._connect_selected)
        self.btn_auto.clicked.connect(lambda: self.connect_devices(self._candidates(), interactive=True))
        self.btn_disc.clicked.connect(self.disconnect)
        self.btn_hs.clicked.connect(self._handshake)
        for b in (self.btn_refresh, self.btn_connect, self.btn_auto, self.btn_disc, self.btn_hs, self.btn_diag):
            row.addWidget(b)
        lay.addLayout(row)

        opts = QGroupBox("Параметры обмена")
        ol = QFormLayout(opts)
        self.auto_chk = QCheckBox("Подключаться автоматически при появлении устройства")
        self.auto_chk.setChecked(True)
        self.all_chk = QCheckBox("Автоподбор: пробовать вообще все HID-интерфейсы (по умолчанию — только подходящие)")
        self.ack_chk = QCheckBox("Ждать подтверждение (USB: ACK, 2.4G: эхо кадра). Отключите, если устройство не отвечает")
        self.ack_chk.setChecked(True)
        self.dry_chk = QCheckBox("Без устройства: только формировать и писать пакеты в журнал")
        self.tray_chk = QCheckBox("Сворачивать в системный трей при закрытии окна")
        self.delay_spin = QSpinBox(minimum=CMD_DELAY_MS, maximum=500, suffix=" мс", value=self.transport.delay_ms)
        self.ack_chk.toggled.connect(lambda v: setattr(self.transport, "wait_ack", v))
        self.auto_chk.toggled.connect(self._set_auto_connect)
        self.dry_chk.toggled.connect(self._set_dry)
        self.tray_chk.toggled.connect(self._set_tray)
        self.delay_spin.valueChanged.connect(lambda v: setattr(self.transport, "delay_ms", v))
        ol.addRow(self.auto_chk)
        ol.addRow(self.all_chk)
        ol.addRow(self.ack_chk)
        ol.addRow(self.dry_chk)
        ol.addRow(self.tray_chk)
        ol.addRow("Пауза между пакетами (мин. 35 мс)", self.delay_spin)
        lay.addWidget(opts)

        self.layout_lbl = QLabel()
        self.layout_lbl.setWordWrap(True)
        lay.addWidget(self.layout_lbl)
        lay.addStretch()
        return w

    def _tab_light(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.fx_view = KeyboardView(self.layout_)
        self.fx_view.setMinimumHeight(210)
        self.fx_view.painted.connect(self._fx_press)
        lay.addWidget(self.fx_view, 1)
        hint = QLabel("Предпросмотр эффекта (ориентировочный). Кликните по клавише, чтобы «нажать» её — "
                      "так проявляются эффекты, реагирующие на нажатия.")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.effect_combo = QComboBox()
        for e in fx.EFFECTS:
            self.effect_combo.addItem(f"{e.mode:>2} · {e.title}", e.mode)
            self.effect_combo.setItemData(self.effect_combo.count() - 1, e.description, Qt.ItemDataRole.ToolTipRole)
        self.effect_combo.currentIndexChanged.connect(self._effect_changed)
        self.effect_desc = QLabel()
        self.effect_desc.setWordWrap(True)
        self.effect_desc.setStyleSheet("font-weight:bold")
        self.effect_caps = QLabel()
        self.effect_caps.setWordWrap(True)

        form = QFormLayout()
        self.bright_sl, self.speed_sl = self._slider(), self._slider()
        self.dir_combo = QComboBox()
        self.color_btn = QPushButton("Выбрать цвет…")
        self.color_btn.clicked.connect(self._pick_light_color)
        self.colorful_chk = QCheckBox("Многоцветный (палитра эффекта вместо одного цвета)")
        self.colorful_chk.toggled.connect(lambda _v: self._effect_changed())
        form.addRow("Эффект", self.effect_combo)
        form.addRow("", self.effect_desc)
        form.addRow("", self.effect_caps)
        form.addRow("Яркость (0–5)", self.bright_sl[0])
        form.addRow("Скорость (0–5)", self.speed_sl[0])
        form.addRow("Направление", self.dir_combo)
        form.addRow("", self.colorful_chk)
        form.addRow("Цвет", self.color_btn)
        lay.addLayout(form)

        self.preset_btns = []
        presets = QHBoxLayout()
        for name, rgb in PRESETS:
            b = QPushButton()
            b.setToolTip(name)
            b.setFixedSize(34, 24)
            b.setStyleSheet(f"background:{css(rgb)}")
            b.clicked.connect(lambda _c=False, c=rgb: self._set_light_color(c))
            presets.addWidget(b)
            self.preset_btns.append(b)
        presets.addStretch()
        lay.addLayout(presets)

        arow = QHBoxLayout()
        apply_btn = QPushButton("Применить на клавиатуре")
        apply_btn.clicked.connect(self._apply_light)
        self.live_chk = QCheckBox("Применять сразу (задержка 300 мс)")
        arow.addWidget(apply_btn, 1)
        arow.addWidget(self.live_chk)
        lay.addLayout(arow)
        note = QLabel(fx.DISCLAIMER + " Для статичной подсветки с реакцией на нажатия выберите режим «3 · Одноточечный Выкл» "
                      "(клавиши светятся постоянно, нажатая кратковременно гаснет; в прошивке активен один режим 0–19 или 0x80). "
                      "Запись во Flash (commit) выполняется автоматически; порядок каналов RGB выведен — проверьте цвет глазами.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#b36b00")
        lay.addWidget(note)

        self.fx_presses: list[tuple[int, float]] = []
        self._fx_rng = random.Random()
        self.fx_timer = QTimer(self, interval=33)
        self.fx_timer.timeout.connect(self._fx_tick)
        self._live_timer = QTimer(self, singleShot=True, interval=300)
        self._live_timer.timeout.connect(self._live_apply_light)
        self.effect_combo.currentIndexChanged.connect(self._schedule_live_light)
        self.bright_sl[1].valueChanged.connect(self._schedule_live_light)
        self.speed_sl[1].valueChanged.connect(self._schedule_live_light)
        self.dir_combo.currentIndexChanged.connect(self._schedule_live_light)
        self.colorful_chk.toggled.connect(self._schedule_live_light)
        return w

    # ---------- эффекты: предпросмотр и доступные настройки ----------
    def _effect(self) -> fx.Effect:
        return fx.BY_MODE[self.effect_combo.currentData()]

    def _effect_changed(self, *_args) -> None:
        e = self._effect()
        self.effect_desc.setText(e.description)
        caps = [n for n, on in (("яркость", e.has_brightness), ("скорость", e.has_speed),
                                ("направление", e.has_direction), ("цвет", e.has_color),
                                ("многоцветный режим", e.has_colorful)) if on]
        self.effect_caps.setText("Настройки этого режима: " + (", ".join(caps) if caps else "нет")
                                 + (" · реагирует на нажатия клавиш" if e.reactive else ""))
        self.bright_sl[0].setEnabled(e.has_brightness)
        self.speed_sl[0].setEnabled(e.has_speed)
        keep = self.dir_combo.currentIndex()
        self.dir_combo.blockSignals(True)
        self.dir_combo.clear()
        if e.has_direction:
            self.dir_combo.addItems(DIR_LABELS[e.direction_count])
            self.dir_combo.setCurrentIndex(min(max(keep, 0), e.direction_count - 1))
        else:
            self.dir_combo.addItem("— не поддерживается этим режимом —")
        self.dir_combo.setEnabled(e.has_direction)
        self.dir_combo.blockSignals(False)
        self.colorful_chk.setEnabled(e.has_colorful)
        use_color = e.has_color and not (e.has_colorful and self.colorful_chk.isChecked())
        self.color_btn.setEnabled(use_color)
        for b in self.preset_btns:
            b.setEnabled(use_color)

    def _fx_colorful(self) -> bool:
        e = self._effect()
        return self.colorful_chk.isChecked() if e.has_colorful else not e.has_color

    def _tab_changed(self, index: int) -> None:
        if self.tabs.widget(index) is self.light_tab:
            self.fx_timer.start()
        else:
            self.fx_timer.stop()
        if getattr(self, "macro_rec_btn", None) and self.macro_rec_btn.isChecked():
            self.macro_rec_btn.setChecked(False)

    def _fx_press(self, light_index: int, _erase: bool) -> None:
        now = time.monotonic()
        if self.fx_presses and self.fx_presses[-1][0] == light_index and now - self.fx_presses[-1][1] < 0.25:
            return
        self.fx_presses.append((light_index, now))

    def _fx_tick(self, t: Optional[float] = None) -> None:
        t = time.monotonic() if t is None else t
        e = self._effect()
        self.fx_presses = [(i, t0) for i, t0 in self.fx_presses if t - t0 < 6.0]
        if e.reactive and not any(t - t0 < 1.5 for _, t0 in self.fx_presses) and self.layout_.keys:
            self.fx_presses.append((self._fx_rng.choice(self.layout_.keys).light_index, t))   # демо-нажатие
        frame = fx.render(e.mode, t, self.layout_.keys, brightness=self.bright_sl[1].value(),
                          speed=self.speed_sl[1].value(), direction=max(0, self.dir_combo.currentIndex()),
                          color=self.light_color, colorful=self._fx_colorful(), presses=self.fx_presses)
        self.fx_view.colors = {i: (c if sum(c) > 24 else (26, 26, 30)) for i, c in frame.items()}
        self.fx_view.update()

    @staticmethod
    def _slider() -> tuple[QWidget, QSlider]:
        sl = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=5, tickInterval=1)
        sl.setTickPosition(QSlider.TickPosition.TicksBelow)
        lbl = QLabel("0")
        sl.valueChanged.connect(lambda v: lbl.setText(str(v)))
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(sl)
        h.addWidget(lbl)
        return box, sl

    def _tab_userlight(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.kview = KeyboardView(self.layout_)
        self.kview.painted.connect(self._paint_key)
        lay.addWidget(self.kview, 1)
        row = QHBoxLayout()
        self.paint_btn = QPushButton("Цвет кисти…")
        self.paint_btn.clicked.connect(self._pick_paint_color)
        self._style_btn(self.paint_btn, self.paint_color)
        fill, clear = QPushButton("Залить все"), QPushButton("Очистить")
        send, save, load = QPushButton("Отправить на клавиатуру"), QPushButton("Сохранить в БД"), QPushButton("Загрузить из БД")
        self.btn_read_ul = QPushButton("Считать с клавиатуры (0xF5)")
        fill.clicked.connect(self._fill_all)
        clear.clicked.connect(self._clear_all)
        send.clicked.connect(self._send_userlight)
        save.clicked.connect(self._save_userlight_db)
        load.clicked.connect(self._load_userlight)
        self.btn_read_ul.clicked.connect(self._read_userlight)
        for b in (self.paint_btn, fill, clear, send, self.btn_read_ul, save, load):
            row.addWidget(b)
        lay.addLayout(row)
        brow = QHBoxLayout()
        self.ul_bright = QSpinBox(minimum=0, maximum=5, value=5)
        brow.addWidget(QLabel("Яркость режима (0–5):"))
        brow.addWidget(self.ul_bright)
        brow.addStretch()
        lay.addLayout(brow)
        lay.addWidget(QLabel("Левая кнопка мыши — красить (можно вести с зажатой), правая — стереть. "
                             "Отправка: цвета (0x23), затем переключение в режим 0x80. Работает по USB и по 2.4G."))
        return w

    def _tab_keys(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self.layer_combo = QComboBox()
        self.layer_combo.addItems(["Слой Normal (0x11)", "Слой FN (0x27)"])
        self.layer_combo.currentIndexChanged.connect(lambda _i: self._refresh_keys())
        self.fn_entry_combo = QComboBox()
        self.fn_entry_combo.addItems(["Fn = 05 03 (как тип 1 в оригинале)", "Fn = пусто"])
        top.addWidget(self.layer_combo)
        top.addWidget(QLabel("Клавиша Fn в слое Normal:"))
        top.addWidget(self.fn_entry_combo)
        top.addStretch()
        lay.addLayout(top)

        self.keys_view = KeyboardView(self.layout_, drag_paint=False)
        self.keys_view.painted.connect(self._select_key)
        lay.addWidget(self.keys_view, 1)

        self.sel_lbl = QLabel("Выберите клавишу кликом")
        self.sel_lbl.setStyleSheet("font-weight:bold")
        lay.addWidget(self.sel_lbl)

        row = QHBoxLayout()
        self.act_combo = QComboBox()
        self.act_combo.addItems(["Клавиша / сочетание", "Мультимедиа", "Мышь", "Системные / браузер",
                                 "Отключить", "Как по умолчанию", "Макрос",
                                 "Мульти-клавиша (до 3)", "Шорткат Windows"])
        self.act_combo.currentIndexChanged.connect(self._act_changed)
        self.key_cat_combo = QComboBox()
        self.key_cat_combo.addItem("Все категории", None)
        for cat_name, _items in KEY_CATEGORIES:
            self.key_cat_combo.addItem(cat_name, cat_name)
        self.key_cat_combo.currentIndexChanged.connect(self._rebuild_hid_combo)
        self.hid_combo = QComboBox()
        self._rebuild_hid_combo()
        self.media_combo = QComboBox()
        for name, usage in MEDIA.items():
            self.media_combo.addItem(name, usage)
        self.mouse_combo = QComboBox()
        for name, kind in MOUSE.items():
            self.mouse_combo.addItem(name, kind)
        self.sys_combo = QComboBox()
        for name, usage in SYSTEM_KEYS.items():
            self.sys_combo.addItem(name, usage)
        self.macro_assign_combo = QComboBox()
        self.macro_mode_combo = QComboBox()
        for mid, mlabel in MACRO_MODES:
            self.macro_mode_combo.addItem(mlabel, mid)
        self.macro_mode_combo.currentIndexChanged.connect(self._macro_mode_changed)
        self.macro_repeat_spin = QSpinBox(minimum=1, maximum=255, value=1, prefix="×")
        self._macro_mode_changed()
        self._refresh_macro_assign_combo()
        self.mk_combos = [QComboBox() for _ in range(3)]
        self._populate_multikey_combos()
        self.win_sc_combo = QComboBox()
        for label, mods, hid_code in WINDOWS_SHORTCUTS:
            self.win_sc_combo.addItem(label, (mods, hid_code))
        self.mod_chks = [QCheckBox(n) for n in ("Ctrl", "Shift", "Alt", "Win")]
        for x in (self.act_combo, self.key_cat_combo, self.hid_combo, self.media_combo,
                  self.mouse_combo, self.sys_combo, self.macro_assign_combo,
                  self.macro_mode_combo, self.macro_repeat_spin, *self.mk_combos,
                  self.win_sc_combo, *self.mod_chks):
            row.addWidget(x)
        lay.addLayout(row)
        self._act_changed()

        btns = QHBoxLayout()
        set_btn, reset_btn = QPushButton("Назначить клавише"), QPushButton("Сбросить все назначения слоя")
        up_btn = QPushButton("Загрузить слой в клавиатуру")
        set_btn.clicked.connect(self._assign_key)
        reset_btn.clicked.connect(self._reset_layer)
        up_btn.clicked.connect(self._upload_keymap)
        for b in (set_btn, reset_btn, up_btn):
            btns.addWidget(b)
        lay.addLayout(btns)
        warn = QLabel("Загрузка ЗАМЕНЯЕТ таблицу слоя целиком (протокол оригинала): для слоя Normal отправляются все "
                      "клавиши (заводские + ваши изменения). Для слоя FN заводские значения неизвестны — клавиши без "
                      "назначения станут пустыми. Для клавиш с макросами выберите макрос и режим выше (таблица "
                      "макросов на вкладке «Макросы» загрузится автоматически). Подсвечены изменённые клавиши.")
        warn.setWordWrap(True)
        warn.setStyleSheet("color:#b36b00")
        lay.addWidget(warn)
        self._refresh_keys()
        return w

    def _tab_macros(self) -> QWidget:
        w = QWidget()
        root = QHBoxLayout(w)

        left = QVBoxLayout()
        left.addWidget(QLabel("Макросы (до 100 слотов)"))
        self.macro_list = QListWidget()
        self.macro_list.setMaximumWidth(260)
        self.macro_list.currentRowChanged.connect(self._macro_selected)
        left.addWidget(self.macro_list, 1)

        m_btns1 = QHBoxLayout()
        for text, fn in (("Создать", self._new_macro), ("Переименовать", self._rename_macro),
                         ("Удалить", self._delete_macro)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            m_btns1.addWidget(b)
        left.addLayout(m_btns1)

        m_btns2 = QHBoxLayout()
        for text, fn in (("Импорт XML…", self._import_macro_xml), ("Экспорт XML…", self._export_macro_xml)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            m_btns2.addWidget(b)
        left.addLayout(m_btns2)

        right = QVBoxLayout()
        rec_bar = QHBoxLayout()
        self.macro_rec_btn = QPushButton("⏺ Начать запись")
        self.macro_rec_btn.setCheckable(True)
        self.macro_rec_btn.toggled.connect(self._toggle_macro_record)
        self.macro_delay_fixed_chk = QCheckBox("Фиксированная задержка")
        self.macro_delay_spin = QSpinBox(minimum=MACRO_MIN_DELAY_MS, maximum=65535, value=50, suffix=" мс")
        rec_bar.addWidget(self.macro_rec_btn)
        rec_bar.addWidget(self.macro_delay_fixed_chk)
        rec_bar.addWidget(self.macro_delay_spin)
        rec_bar.addStretch()
        right.addLayout(rec_bar)

        self.macro_rec_box = _MacroRecorderBox()
        self.macro_rec_box.captured.connect(self._on_macro_captured)
        right.addWidget(self.macro_rec_box)

        self.macro_table = QTableWidget(0, 4)
        self.macro_table.setHorizontalHeaderLabels(["#", "Действие", "Клавиша / Кнопка", "Задержка, мс"])
        self.macro_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.macro_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.macro_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.macro_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        right.addWidget(self.macro_table, 1)

        add_bar = QHBoxLayout()
        self.macro_step_kind_combo = QComboBox()
        self.macro_step_kind_combo.addItem("Нажать + отпустить", "key_pair")
        self.macro_step_kind_combo.addItem("Нажатие клавиши (Down)", MACRO_ACT_KEY_DOWN)
        self.macro_step_kind_combo.addItem("Отпускание клавиши (Up)", MACRO_ACT_KEY_UP)
        self.macro_step_kind_combo.addItem("Клик мыши (пара)", "mouse_pair")
        self.macro_step_kind_combo.addItem("Мышь нажатие (Down)", MACRO_ACT_MOUSE_DOWN)
        self.macro_step_kind_combo.addItem("Мышь отпускание (Up)", MACRO_ACT_MOUSE_UP)
        self.macro_step_kind_combo.currentIndexChanged.connect(self._macro_step_kind_changed)

        self.macro_step_cat_combo = QComboBox()
        self.macro_step_cat_combo.addItem("Все категории", None)
        for cat_name, _items in KEY_CATEGORIES:
            self.macro_step_cat_combo.addItem(cat_name, cat_name)
        self.macro_step_cat_combo.currentIndexChanged.connect(self._rebuild_macro_step_keys)

        self.macro_step_key_combo = QComboBox()
        self._rebuild_macro_step_keys()
        self.macro_step_mouse_combo = QComboBox()
        for code, name in MACRO_MOUSE_NAMES.items():
            self.macro_step_mouse_combo.addItem(name, code)
        self.macro_step_delay_spin = QSpinBox(minimum=MACRO_MIN_DELAY_MS, maximum=65535, value=50, suffix=" мс")
        add_btn = QPushButton("Добавить шаг")
        add_btn.clicked.connect(self._add_macro_step)
        for x in (self.macro_step_kind_combo, self.macro_step_cat_combo, self.macro_step_key_combo,
                  self.macro_step_mouse_combo, self.macro_step_delay_spin, add_btn):
            add_bar.addWidget(x)
        right.addLayout(add_bar)
        self._macro_step_kind_changed()

        edit_bar = QHBoxLayout()
        for text, fn in (("Вверх", lambda: self._move_macro_step(-1)),
                         ("Вниз", lambda: self._move_macro_step(1)),
                         ("Задержка…", self._edit_macro_delay),
                         ("Удалить шаг", self._delete_macro_step),
                         ("Очистить шаги", self._clear_macro_steps)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            edit_bar.addWidget(b)
        edit_bar.addStretch()
        self.macro_upload_btn = QPushButton("Загрузить макросы в клавиатуру")
        self.macro_upload_btn.clicked.connect(self._upload_macros)
        edit_bar.addWidget(self.macro_upload_btn)
        right.addLayout(edit_bar)

        self.macro_mem_lbl = QLabel()
        self.macro_mem_lbl.setWordWrap(True)
        right.addWidget(self.macro_mem_lbl)

        root.addLayout(left)
        root.addLayout(right, 1)
        self._refresh_macro_list()
        return w

    def _tab_system(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        box = QGroupBox("Настройки клавиатуры (пакет 0x17)")
        form = QFormLayout(box)
        self.win_chk = QCheckBox("Заблокировать клавишу Win")
        self.altf4_chk = QCheckBox("Заблокировать Alt+F4")
        self.alttab_chk = QCheckBox("Заблокировать Alt+Tab")
        self.fn_combo = QComboBox()
        self.fn_combo.addItems(["Momentary (пока зажата)", "Toggle (переключатель)"])
        self.sleep_combo = QComboBox()
        self.sleep_combo.addItems(["Без сна", "1 минута", "5 минут", "30 минут"])
        self.resp_combo = QComboBox()
        self.resp_combo.addItems([f"Уровень {i}" for i in range(1, 6)])
        self.resp_combo.currentIndexChanged.connect(self._update_respond_hint)
        self.resp_hint_lbl = QLabel()
        self.resp_hint_lbl.setWordWrap(True)
        self.resp_hint_lbl.setStyleSheet("color:#555;font-size:11px")
        for x in (self.win_chk, self.altf4_chk, self.alttab_chk):
            form.addRow(x)
        form.addRow("Режим Fn", self.fn_combo)
        form.addRow("Время засыпания", self.sleep_combo)
        form.addRow("Время отклика клавиш", self.resp_combo)
        form.addRow("", self.resp_hint_lbl)
        self._update_respond_hint()
        apply_btn = QPushButton("Применить настройки")
        apply_btn.clicked.connect(self._apply_settings)
        form.addRow(apply_btn)
        lay.addWidget(box)
        note = QLabel("Формат пакета подтверждён по коду оригинала. Выведено из кода интерфейса и не проверено на железе: "
                      "уровни отклика 1–5 передаются как 0–4, значение Fn Momentary/Toggle как 0/1.")
        note.setWordWrap(True)
        lay.addWidget(note)

        tbox = QGroupBox("Время на клавиатуре (пакет 0x28)")
        tl = QHBoxLayout(tbox)
        self.slot_spin = QSpinBox(minimum=1, maximum=9, value=1)
        sync = QPushButton("Синхронизировать с часами ПК")
        sync.clicked.connect(self._sync_time)
        tl.addWidget(QLabel("Байт [1] (в оригинале — выбор списка +1):"))
        tl.addWidget(self.slot_spin)
        tl.addWidget(sync)
        tl.addStretch()
        lay.addWidget(tbox)
        lay.addStretch()
        return w

    def _tab_screen(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.screen_note = QLabel()
        self.screen_note.setWordWrap(True)
        self.screen_note.setStyleSheet("color:#b36b00")
        lay.addWidget(self.screen_note)
        self.preview = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self.preview.setFixedSize(SCREEN_W * 2, SCREEN_H * 2)
        self.preview.setStyleSheet("background:#000")
        lay.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        row = QHBoxLayout()
        open_btn, self.export_btn = QPushButton("Открыть изображение / GIF…"), QPushButton("Экспорт .bin (RGB565)")
        self.frame_spin = QSpinBox(minimum=1, maximum=1)
        self.frame_spin.valueChanged.connect(self._show_frame)
        self.gif_play_btn = QPushButton("▶ Воспроизвести")
        self.gif_play_btn.setEnabled(False)
        self.gif_play_btn.clicked.connect(self._toggle_gif_play)
        self._gif_timer = QTimer(self, singleShot=True)
        self._gif_timer.timeout.connect(self._gif_next_frame)
        self.fit_combo = QComboBox()
        self.fit_combo.addItem("Растянуть", "stretch")
        self.fit_combo.addItem("Вписать (поля)", "contain")
        self.fit_combo.addItem("Заполнить (обрезка)", "cover")
        self.fit_combo.currentIndexChanged.connect(self._reconvert_screen)
        open_btn.clicked.connect(self._open_image)
        self.export_btn.clicked.connect(self._export_frames)
        self.upload_btn = QPushButton("Загрузить в клавиатуру")
        self.upload_btn.setEnabled(False)
        self.upload_btn.clicked.connect(self._upload_screen)
        self.cancel_btn = QPushButton("Отмена")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(lambda: setattr(self, "_cancel", True))
        for x in (open_btn, QLabel("Кадр"), self.frame_spin, self.gif_play_btn, self.fit_combo,
                  self.export_btn, self.upload_btn, self.cancel_btn):
            row.addWidget(x)
        lay.addLayout(row)
        self.progress_bar = QProgressBar(minimum=0, maximum=100)
        lay.addWidget(self.progress_bar)
        self.frames_lbl = QLabel("Файл не выбран")
        lay.addWidget(self.frames_lbl)

        caps_box = QGroupBox("Что реально поддерживает экран контроллера AK980")
        caps_lay = QVBoxLayout(caps_box)
        caps_info = QLabel(
            "• <b>Формат и размер:</b> цветной TFT 240×135 пикселей, 16-бит RGB565 little-endian "
            "(64 800 байт на кадр).<br>"
            "• <b>Статичная картинка и GIF/WebP/APNG:</b> в памяти клавиатуры есть <b>1 слот</b> во Flash-памяти; "
            "поддерживается от <b>1 до 140 кадров</b>, длительность каждого кадра задаётся с шагом <b>2 мс</b> "
            "(от 2 до 510 мс).<br>"
            "• <b>Подключение:</b> загрузка работает <b>только по USB-кабелю</b> через отдельный HID-интерфейс "
            "(порции по 4096 байт, команда <code>04 72</code> + <code>commit 04 02</code>). В режиме 2.4G "
            "загрузка заблокирована производителем.<br>"
            "• <b>Часы и статус:</b> дата/время передаются отдельной командой <code>04 28</code> (вкладка «Система»), "
            "а отображение циферблата, заряда батареи и индикаторов переключается меню самой клавиатуры.<br>"
            "• <b>Чего контроллер НЕ поддерживает:</b> потокового («живого») вывода экрана/видео/монитора нагрузки ПК, "
            "частичной перерисовки области и чтения загруженной картинки обратно на ПК — каждая загрузка целиком "
            "перезаписывает слот во Flash."
        )
        caps_info.setWordWrap(True)
        caps_lay.addWidget(caps_info)
        lay.addWidget(caps_box)
        lay.addStretch()
        return w

    def _tab_raw(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()
        self.raw_op = QLineEdit("18")
        self.raw_payload = QLineEdit()
        self.raw_payload.setPlaceholderText("hex, например: 01 00 00 00 00 00 00 01")
        self.raw_no_prefix = QCheckBox("USB: без префикса 04 (все 64 байта pData с байта 0)")
        self.raw_trailer = QCheckBox("Добавить трейлер AA 55 в байты 62–63")
        self.raw_wait = QCheckBox("Читать ответ и проверять ACK")
        self.raw_wait.setChecked(True)
        send = QPushButton("Отправить")
        send.clicked.connect(self._send_raw)
        self.raw_op_lbl = QLabel("Opcode (hex)")
        self.raw_payload_lbl = QLabel("Payload (hex, до 62 байт)")
        form.addRow(self.raw_op_lbl, self.raw_op)
        form.addRow(self.raw_payload_lbl, self.raw_payload)
        lay.addLayout(form)
        self.raw_no_prefix.toggled.connect(self._update_raw_hints)
        lay.addWidget(self.raw_no_prefix)
        lay.addWidget(self.raw_trailer)
        lay.addWidget(self.raw_wait)
        lay.addWidget(send)
        lay.addWidget(QLabel("USB: 00 04 <opcode> <payload> (payload с байта 2 pData; handshake — 18 без payload). "
                             "2.4G: 00 <opcode> <payload с байта 2: длина, sub, данные…> + контрольная сумма "
                             "(пинг — opcode 02, payload 00 00). Ответ — в журнале."))
        lay.addStretch()
        return w

    @staticmethod
    def _style_btn(btn: QPushButton, c: RGB) -> None:
        lum = 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]
        btn.setStyleSheet(f"background:{css(c)};color:{'black' if lum > 140 else 'white'}")

    # ---------- подключение ----------
    def _filtered(self) -> list[DeviceInfo]:
        key = self.mode_combo.currentData()
        return [d for d in self.devices if key is None or d.mode.key == key]

    def _candidates(self) -> list[DeviceInfo]:
        return usable(self._filtered(), self.all_chk.isChecked())

    def _diagnostics(self) -> None:
        """Выводит в журнал все HID-коллекции известных VID/PID с их возможностями (для отладки подключения)."""
        try:
            infos = enumerate_devices()
        except ProtocolError as exc:
            self._append_log(f"ERR {exc}")
            return
        self._append_log(f"--- Диагностика HID: найдено коллекций {len(infos)} ---")
        self._append_log("Оригинальный драйвер (DeviceDriver.exe) запущен: "
                         + ("ДА — закройте его, он может мешать" if original_driver_running() else "нет"))
        for i in infos:
            self._append_log(i.label())
        if not infos:
            self._append_log("Устройства 0C45:8009 / 0C45:FEFE / 05AC:024F не найдены")

    def refresh_devices(self, initial: bool = False) -> None:
        try:
            all_devs = enumerate_devices()
        except ProtocolError as exc:
            self.devices = []
            self._append_log(f"ERR {exc}")
            self.dev_combo.clear()
            self.dev_combo.addItems(["(устройства не найдены)"])
            self._update_state()
            return
        self._apply_device_list(all_devs)

    def _mode_changed(self, _index: int = 0) -> None:
        self.refresh_devices()
        self._sync_dry_mode()
        if not self.connected and not self.transport.dry_run and self.auto_chk.isChecked():
            cands = self._candidates()
            if cands:
                self._want_reconnect = True
                self._reconnect_attempts = 0
                self._next_reconnect_at = 0.0
                self.connect_devices(cands, interactive=False)

    def _connect_selected(self) -> None:
        idx = self.dev_combo.currentIndex()
        if 0 <= idx < len(self.devices):
            self.connect_devices([self.devices[idx]], interactive=True)

    def _poll(self) -> None:
        if self._poll_busy or self._closing:
            return
        self._poll_busy = True
        known_snapshot = set(self._known)

        def scan():
            fast = enumerate_devices(caps_reader=None)
            current = {d.path for d in fast}
            full = enumerate_devices() if current != known_snapshot else None
            return current, full

        task = _Task(scan)
        self._tasks.add(task)

        def done(result, err) -> None:
            self._tasks.discard(task)
            self._poll_busy = False
            if self._closing or err is not None or result is None:
                return
            current, full = result
            arrived = current - self._known
            if full is not None:
                self._apply_device_list(full)
            if self.connected and self.info and self.info.path not in current:
                self._append_log("Устройство отключено")
                want = self.auto_chk.isChecked() and not self.transport.dry_run
                self._drop_device()
                if want:
                    self._want_reconnect = True
                    self._reconnect_attempts = 0
                    self._next_reconnect_at = time.monotonic() + 2.0
            elif not self.connected and not self._busy and not self.transport.dry_run and self.auto_chk.isChecked():
                if arrived:
                    self._want_reconnect = True
                    self._reconnect_attempts = 0
                    self._next_reconnect_at = 0.0
                if self._want_reconnect and time.monotonic() >= self._next_reconnect_at:
                    cands = self._candidates()
                    if cands:
                        self.connect_devices(cands, interactive=False)

        task.signals.done.connect(done, Qt.ConnectionType.QueuedConnection)
        self._poll_pool.start(task)

    def _apply_device_list(self, all_devs: list[DeviceInfo]) -> None:
        self._known = {d.path for d in all_devs}
        self.devices = all_devs
        shown = self._filtered()
        self.devices = shown
        prev_path = self.dev_combo.currentData() if self.dev_combo.count() else None
        self.dev_combo.clear()
        for d in shown:
            self.dev_combo.addItem(d.label(), d.path)
        if not shown:
            self.dev_combo.addItem("(устройства не найдены)", None)
        elif prev_path is not None:
            idx = self.dev_combo.findData(prev_path)
            if idx >= 0:
                self.dev_combo.setCurrentIndex(idx)
        self._update_state()

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and bytes(eventType) == b"windows_generic_MSG" and not self._closing:
            try:
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0219 and msg.wParam in (0x0007, 0x8000, 0x8004):
                    self._hotplug_timer.start()
            except Exception:  # noqa: BLE001
                pass
        return super().nativeEvent(eventType, message)

    def connect_devices(self, infos: list[DeviceInfo], interactive: bool = True) -> None:
        if self._busy or not infos:
            return
        self._busy = True
        self._update_state()

        def work():
            info, kind = connect(self.transport, infos)
            return self.transport.device, info, kind

        task = _Task(work)
        self._tasks.add(task)

        def done(result, err) -> None:
            self._tasks.discard(task)
            if self._closing:
                if result is not None and result[0] is not None:
                    try:
                        result[0].close()
                    except Exception:  # noqa: BLE001
                        pass
                return
            self._busy = False
            if err is not None:
                msg = str(err)
                if interactive or msg != self._last_autoconnect_err:
                    self._append_log(f"ERR подключение: {msg}")
                if interactive:
                    self._last_autoconnect_err = ""
                    hint = HINT_ORIGINAL if original_driver_running() else ""
                    QMessageBox.warning(self, "Не удалось подключиться", msg + hint)
                elif self._want_reconnect and self.auto_chk.isChecked():
                    self._last_autoconnect_err = msg
                    self._reconnect_attempts += 1
                    delay = 2.0 if self._reconnect_attempts == 1 else 4.0 if self._reconnect_attempts == 2 else 5.0
                    self._next_reconnect_at = time.monotonic() + delay
            else:
                dev, info, kind = result
                self.dev, self.info, self.link_kind = dev, info, kind
                self._want_reconnect = False
                self._reconnect_attempts = 0
                self._last_autoconnect_err = ""
                self._append_log(f"Подключено: {info.label()} · протокол: "
                                 f"{'2.4G (кадры 33 Б)' if self.link_kind == 'raw' else 'USB (feature 65 Б)'}")
            self._update_state()

        task.signals.done.connect(done, Qt.ConnectionType.QueuedConnection)
        self._dev_pool.start(task)

    def _drop_device(self) -> None:
        self._screen_target = None
        dev, self.dev, self.info, self.transport.device = self.dev, None, None, None
        if dev is not None:
            try:
                dev.close()
            except Exception:  # noqa: BLE001
                pass
        self._update_state()

    def disconnect(self) -> None:
        self._want_reconnect = False
        self._reconnect_attempts = 0
        if self.connected:
            try:
                self.kb.exit_session()      # USB: 0x04 0xF0 — завершение сеанса, как в оригинале
            except ProtocolError:
                pass
        self._drop_device()

    def _handshake(self) -> None:
        if self._ready():
            self.run_device_cmd(self.kb.handshake, what="Handshake")

    def _sync_dry_mode(self) -> None:
        if not self.connected:
            self.transport.mode = "raw" if self.mode_combo.currentData() == "2.4g" else "feature"

    def _set_auto_connect(self, on: bool) -> None:
        if not on:
            self._want_reconnect = False
            self._reconnect_attempts = 0
            self._last_autoconnect_err = ""
        elif not self.connected and not self.transport.dry_run:
            self._want_reconnect = True
            self._reconnect_attempts = 0
            self._next_reconnect_at = 0.0

    def _set_tray(self, on: bool) -> None:
        if self.tray_icon is not None:
            self.tray_icon.setVisible(on)

    def _set_dry(self, on: bool) -> None:
        self.transport.dry_run = on
        self._sync_dry_mode()
        self._update_state()

    def _update_raw_hints(self, *_args) -> None:
        if not hasattr(self, "raw_payload_lbl"):
            return
        raw_mode = self.transport.mode == "raw"
        self.raw_no_prefix.setEnabled(not raw_mode)
        self.raw_trailer.setEnabled(not raw_mode)
        if raw_mode:
            self.raw_op_lbl.setText("Opcode (hex)")
            self.raw_payload_lbl.setText("Payload (hex, до 30 байт)")
        elif self.raw_no_prefix.isChecked():
            self.raw_op_lbl.setText("Байт 0 pData (hex)")
            self.raw_payload_lbl.setText("Payload с байта 1 (hex, до 63 байт)")
        else:
            self.raw_op_lbl.setText("Opcode (hex)")
            self.raw_payload_lbl.setText("Payload (hex, до 62 байт)")

    def _update_state(self) -> None:
        if self.connected:
            self.state_lbl.setText(f"● Подключено ({'2.4G, кадры 33 Б' if self.link_kind == 'raw' else 'USB, feature 65 Б'}): "
                                   f"{self.info.label()}")
            self.state_lbl.setStyleSheet("font-size:15px;font-weight:bold;color:#1a7f37")
        elif self.transport.dry_run:
            self.state_lbl.setText("● Режим без устройства (пакеты только в журнале)")
            self.state_lbl.setStyleSheet("font-size:15px;font-weight:bold;color:#b36b00")
        else:
            self.state_lbl.setText("● Не подключено")
            self.state_lbl.setStyleSheet("font-size:15px;font-weight:bold;color:#b42318")
        has = bool(self.devices)
        self.btn_connect.setEnabled(has and not self.connected and not self._busy)
        self.btn_auto.setEnabled(has and not self.connected and not self._busy)
        self.btn_disc.setEnabled(self.connected and not self._busy)
        wireless = self.connected and self.link_kind == "raw"
        self.btn_read_ul.setEnabled(not wireless and (self.connected or self.transport.dry_run))
        self.screen_note.setText(
            "Загрузка экрана по 2.4G заблокирована (как в оригинале): подключите клавиатуру USB-кабелем." if wireless else
            "Загрузка идёт по USB-кабелю отдельным HID-интерфейсом (порции по 4096 байт). Формат восстановлен из кода "
            "оригинала, но на живой клавиатуре не проверялся: не отключайте клавиатуру во время загрузки.")
        can_upload = bool(self.frames) and not self.uploading and not wireless and (self.connected or self.transport.dry_run)
        self.upload_btn.setEnabled(can_upload)
        self.cancel_btn.setEnabled(self.uploading)
        self._update_raw_hints()
        src = "запасная сетка 6×19 — загрузите rgb-keyboard.xml (Файл → Открыть раскладку)" if self.layout_.is_fallback \
            else self.layout_.source
        self.layout_lbl.setText(f"Раскладка: {src} · клавиш: {len(self.layout_.keys)} · светодиодов: {self.layout_.led_count}")

    # ---------- профили и глобальные настройки ----------
    def _refresh_profile_combo(self) -> None:
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for pid, name, _active in self.storage.list_profiles():
            self.profile_combo.addItem(name, pid)
        idx = self.profile_combo.findData(self.profile_id)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
        self.profile_combo.blockSignals(False)

    def _profile_changed(self, _index: int) -> None:
        pid = self.profile_combo.currentData()
        if pid is None or pid == self.profile_id:
            return
        self._save_ui_state()
        self.profile_id = int(pid)
        self.storage.set_active_profile(self.profile_id)
        self.overrides = {
            0: self.storage.load_keymap(0, self.profile_id),
            1: self.storage.load_keymap(1, self.profile_id),
        }
        self.sel_key = None
        self._load_saved_light()
        self._refresh_keys()

    def _new_profile(self) -> None:
        name, ok = QInputDialog.getText(self, "Новый профиль", "Название профиля:")
        if not ok or not name.strip():
            return
        self._save_ui_state()
        self.profile_id = self.storage.create_profile(name.strip())
        self._refresh_profile_combo()
        self.overrides = {0: {}, 1: {}}
        self.sel_key = None
        self._load_saved_light()
        self._refresh_keys()

    def _rename_profile(self) -> None:
        cur_name = self.profile_combo.currentText()
        name, ok = QInputDialog.getText(self, "Переименовать профиль", "Новое название:", text=cur_name)
        if not ok or not name.strip():
            return
        self.storage.rename_profile(self.profile_id, name.strip())
        self._refresh_profile_combo()

    def _delete_profile(self) -> None:
        try:
            next_id = self.storage.delete_profile(self.profile_id)
        except ValueError as exc:
            QMessageBox.information(self, "Профиль", str(exc))
            return
        self.profile_id = next_id
        self._refresh_profile_combo()
        self.overrides = {
            0: self.storage.load_keymap(0, self.profile_id),
            1: self.storage.load_keymap(1, self.profile_id),
        }
        self.sel_key = None
        self._load_saved_light()
        self._refresh_keys()

    def _export_profile(self) -> None:
        self._save_ui_state()
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт профиля", f"profile_{self.profile_id}.json", "JSON (*.json)")
        if not path:
            return
        data = self.storage.export_profile(self.profile_id)
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.status.showMessage("Профиль экспортирован", 3000)

    def _import_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт профиля", "", "JSON (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.storage.import_profile(data, self.profile_id)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Импорт профиля", f"Не удалось загрузить файл: {exc}")
            return
        self.overrides = {
            0: self.storage.load_keymap(0, self.profile_id),
            1: self.storage.load_keymap(1, self.profile_id),
        }
        self.sel_key = None
        self._load_saved_light()
        self._refresh_keys()
        self.status.showMessage("Профиль импортирован", 3000)

    def _load_app_config(self, dry_run: bool) -> None:
        app_cfg = self.storage.load_app_config()
        if not app_cfg:
            return
        self._loading_ui = True
        try:
            if "conn_mode" in app_cfg:
                idx = self.mode_combo.findData(app_cfg["conn_mode"] or None)
                if idx >= 0:
                    self.mode_combo.setCurrentIndex(idx)
            if "auto_connect" in app_cfg:
                self.auto_chk.setChecked(app_cfg["auto_connect"] == "1")
            if "try_all_hid" in app_cfg:
                self.all_chk.setChecked(app_cfg["try_all_hid"] == "1")
            if "wait_ack" in app_cfg:
                self.ack_chk.setChecked(app_cfg["wait_ack"] == "1")
                self.transport.wait_ack = self.ack_chk.isChecked()
            if "cmd_delay_ms" in app_cfg:
                val = max(CMD_DELAY_MS, min(500, self._safe_index(app_cfg["cmd_delay_ms"], 501)))
                self.delay_spin.setValue(val)
            if "minimize_to_tray" in app_cfg:
                self.tray_chk.setChecked(app_cfg["minimize_to_tray"] == "1")
            if "live_apply_light" in app_cfg:
                self.live_chk.setChecked(app_cfg["live_apply_light"] == "1")
            if "screen_fit" in app_cfg:
                fidx = self.fit_combo.findData(app_cfg["screen_fit"])
                if fidx >= 0:
                    self.fit_combo.setCurrentIndex(fidx)
            if self.layout_.is_fallback and app_cfg.get("last_layout_path"):
                p = Path(app_cfg["last_layout_path"])
                if p.is_file():
                    try:
                        self._apply_layout(parse_layout(p))
                    except LayoutError:
                        pass
            if not dry_run:
                self._sync_dry_mode()
        except (ValueError, TypeError):
            pass
        finally:
            self._loading_ui = False

    def _save_app_config(self) -> None:
        self.storage.save_app_config({
            "conn_mode": self.mode_combo.currentData() or "",
            "auto_connect": int(self.auto_chk.isChecked()),
            "try_all_hid": int(self.all_chk.isChecked()),
            "wait_ack": int(self.ack_chk.isChecked()),
            "cmd_delay_ms": self.delay_spin.value(),
            "minimize_to_tray": int(self.tray_chk.isChecked()),
            "live_apply_light": int(self.live_chk.isChecked()),
            "screen_fit": self.fit_combo.currentData() or "stretch",
            "last_layout_path": "" if self.layout_.is_fallback else self.layout_.source,
        })

    # ---------- встроенная подсветка ----------
    @staticmethod
    def _safe_index(value: object, count: int) -> int:
        try:
            idx = int(value)
        except (TypeError, ValueError):
            return 0
        return max(0, min(idx, max(0, count - 1)))

    def _load_saved_light(self) -> None:
        self._loading_ui = True
        try:
            s = self.storage.load_light(self.profile_id)
            idx = self.effect_combo.findData(s["mode"])
            self.effect_combo.setCurrentIndex(idx if idx >= 0 else self.effect_combo.findData(11))
            self.bright_sl[1].setValue(s["brightness"])
            self.speed_sl[1].setValue(s["speed"])
            self.colorful_chk.setChecked(s["colorful"])
            self._effect_changed()
            if self.dir_combo.isEnabled():
                self.dir_combo.setCurrentIndex(min(s["direction"], self.dir_combo.count() - 1))
            self._set_light_color(s["color"])
            self._load_userlight()
            self.ul_bright.setValue(self.storage.load_userlight_brightness(self.profile_id))
            cfg = self.storage.load_config(self.profile_id)
            self.alttab_chk.setChecked(cfg["disable_alttab"] == "1")
            self.altf4_chk.setChecked(cfg["disable_altf4"] == "1")
            self.win_chk.setChecked(cfg["disable_win"] == "1")
            self.fn_combo.setCurrentIndex(self._safe_index(cfg["fn_switch"], self.fn_combo.count()))
            self.sleep_combo.setCurrentIndex(self._safe_index(cfg["sleep_time"], self.sleep_combo.count()))
            self.resp_combo.setCurrentIndex(self._safe_index(cfg["key_respondtime"], self.resp_combo.count()))
            self._update_respond_hint()
            self.fn_entry_combo.setCurrentIndex(self._safe_index(cfg.get("fn_entry_mode", "0"), self.fn_entry_combo.count()))
        finally:
            self._loading_ui = False

    def _save_ui_state(self) -> None:
        mode = self.effect_combo.currentData()
        br, sp = self.bright_sl[1].value(), self.speed_sl[1].value()
        di = max(0, self.dir_combo.currentIndex()) if self.dir_combo.isEnabled() else 0
        self.storage.save_light(mode, br, sp, di, self.light_color, self.colorful_chk.isChecked(),
                                profile=self.profile_id)
        self.storage.save_userlight(self.kview.colors, profile=self.profile_id, brightness=self.ul_bright.value())
        self.storage.save_config({
            "disable_alttab": int(self.alttab_chk.isChecked()),
            "disable_altf4": int(self.altf4_chk.isChecked()),
            "disable_win": int(self.win_chk.isChecked()),
            "fn_switch": self.fn_combo.currentIndex(),
            "sleep_time": self.sleep_combo.currentIndex(),
            "key_respondtime": self.resp_combo.currentIndex(),
            "fn_entry_mode": self.fn_entry_combo.currentIndex(),
        }, profile=self.profile_id)
        self._save_app_config()

    def _set_light_color(self, c: RGB) -> None:
        self.light_color = c
        self._style_btn(self.color_btn, c)
        self._schedule_live_light()

    def _schedule_live_light(self, *_args) -> None:
        if (not self._loading_ui and hasattr(self, "live_chk") and self.live_chk.isChecked()
                and (self.connected or self.transport.dry_run) and not self.uploading):
            self._live_timer.start()

    def _live_apply_light(self) -> None:
        if (self.connected or self.transport.dry_run) and not self.uploading:
            self._apply_light()

    def _pick_light_color(self) -> None:
        c = QColorDialog.getColor(QColor(*self.light_color), self, "Цвет подсветки")
        if c.isValid():
            self._set_light_color((c.red(), c.green(), c.blue()))

    def _apply_light(self) -> None:
        if not self._ready():
            return
        mode, br, sp = self.effect_combo.currentData(), self.bright_sl[1].value(), self.speed_sl[1].value()
        di = max(0, self.dir_combo.currentIndex()) if self.dir_combo.isEnabled() else 0
        color = self.light_color
        saved_colorful = self.colorful_chk.isChecked()
        send_colorful = False if mode == 0 else self._fx_colorful()
        self.storage.save_light(mode, br, sp, di, color, saved_colorful, profile=self.profile_id)
        self.run_device_cmd(lambda: self.kb.set_light(mode, color, br, sp, di, send_colorful), what="Подсветка")

    # ---------- поклавишная подсветка ----------
    def _pick_paint_color(self) -> None:
        c = QColorDialog.getColor(QColor(*self.paint_color), self, "Цвет кисти")
        if c.isValid():
            self.paint_color = (c.red(), c.green(), c.blue())
            self._style_btn(self.paint_btn, self.paint_color)

    def _paint_key(self, light_index: int, erase: bool) -> None:
        if erase:
            self.kview.colors.pop(light_index, None)
        else:
            self.kview.colors[light_index] = self.paint_color
        self.kview.update()

    def _fill_all(self) -> None:
        self.kview.colors = {k.light_index: self.paint_color for k in self.layout_.keys}
        self.kview.update()

    def _clear_all(self) -> None:
        self.kview.colors = {}
        self.kview.update()

    def _save_userlight_db(self) -> None:
        self.storage.save_userlight(self.kview.colors, profile=self.profile_id, brightness=self.ul_bright.value())
        self.status.showMessage("Поклавишная подсветка сохранена в БД", 3000)

    def _load_userlight(self) -> None:
        self.kview.colors = self.storage.load_userlight(self.profile_id)
        self.ul_bright.setValue(self.storage.load_userlight_brightness(self.profile_id))
        self.kview.update()

    def _send_userlight(self) -> None:
        if not self._ready():
            return
        colors, br = dict(self.kview.colors), self.ul_bright.value()
        self.storage.save_userlight(colors, profile=self.profile_id, brightness=br)
        self.run_device_cmd(lambda: self.kb.set_userlight(colors, True, br), what="Поклавишная подсветка")

    def _read_userlight(self) -> None:
        if not self._ready():
            return
        self.run_device_cmd(self.kb.read_userlight, on_ok=self._userlight_loaded, what="Чтение подсветки")

    def _userlight_loaded(self, colors: dict[int, RGB]) -> None:
        self.kview.colors = colors
        self.kview.update()
        self.storage.save_userlight(colors, profile=self.profile_id, brightness=self.ul_bright.value())
        self.status.showMessage(f"Считано цветов клавиш: {len(colors)}", 4000)

    # ---------- клавиши ----------
    def _layer(self) -> int:
        return self.layer_combo.currentIndex()

    def _fn_entry(self) -> bytes:
        return ENTRY_FN if self.fn_entry_combo.currentIndex() == 0 else ENTRY_NONE

    def _populate_hid_combo(self, combo: QComboBox, cat: Optional[str]) -> None:
        cur_code = combo.currentData() if combo.count() else None
        combo.clear()
        seen: set[int] = set()
        for cat_name, items in KEY_CATEGORIES:
            if cat is not None and cat_name != cat:
                continue
            for name, code in items:
                seen.add(code)
                combo.addItem(f"{name}  (HID {code:02X})", code)
        if cat is None:
            for k in sorted(self.layout_.keys, key=lambda k: k.code):
                if k.code and k.code not in seen and k.code not in HID_KEY_NAMES and not is_fn_key(k):
                    seen.add(k.code)
                    combo.addItem(f"{k.name}  (HID {k.code:02X})", k.code)
        if cur_code is not None:
            idx = combo.findData(cur_code)
            if idx >= 0:
                combo.setCurrentIndex(idx)

    def _rebuild_hid_combo(self, *_args) -> None:
        cat = self.key_cat_combo.currentData() if hasattr(self, "key_cat_combo") else None
        self._populate_hid_combo(self.hid_combo, cat)

    def _populate_multikey_combos(self) -> None:
        if not hasattr(self, "mk_combos"):
            return
        for idx, combo in enumerate(self.mk_combos):
            cur = combo.currentData() if combo.count() else None
            combo.clear()
            if idx > 0:
                combo.addItem("— (нет)", 0)
            for cat_name, items in KEY_CATEGORIES:
                for name, code in items:
                    combo.addItem(f"{name} ({code:02X})", code)
            if cur is not None:
                found = combo.findData(cur)
                if found >= 0:
                    combo.setCurrentIndex(found)

    def _rebuild_macro_step_keys(self, *_args) -> None:
        cat = self.macro_step_cat_combo.currentData() if hasattr(self, "macro_step_cat_combo") else None
        self._populate_hid_combo(self.macro_step_key_combo, cat)

    def _macro_mode_changed(self, *_args) -> None:
        if hasattr(self, "macro_repeat_spin"):
            self.macro_repeat_spin.setVisible(self.act_combo.currentIndex() == 6
                                              and self.macro_mode_combo.currentData() == 1)

    def _refresh_macro_assign_combo(self) -> None:
        if not hasattr(self, "macro_assign_combo"):
            return
        cur = self.macro_assign_combo.currentData() if self.macro_assign_combo.count() else None
        self.macro_assign_combo.clear()
        for slot, (_mid, name, cnt) in enumerate(self.storage.list_macros()):
            self.macro_assign_combo.addItem(f"#{slot + 1} · {name} ({cnt})", slot)
        if cur is not None:
            idx = self.macro_assign_combo.findData(cur)
            if idx >= 0:
                self.macro_assign_combo.setCurrentIndex(idx)

    def _act_changed(self) -> None:
        i = self.act_combo.currentIndex()
        self.key_cat_combo.setVisible(i == 0)
        self.hid_combo.setVisible(i == 0)
        self.media_combo.setVisible(i == 1)
        self.mouse_combo.setVisible(i == 2)
        self.sys_combo.setVisible(i == 3)
        self.macro_assign_combo.setVisible(i == 6)
        self.macro_mode_combo.setVisible(i == 6)
        self._macro_mode_changed()
        for c in getattr(self, "mk_combos", ()):
            c.setVisible(i == 7)
        if hasattr(self, "win_sc_combo"):
            self.win_sc_combo.setVisible(i == 8)
        for c in self.mod_chks:
            c.setVisible(i == 0)

    def _select_key(self, light_index: int, _erase: bool) -> None:
        self.sel_key = next((k for k in self.layout_.keys if k.light_index == light_index), None)
        self._refresh_keys()
        if self.sel_key:
            cur = self.overrides[self._layer()].get(self.sel_key.key_index)
            self._sync_key_controls(cur)

    def _sync_key_controls(self, entry: Optional[bytes]) -> None:
        if entry is None:
            self.act_combo.setCurrentIndex(5)
            return
        if entry == ENTRY_NONE:
            self.act_combo.setCurrentIndex(4)
            return
        kind = entry[0]
        if kind == 2:
            self.act_combo.setCurrentIndex(0)
            for bit, chk in zip((MOD_CTRL, MOD_SHIFT, MOD_ALT, MOD_GUI), self.mod_chks):
                chk.setChecked(bool(entry[1] & bit))
            code = entry[2]
            if code == 0 and entry[1]:
                for bit, hid_code in ((MOD_CTRL, 0xE0), (MOD_SHIFT, 0xE1), (MOD_ALT, 0xE2), (MOD_GUI, 0xE3)):
                    if entry[1] & bit:
                        code = hid_code
                        break
            idx = self.hid_combo.findData(code)
            if idx < 0:
                self.key_cat_combo.setCurrentIndex(0)
                idx = self.hid_combo.findData(code)
            if idx >= 0:
                self.hid_combo.setCurrentIndex(idx)
        elif kind == 3:
            usage16 = entry[1] | (entry[2] << 8)
            midx = self.media_combo.findData(usage16)
            if midx >= 0:
                self.act_combo.setCurrentIndex(1)
                self.media_combo.setCurrentIndex(midx)
            else:
                sidx = self.sys_combo.findData(usage16)
                if sidx >= 0:
                    self.act_combo.setCurrentIndex(3)
                    self.sys_combo.setCurrentIndex(sidx)
        elif kind == 1:
            idx = self.mouse_combo.findData((entry[1], entry[2]))
            if idx >= 0:
                self.act_combo.setCurrentIndex(2)
                self.mouse_combo.setCurrentIndex(idx)
        elif kind == 6:
            self.act_combo.setCurrentIndex(6)
            sidx = self.macro_assign_combo.findData(entry[1])
            if sidx >= 0:
                self.macro_assign_combo.setCurrentIndex(sidx)
            midx = self.macro_mode_combo.findData(entry[2])
            if midx >= 0:
                self.macro_mode_combo.setCurrentIndex(midx)
            if entry[2] == 1 and entry[3] >= 1:
                self.macro_repeat_spin.setValue(entry[3])
        elif kind == 7:
            self.act_combo.setCurrentIndex(7)
            for combo, code in zip(self.mk_combos, entry[1:4]):
                idx = combo.findData(code)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                elif code == 0 and combo.count():
                    combo.setCurrentIndex(0)

    def _refresh_keys(self) -> None:
        layer, ov = self._layer(), self.overrides[self._layer()]
        self.keys_view.colors = {k.light_index: (230, 150, 40) for k in self.layout_.keys if k.key_index in ov}
        self.keys_view.selected_light_index = self.sel_key.light_index if self.sel_key else None
        if self.sel_key and self.sel_key.light_index not in self.keys_view.colors:
            self.keys_view.colors[self.sel_key.light_index] = (70, 130, 220)
        self.keys_view.update()
        if self.sel_key:
            k = self.sel_key
            cur = ov.get(k.key_index)
            names = [name for _mid, name, _cnt in self.storage.list_macros()]
            self.sel_lbl.setText(f"Клавиша {k.name} (index {k.key_index}): "
                                 f"{describe(cur, names) if cur else 'по умолчанию'}")
        else:
            self.sel_lbl.setText("Выберите клавишу кликом")

    def _assign_key(self) -> None:
        if not self.sel_key:
            return
        ov, idx, i = self.overrides[self._layer()], self.sel_key.key_index, self.act_combo.currentIndex()
        if i == 5:
            ov.pop(idx, None)
        else:
            if i == 0:
                mods = sum(bit for bit, c in zip((MOD_CTRL, MOD_SHIFT, MOD_ALT, MOD_GUI), self.mod_chks) if c.isChecked())
                ov[idx] = entry_key(self.hid_combo.currentData(), mods)
            elif i == 1:
                ov[idx] = entry_media(self.media_combo.currentData())
            elif i == 2:
                ov[idx] = entry_mouse(self.mouse_combo.currentData())
            elif i == 3:
                ov[idx] = entry_system(self.sys_combo.currentData())
            elif i == 6:
                slot = self.macro_assign_combo.currentData()
                if slot is None:
                    QMessageBox.information(self, "Макрос", "Сначала создайте макрос на вкладке «Макросы».")
                    return
                mode = int(self.macro_mode_combo.currentData() or 0)
                ov[idx] = entry_macro(int(slot), mode, self.macro_repeat_spin.value())
            elif i == 7:
                ov[idx] = entry_multikey([int(c.currentData() or 0) for c in self.mk_combos])
            elif i == 8:
                mods, hid_code = self.win_sc_combo.currentData()
                ov[idx] = entry_key(hid_code, mods)
            else:
                ov[idx] = ENTRY_NONE
        self.storage.save_keymap(self._layer(), ov, profile=self.profile_id)
        self._refresh_keys()

    def _reset_layer(self) -> None:
        self.overrides[self._layer()].clear()
        self.storage.save_keymap(self._layer(), {}, profile=self.profile_id)
        self._refresh_keys()

    def _upload_keymap(self) -> None:
        if not self._ready():
            return
        layer = self._layer()
        table = build_table(self.layout_, self.overrides[layer], layer, self._fn_entry())
        has_macros = any(len(e) == 4 and e[0] == 6 for e in table.values())
        macros = self.storage.load_all_macro_steps() if has_macros else None
        text = ("Таблица слоя будет заменена целиком"
                + ("" if layer == 0 else "; заводские значения слоя FN неизвестны, клавиши без назначения станут пустыми")
                + (f" ({len(table)} записей" + (", предварительно будет загружена таблица макросов" if has_macros else "")
                   + "). Продолжить?"))
        if QMessageBox.question(self, "Загрузка раскладки", text) == QMessageBox.StandardButton.Yes:
            self.storage.save_config({"fn_entry_mode": self.fn_entry_combo.currentIndex()}, profile=self.profile_id)

            def work() -> None:
                if macros is not None:
                    self.kb.set_macros(macros)
                self.kb.set_keymap(table, layer)

            self.run_device_cmd(work, what="Раскладка")

    # ---------- макросы ----------
    @staticmethod
    def _step_labels(step: MacroStep) -> tuple[str, str]:
        if step.kind in (MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP):
            act = "Клавиша ↓ (Down)" if step.kind == MACRO_ACT_KEY_DOWN else "Клавиша ↑ (Up)"
            name = HID_KEY_NAMES.get(step.code)
            target = f"{name} (HID {step.code:02X})" if name else f"HID {step.code:02X}"
            return act, target
        act = "Мышь ↓ (Down)" if step.kind == MACRO_ACT_MOUSE_DOWN else "Мышь ↑ (Up)"
        return act, MACRO_MOUSE_NAMES.get(step.code, f"Кнопка {step.code}")

    def _refresh_macro_list(self, select_id: Optional[int] = None) -> None:
        target_id = select_id if select_id is not None else self._current_macro_id
        self.macro_list.blockSignals(True)
        self.macro_list.clear()
        macros = self.storage.list_macros()
        sel_row = -1
        for slot, (mid, name, cnt) in enumerate(macros):
            item = QListWidgetItem(f"{slot + 1}. {name} ({cnt})")
            item.setData(Qt.ItemDataRole.UserRole, mid)
            self.macro_list.addItem(item)
            if mid == target_id:
                sel_row = slot
        if sel_row < 0 and macros:
            sel_row = 0
        self.macro_list.blockSignals(False)
        if sel_row >= 0:
            self.macro_list.setCurrentRow(sel_row)
            self._macro_selected(sel_row)
        else:
            self._current_macro_id = None
            self._macro_steps = []
            self._refresh_macro_table()
        self._refresh_macro_assign_combo()
        self._update_macro_mem_label()

    def _macro_selected(self, row: int) -> None:
        if getattr(self, "macro_rec_btn", None) and self.macro_rec_btn.isChecked():
            self.macro_rec_btn.setChecked(False)
        item = self.macro_list.item(row) if row >= 0 else None
        self._current_macro_id = int(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None
        self._macro_steps = self.storage.load_macro_steps(self._current_macro_id) if self._current_macro_id else []
        self._refresh_macro_table()

    def _refresh_macro_table(self) -> None:
        self.macro_table.setRowCount(len(self._macro_steps))
        for row, step in enumerate(self._macro_steps):
            act, target = self._step_labels(step)
            for col, text in enumerate((str(row + 1), act, target, str(step.delay_ms))):
                self.macro_table.setItem(row, col, QTableWidgetItem(text))
        self._update_macro_mem_label()

    def _save_current_macro(self) -> None:
        if self._current_macro_id is None:
            return
        self.storage.save_macro_steps(self._current_macro_id, self._macro_steps)
        row = self.macro_list.currentRow()
        if row >= 0:
            for slot, (mid, name, cnt) in enumerate(self.storage.list_macros()):
                if mid == self._current_macro_id:
                    self.macro_list.item(row).setText(f"{slot + 1}. {name} ({cnt})")
                    break
        self._refresh_macro_assign_combo()
        self._update_macro_mem_label()

    def _update_macro_mem_label(self) -> None:
        if not hasattr(self, "macro_mem_lbl"):
            return
        all_macros = self.storage.load_all_macro_steps()
        count = len(all_macros)
        try:
            raw = build_macro_raw(all_macros)
            _pkts, blob = build_macro_usb_blob(raw)
            used = len(blob)
            self.macro_mem_lbl.setText(f"Память контроллера: {used} / {MACRO_MAX_BUF} Б · слотов {count} / {MACRO_MAX_SLOTS}")
            self.macro_mem_lbl.setStyleSheet("" if used <= MACRO_MAX_BUF else "color:#b42318")
        except ValueError as exc:
            self.macro_mem_lbl.setText(f"Лимит памяти превышен: {exc}")
            self.macro_mem_lbl.setStyleSheet("color:#b42318")

    def _ensure_macro_selected(self) -> bool:
        if self._current_macro_id is not None:
            return True
        QMessageBox.information(self, "Макросы", "Сначала создайте или выберите макрос в списке слева.")
        return False

    def _new_macro(self) -> None:
        macros = self.storage.list_macros()
        if len(macros) >= MACRO_MAX_SLOTS:
            QMessageBox.warning(self, "Макросы", f"Достигнут предел {MACRO_MAX_SLOTS} макросов.")
            return
        name, ok = QInputDialog.getText(self, "Новый макрос", "Название макроса:", text=f"Макрос {len(macros) + 1}")
        if not ok or not name.strip():
            return
        mid = self.storage.create_macro(name.strip())
        self._refresh_macro_list(select_id=mid)
        self._refresh_keys()

    def _rename_macro(self) -> None:
        if not self._ensure_macro_selected():
            return
        cur_name = next((n for mid, n, _c in self.storage.list_macros() if mid == self._current_macro_id), "")
        name, ok = QInputDialog.getText(self, "Переименовать макрос", "Новое название:", text=cur_name)
        if not ok or not name.strip():
            return
        self.storage.rename_macro(self._current_macro_id, name.strip())
        self._refresh_macro_list(select_id=self._current_macro_id)
        self._refresh_keys()

    def _delete_macro(self) -> None:
        if not self._ensure_macro_selected():
            return
        self.storage.delete_macro(self._current_macro_id)
        self._current_macro_id = None
        self.overrides = {
            0: self.storage.load_keymap(0, self.profile_id),
            1: self.storage.load_keymap(1, self.profile_id),
        }
        self._refresh_macro_list()
        self._refresh_keys()

    def _toggle_macro_record(self, active: bool) -> None:
        if active and not self._ensure_macro_selected():
            self.macro_rec_btn.blockSignals(True)
            self.macro_rec_btn.setChecked(False)
            self.macro_rec_btn.blockSignals(False)
            return
        self._macro_last_ts = time.monotonic() if active else None
        self.macro_rec_btn.setText("⏹ Остановить запись" if active else "⏺ Начать запись")
        self.macro_rec_box.set_recording(active)

    def _on_macro_captured(self, kind: int, code: int) -> None:
        if self._current_macro_id is None:
            return
        now = time.monotonic()
        fixed = self.macro_delay_fixed_chk.isChecked()
        default_delay = self.macro_delay_spin.value()
        if not fixed and self._macro_steps and self._macro_last_ts is not None:
            elapsed = max(MACRO_MIN_DELAY_MS, min(65535, round((now - self._macro_last_ts) * 1000)))
            prev = self._macro_steps[-1]
            self._macro_steps[-1] = MacroStep(prev.kind, prev.code, elapsed)
        self._macro_last_ts = now
        self._macro_steps.append(MacroStep(kind, code, default_delay))
        self._save_current_macro()
        self._refresh_macro_table()
        self.macro_table.selectRow(len(self._macro_steps) - 1)

    def _macro_step_kind_changed(self, *_args) -> None:
        data = self.macro_step_kind_combo.currentData()
        is_mouse = data in ("mouse_pair", MACRO_ACT_MOUSE_DOWN, MACRO_ACT_MOUSE_UP)
        self.macro_step_cat_combo.setVisible(not is_mouse)
        self.macro_step_key_combo.setVisible(not is_mouse)
        self.macro_step_mouse_combo.setVisible(is_mouse)

    def _add_macro_step(self) -> None:
        if not self._ensure_macro_selected():
            return
        mode = self.macro_step_kind_combo.currentData()
        delay = self.macro_step_delay_spin.value()
        if mode == "key_pair":
            code = int(self.macro_step_key_combo.currentData())
            new = [MacroStep(MACRO_ACT_KEY_DOWN, code, delay), MacroStep(MACRO_ACT_KEY_UP, code, delay)]
        elif mode == "mouse_pair":
            code = int(self.macro_step_mouse_combo.currentData())
            new = [MacroStep(MACRO_ACT_MOUSE_DOWN, code, delay), MacroStep(MACRO_ACT_MOUSE_UP, code, delay)]
        elif mode in (MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP):
            new = [MacroStep(int(mode), int(self.macro_step_key_combo.currentData()), delay)]
        else:
            new = [MacroStep(int(mode), int(self.macro_step_mouse_combo.currentData()), delay)]
        row = self.macro_table.currentRow()
        pos = row + 1 if 0 <= row < len(self._macro_steps) else len(self._macro_steps)
        self._macro_steps[pos:pos] = new
        self._save_current_macro()
        self._refresh_macro_table()
        self.macro_table.selectRow(pos + len(new) - 1)

    def _move_macro_step(self, delta: int) -> None:
        row = self.macro_table.currentRow()
        dst = row + delta
        if row < 0 or not 0 <= dst < len(self._macro_steps):
            return
        self._macro_steps[row], self._macro_steps[dst] = self._macro_steps[dst], self._macro_steps[row]
        self._save_current_macro()
        self._refresh_macro_table()
        self.macro_table.selectRow(dst)

    def _edit_macro_delay(self) -> None:
        row = self.macro_table.currentRow()
        if not 0 <= row < len(self._macro_steps):
            return
        cur = self._macro_steps[row]
        val, ok = QInputDialog.getInt(self, "Задержка шага", "Длительность (мс, мин. 10):",
                                      cur.delay_ms, MACRO_MIN_DELAY_MS, 65535)
        if not ok:
            return
        self._macro_steps[row] = MacroStep(cur.kind, cur.code, val)
        self._save_current_macro()
        self._refresh_macro_table()
        self.macro_table.selectRow(row)

    def _delete_macro_step(self) -> None:
        row = self.macro_table.currentRow()
        if not 0 <= row < len(self._macro_steps):
            return
        self._macro_steps.pop(row)
        self._save_current_macro()
        self._refresh_macro_table()
        if self._macro_steps:
            self.macro_table.selectRow(min(row, len(self._macro_steps) - 1))

    def _clear_macro_steps(self) -> None:
        if not self._ensure_macro_selected():
            return
        self._macro_steps.clear()
        self._save_current_macro()
        self._refresh_macro_table()

    def _import_macro_xml(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт макроса (XML)", "", "XML (*.xml)")
        if not path:
            return
        try:
            root = ET.parse(path).getroot()
            info = root.find("macroinfo")
            name = (info.attrib.get("name") if info is not None else None) or Path(path).stem
            steps: list[MacroStep] = []
            items_parent = info.find("macroitems") if info is not None else root
            if items_parent is not None:
                for item in items_parent.findall("item"):
                    kind = int(item.attrib.get("type", "0"))
                    raw_delay = item.attrib.get("delay_time") or item.attrib.get("delaytime") or "10"
                    delay = max(MACRO_MIN_DELAY_MS, int(raw_delay))
                    if "hid" in item.attrib:
                        code = int(item.attrib["hid"], 0)
                    else:
                        raw_val = int(item.attrib.get("value", "0"), 0)
                        code = vk_to_hid(raw_val) if kind in (MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP) else raw_val
                    if kind in (MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP, MACRO_ACT_MOUSE_DOWN, MACRO_ACT_MOUSE_UP) and code:
                        steps.append(MacroStep(kind, code, delay))
            mid = self.storage.create_macro(name)
            self.storage.save_macro_steps(mid, steps)
            self._refresh_macro_list(select_id=mid)
            self.status.showMessage(f"Импортирован макрос «{name}» ({len(steps)} шагов)", 4000)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Импорт макроса", f"Не удалось прочитать XML: {exc}")

    def _export_macro_xml(self) -> None:
        if not self._ensure_macro_selected():
            return
        cur_name = next((n for mid, n, _c in self.storage.list_macros() if mid == self._current_macro_id), "macro")
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт макроса (XML)", f"{cur_name}.xml", "XML (*.xml)")
        if not path:
            return
        root = ET.Element("macro")
        info = ET.SubElement(root, "macroinfo", {"name": cur_name, "times": "1", "type": "1", "delaytime": "10"})
        items = ET.SubElement(info, "macroitems")
        for s in self._macro_steps:
            act, target = self._step_labels(s)
            vk = hid_to_vk(s.code) if s.kind in (MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP) else s.code
            ET.SubElement(items, "item", {
                "desc": f"{act}: {target}",
                "type": str(s.kind),
                "value": str(vk),
                "hid": f"0x{s.code:02X}",
                "delay_time": str(s.delay_ms),
            })
        ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
        self.status.showMessage("Макрос экспортирован в XML", 3000)

    def _upload_macros(self) -> None:
        if not self._ready():
            return
        macros = self.storage.load_all_macro_steps()
        try:
            build_macro_usb_blob(build_macro_raw(macros))
        except ValueError as exc:
            QMessageBox.warning(self, "Макросы", str(exc))
            return
        self.run_device_cmd(lambda: self.kb.set_macros(macros), what="Макросы")

    # ---------- система ----------
    def _update_respond_hint(self, *_args) -> None:
        if not hasattr(self, "resp_hint_lbl"):
            return
        idx = max(0, min(self.resp_combo.currentIndex(), len(RESPOND_LEVEL_DETAILS) - 1))
        self.resp_hint_lbl.setText(
            f"{RESPOND_LEVEL_DETAILS[idx]}\n"
            "При слишком низкой задержке на некоторых переключателях возможен дребезг — тогда увеличьте уровень."
        )

    def _apply_settings(self) -> None:
        if not self._ready():
            return
        kw = dict(lock_alttab=self.alttab_chk.isChecked(), lock_altf4=self.altf4_chk.isChecked(),
                  lock_win=self.win_chk.isChecked(), fn_switch=self.fn_combo.currentIndex(),
                  sleep=self.sleep_combo.currentIndex(), respond=self.resp_combo.currentIndex())
        cfg = {"disable_alttab": int(kw["lock_alttab"]), "disable_altf4": int(kw["lock_altf4"]),
               "disable_win": int(kw["lock_win"]), "fn_switch": kw["fn_switch"], "sleep_time": kw["sleep"],
               "key_respondtime": kw["respond"]}
        self.storage.save_config(cfg, profile=self.profile_id)
        self.run_device_cmd(lambda: self.kb.set_settings(**kw), what="Настройки")

    def _sync_time(self) -> None:
        if self._ready():
            slot = self.slot_spin.value()
            self.run_device_cmd(lambda: self.kb.sync_time(slot=slot), what="Синхронизация времени")

    # ---------- экран ----------
    def _open_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Изображение или анимация", "",
            "Изображения (*.gif *.webp *.apng *.png *.jpg *.jpeg *.bmp)")
        if path:
            self._load_screen_path(Path(path))

    def _load_screen_path(self, path: Path) -> None:
        self._stop_gif_play()
        self._screen_source_path = path
        fit = self.fit_combo.currentData() or "stretch"
        prev_text = self.frames_lbl.text()
        self.frames_lbl.setText("Конвертация…")
        self.run_async(lambda: load_frames(path, MAX_FRAMES, fit=fit), self._frames_loaded, "Конвертация",
                       on_error=lambda _e: self.frames_lbl.setText(prev_text), pool=self.pool)

    def _reconvert_screen(self, _idx: int) -> None:
        if not self._loading_ui and self._screen_source_path and self._screen_source_path.is_file():
            self._load_screen_path(self._screen_source_path)

    def _frames_loaded(self, frames: list[Frame]) -> None:
        self._stop_gif_play()
        self.frames = frames
        self.frame_spin.setMaximum(max(1, len(frames)))
        self.frame_spin.setValue(1)
        self.gif_play_btn.setEnabled(len(frames) > 1)
        total = len(frames) * FRAME_BYTES
        self.frames_lbl.setText(f"Кадров: {len(frames)} (макс. {MAX_FRAMES}) · {total:,} байт RGB565 · "
                                f"задержки, мс: {', '.join(str(f.delay_ms) for f in frames[:12])}"
                                f"{'…' if len(frames) > 12 else ''}".replace(",", " "))
        self._show_frame()
        self._update_state()

    def _toggle_gif_play(self) -> None:
        if self._gif_playing:
            self._stop_gif_play()
        elif len(self.frames) > 1:
            self._gif_playing = True
            self.gif_play_btn.setText("⏸ Пауза")
            self._schedule_gif_frame()

    def _stop_gif_play(self) -> None:
        self._gif_playing = False
        if hasattr(self, "_gif_timer"):
            self._gif_timer.stop()
        if hasattr(self, "gif_play_btn"):
            self.gif_play_btn.setText("▶ Воспроизвести")

    def _schedule_gif_frame(self) -> None:
        if not self._gif_playing or len(self.frames) <= 1:
            return
        idx = self.frame_spin.value() - 1
        ms = max(16, delay_byte(self.frames[idx].delay_ms) * 2)
        self._gif_timer.start(ms)

    def _gif_next_frame(self) -> None:
        if not self._gif_playing or len(self.frames) <= 1:
            return
        nxt = (self.frame_spin.value() % len(self.frames)) + 1
        self.frame_spin.setValue(nxt)
        self._schedule_gif_frame()

    def _show_frame(self) -> None:
        if not self.frames:
            return
        data = self.frames[self.frame_spin.value() - 1].data
        img = QImage(data, SCREEN_W, SCREEN_H, SCREEN_W * 2, QImage.Format.Format_RGB16).copy()
        self.preview.setPixmap(QPixmap.fromImage(img).scaled(SCREEN_W * 2, SCREEN_H * 2))

    def _export_frames(self) -> None:
        if not self.frames:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт кадров", "frames.bin", "Бинарный файл (*.bin)")
        if path:
            export_bin(self.frames, Path(path))

    def _screen_target_device(self, interactive: bool):
        """(ok, target): интерфейс экрана того же устройства. В dry-run target=None. Результат кэшируется."""
        if self.transport.dry_run and not self.connected:
            return True, None
        if self.link_kind != "feature":
            if interactive:
                QMessageBox.warning(self, "Экран", "Загрузка экрана доступна только по USB-проводу.")
            return False, None
        if self._screen_target is None or (self._screen_target.mode.pid != self.info.mode.pid):
            try:
                self._screen_target = find_screen_device(enumerate_devices(), self.info)
            except ProtocolError as exc:
                self._append_log(f"ERR {exc}")
                if interactive:
                    QMessageBox.warning(self, "Экран", str(exc))
                return False, None
        if self._screen_target is None:
            msg = ("Не найден HID-интерфейс экрана (выходной отчёт 4097 байт). "
                   "Нажмите «Диагностика HID» на вкладке «Подключение» и пришлите журнал.")
            self._append_log(f"ERR {msg}")
            if interactive:
                QMessageBox.warning(self, "Экран", msg)
            return False, None
        return True, self._screen_target

    def _start_screen_upload(self, frames: list[Frame], on_success: Optional[Callable] = None,
                             on_failure: Optional[Callable] = None, interactive: bool = True) -> bool:
        ok, target = self._screen_target_device(interactive)
        if not ok:
            return False
        self._cancel, self.uploading = False, True
        self.progress_bar.setValue(0)
        self._update_state()

        def work() -> int:
            dev = None if target is None else open_screen_device(target)
            try:
                return upload_screen(self.kb, dev, frames, 1, self.progressed.emit, lambda: self._cancel)
            finally:
                if dev is not None:
                    dev.close()

        def succeeded(_n: int) -> None:
            if on_success:
                on_success()

        def failed(err) -> None:
            self._screen_target = None
            if on_failure:
                on_failure(err)

        def finished() -> None:
            self.uploading = False
            self._update_state()

        self.run_async(work, succeeded, "Загрузка экрана", on_finally=finished, on_error=failed)
        return True

    def _upload_screen(self) -> None:
        if not self.frames or not self._ready():
            return
        n = chunk_count(len(self.frames))
        if QMessageBox.question(self, "Загрузка на экран",
                                f"Анимация ({len(self.frames)} кадров, {n} порций) заменит текущую на экране клавиатуры. "
                                "Не отключайте клавиатуру до конца загрузки. Продолжить?") != QMessageBox.StandardButton.Yes:
            return
        self._start_screen_upload(list(self.frames))

    # ---------- сырые пакеты ----------
    def _send_raw(self) -> None:
        raw_mode = self.transport.mode == "raw"
        try:
            first = int(self.raw_op.text().strip(), 16)
            if not 0 <= first <= 0xFF:
                raise ValueError("первый байт должен быть 00–FF")
            payload = bytes.fromhex(self.raw_payload.text().replace("0x", "").replace(",", " "))
            if raw_mode:              # 2.4G: payload = байты кадра с индекса 2, сумма считается сама
                if len(payload) > 30:
                    raise ValueError("payload длиннее 30 байт")
                buf = bytearray(RAW_LEN)
                buf[1], buf[2:2 + len(payload)] = first, payload
                buf[RAW_CHECKSUM_AT] = frame_checksum(buf)
                packet = bytes(buf)
            elif self.raw_no_prefix.isChecked():
                if len(payload) > PDATA_LEN - 1:
                    raise ValueError(f"payload длиннее {PDATA_LEN - 1} байт")
                fields = {0: first, **{1 + i: b for i, b in enumerate(payload)}}
                packet = make_pdata(None, fields, 62 if self.raw_trailer.isChecked() else None)
            else:
                if len(payload) > 62:
                    raise ValueError("payload длиннее 62 байт")
                fields = {2 + i: b for i, b in enumerate(payload)}
                packet = make_pdata(first, fields, 62 if self.raw_trailer.isChecked() else None)
        except ValueError as exc:
            limit = 30 if raw_mode else (63 if self.raw_no_prefix.isChecked() else 62)
            QMessageBox.warning(self, "Неверный ввод", f"Байт 00–FF и payload до {limit} байт в hex: {exc}")
            return
        if self._ready():
            wait = self.raw_wait.isChecked()
            send = self.transport.send_frame if raw_mode else self.transport.send_packet
            self.run_device_cmd(lambda: self._raise(send(packet, wait)), what="Пакет")

    @staticmethod
    def _raise(res) -> None:
        if not res.ok:
            raise ProtocolError(res.error, io_error=res.io_error)

    # ---------- раскладка и закрытие ----------
    def _apply_layout(self, layout: Layout) -> None:
        self.layout_ = layout
        if self.layout_.cmd_delay_ms:
            self.delay_spin.setValue(max(self.layout_.cmd_delay_ms, CMD_DELAY_MS))
        self.kview.set_layout(self.layout_)
        self.fx_view.set_layout(self.layout_)
        self.keys_view.set_layout(self.layout_)
        self._rebuild_hid_combo()
        if hasattr(self, "macro_step_key_combo"):
            self._rebuild_macro_step_keys()
        self.sel_key = None
        self._load_userlight()
        self._refresh_keys()
        self._update_state()

    def _open_layout(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "rgb-keyboard.xml", "", "XML (*.xml)")
        if not path:
            return
        try:
            layout = parse_layout(Path(path))
        except LayoutError as exc:
            QMessageBox.warning(self, "Раскладка", str(exc))
            return
        self._apply_layout(layout)
        self._save_app_config()

    def closeEvent(self, event) -> None:
        if (not self._force_quit and hasattr(self, "tray_chk") and self.tray_chk.isChecked()
                and self.tray_icon is not None and self.tray_icon.isVisible()):
            event.ignore()
            self.hide()
            return
        self._closing = True
        self._cancel = True
        self._stop_gif_play()
        if hasattr(self, "_live_timer"):
            self._live_timer.stop()
        if hasattr(self, "_hotplug_timer"):
            self._hotplug_timer.stop()
        self.timer.stop()
        self.fx_timer.stop()
        self._dev_pool.waitForDone(3000)
        self._poll_pool.waitForDone(3000)
        self.pool.waitForDone(3000)
        self._save_ui_state()
        if self.tray_icon is not None:
            self.tray_icon.hide()
        self.disconnect()
        self.storage.close()
        event.accept()


def run(layout: Layout, storage: Storage, dry_run: bool = False) -> int:
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    icon = _load_app_icon()
    if icon is not None:
        app.setWindowIcon(icon)
    win = MainWindow(layout, storage, dry_run)
    win.show()
    return app.exec()
