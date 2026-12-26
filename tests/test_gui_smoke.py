import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest
from PIL import Image

pytest.importorskip("PySide6")
from PySide6.QtCore import QEvent, QEventLoop, QPointF, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from ak980.gui import MainWindow
from ak980.layout import parse_layout
from ak980.storage import Storage

LAYOUT = ROOT / "layouts" / "rgb-keyboard.xml"


def spin(ms=400):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_for(pred, timeout_ms=2500):
    import time
    deadline = time.monotonic() + timeout_ms / 1000
    while not pred() and time.monotonic() < deadline:
        spin(30)


@pytest.fixture
def win():
    QApplication.instance() or QApplication([])
    w = MainWindow(parse_layout(LAYOUT), Storage(":memory:"), dry_run=True)
    w.show()
    yield w
    w.timer.stop()


def click(view, key, button=Qt.MouseButton.LeftButton):
    view.resize(800, 300)
    s, ox, oy = view._xf()
    pos = QPointF(ox + (key.left + 3) * s, oy + (key.top + 3) * s)
    view.mousePressEvent(QMouseEvent(QEvent.Type.MouseButtonPress, pos, pos, button, button,
                                     Qt.KeyboardModifier.NoModifier))


def keyname(w, name):
    return next(k for k in w.layout_.keys if k.name == name)


def test_light_sends_original_packets(win):
    win.effect_combo.setCurrentIndex(win.effect_combo.findData(11))
    win.bright_sl[1].setValue(5)
    win.speed_sl[1].setValue(3)
    win._set_light_color((255, 0, 0))
    win.colorful_chk.setChecked(True)
    win._apply_light()
    spin(600)
    log = win.log.toPlainText()
    assert "TX 00 04 18" in log and "TX 00 04 13 00 00 00 00 00 00 01" in log
    assert "TX 00 0B FF" in log and "AA 55" in log and "TX 00 04 02" in log and "TX 00 04 F0" in log
    assert win.storage.load_light()["colorful"] is True


def test_userlight_paint_and_send(win):
    esc = keyname(win, "Esc")
    win.paint_color = (0, 255, 0)
    click(win.kview, esc)
    assert win.kview.colors == {esc.light_index: (0, 255, 0)}
    win._send_userlight()
    spin(1200)
    log = win.log.toPlainText()
    assert "TX 00 04 23" in log and "TX blob 576" in log and "TX 00 80 " in log


def test_keymap_assign_and_upload(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    caps = keyname(win, "CapsLock")
    click(win.keys_view, caps)
    assert win.sel_key.name == "CapsLock"
    win.act_combo.setCurrentIndex(1)                       # мультимедиа
    win.media_combo.setCurrentIndex(win.media_combo.findText("Без звука"))
    win._assign_key()
    assert win.overrides[0][caps.key_index] == bytes((3, 0xE2, 0, 0))
    assert win.storage.load_keymap(0)[caps.key_index] == bytes((3, 0xE2, 0, 0))
    win._upload_keymap()
    spin(1500)
    log = win.log.toPlainText()
    assert "TX 00 04 11" in log and "TX blob 576" in log and "TX 00 04 F0" in log


def test_settings_and_time(win):
    win.alttab_chk.setChecked(True)
    win.sleep_combo.setCurrentIndex(2)
    win.resp_combo.setCurrentIndex(4)
    win._apply_settings()
    spin(600)
    assert "TX 00 04 17" in win.log.toPlainText()
    assert win.storage.load_config()["sleep_time"] == "2"
    win._sync_time()
    spin(600)
    assert "TX 00 04 28" in win.log.toPlainText()


def test_raw_packet(win):
    win.raw_op.setText("18")
    win.raw_payload.setText("")
    win._send_raw()
    spin()
    assert "TX 00 04 18" in win.log.toPlainText()


def test_screen_preview_has_no_channel_swap(win, tmp_path):
    from ak980.rgb565 import load_frames
    p = tmp_path / "t.png"
    Image.new("RGB", (50, 50), (0, 0, 255)).save(p)
    win._frames_loaded(load_frames(p))
    c = win.preview.pixmap().toImage().pixelColor(10, 10)
    assert (c.red(), c.green(), c.blue()) == (0, 0, 255)


def test_dry_run_in_24g_mode_sends_frames(win):
    win.mode_combo.setCurrentIndex(win.mode_combo.findData("2.4g"))
    assert win.transport.mode == "raw"
    win._set_light_color((255, 0, 0))
    win._apply_light()
    spin(500)
    log = win.log.toPlainText()
    assert "TX 00 05 10 00" in log and "TX 00 04 18" not in log          # один кадр, без handshake/commit
    win.layer_combo.setCurrentIndex(0)
    win._upload_keymap_noconfirm = True
    from PySide6.QtWidgets import QMessageBox
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    win._upload_keymap()
    spin(1500)
    assert win.log.toPlainText().count("TX 00 10 1C") == 20              # 20 кадров по 28 байт + последний 16


def test_diagnostics_lists_without_crash(win):
    win._diagnostics()
    assert "Диагностика HID" in win.log.toPlainText()


def test_raw_tab_in_24g_mode(win):
    win.mode_combo.setCurrentIndex(win.mode_combo.findData("2.4g"))
    win.raw_op.setText("02")
    win.raw_payload.setText("00 00")
    win._send_raw()
    spin()
    assert "TX 00 02" in win.log.toPlainText()


def test_screen_upload_dry_run(win, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from ak980.rgb565 import load_frames
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    p = tmp_path / "a.gif"
    imgs = [Image.new("RGB", (16, 16), (i * 40, 0, 0)) for i in range(3)]
    imgs[0].save(p, save_all=True, append_images=imgs[1:], duration=80)
    win._frames_loaded(load_frames(p))
    assert win.upload_btn.isEnabled()                                    # dry-run допускает загрузку без устройства
    win._upload_screen()
    spin(2500)
    log = win.log.toPlainText()
    assert "TX 00 04 72 01 00 00 00 00 00 30 30" in log and "порция 48/48" in log and "TX 00 04 02" in log
    assert win.progress_bar.value() == 100 and not win.uploading


def test_screen_upload_blocked_in_24g(win, tmp_path):
    from ak980.rgb565 import load_frames
    p = tmp_path / "a.png"
    Image.new("RGB", (8, 8), (1, 2, 3)).save(p)
    win._frames_loaded(load_frames(p))
    win.link_kind, win.dev = "raw", object()                              # имитация подключения по 2.4G
    win.info = type("I", (), {"label": lambda s: "x", "mode": type("M", (), {"value": 2})()})()
    win._update_state()
    assert not win.upload_btn.isEnabled() and "2.4G заблокирована" in win.screen_note.text()
    win.dev = None


def test_diagnostics_reports_original_driver(win, monkeypatch):
    import ak980.gui as g
    class P:
        def __init__(self, n): self.info = {"name": n}
    class PS:
        @staticmethod
        def process_iter(attrs): return [P("explorer.exe"), P("DeviceDriver.exe")]
    monkeypatch.setattr(g, "psutil", PS)
    assert g.original_driver_running()
    win._diagnostics()
    assert "запущен: ДА" in win.log.toPlainText()
    monkeypatch.setattr(g, "psutil", None)
    assert not g.original_driver_running()


# ---------------- эффекты: список, описания, предпросмотр ----------------
def _select(win, mode):
    win.effect_combo.setCurrentIndex(win.effect_combo.findData(mode))


def test_effect_combo_lists_all_with_descriptions(win):
    assert win.effect_combo.count() == 20
    assert win.effect_combo.itemText(0).strip().startswith("1 · Статический (Static)")
    assert "Подсветка выключена" in win.effect_combo.itemText(19)
    for i in range(20):
        assert win.effect_combo.itemData(i, Qt.ItemDataRole.ToolTipRole)        # у каждого пункта есть описание
    assert win.effect_combo.currentData() == 11                                  # значение по умолчанию из раскладки


def test_controls_follow_effect_capabilities(win):
    _select(win, 1)                                                              # Static: нет скорости и направления
    assert win.bright_sl[0].isEnabled() and not win.speed_sl[0].isEnabled() and not win.dir_combo.isEnabled()
    assert "Настройки этого режима" in win.effect_caps.text() and "Статический" not in win.effect_caps.text()
    _select(win, 10)                                                             # Scrolling: 4 направления
    assert win.dir_combo.isEnabled() and win.dir_combo.count() == 4
    _select(win, 11)                                                             # Rolling: 2 направления
    assert win.dir_combo.isEnabled() and win.dir_combo.count() == 2
    _select(win, 6)                                                              # Colourful: нельзя выбрать цвет
    assert not win.color_btn.isEnabled() and not win.colorful_chk.isEnabled() and not win.dir_combo.isEnabled()
    _select(win, 0)                                                              # LED Off: ничего не настраивается
    assert not (win.bright_sl[0].isEnabled() or win.speed_sl[0].isEnabled() or win.color_btn.isEnabled())
    _select(win, 7)
    win.colorful_chk.setChecked(False)
    assert win.color_btn.isEnabled()
    win.colorful_chk.setChecked(True)
    assert not win.color_btn.isEnabled()                                         # многоцветный: одиночный цвет не используется
    assert win.effect_desc.text() == win._effect().description


def test_preview_paints_every_key_and_reacts_to_clicks(win):
    _select(win, 11)
    win._fx_tick(t=3.0)
    assert len(win.fx_view.colors) == 97
    win._fx_tick(t=3.0)
    a = dict(win.fx_view.colors)
    win._fx_tick(t=4.2)
    assert win.fx_view.colors != a                                               # анимация идёт
    _select(win, 15)                                                             # Ripples: нужны нажатия
    win.fx_presses.clear()
    esc = keyname(win, "Esc")
    click(win.fx_view, esc)
    assert any(i == esc.light_index for i, _ in win.fx_presses)
    click(win.fx_view, esc)                                                      # дребезг защищён: не больше одного нажатия за 0.25 с
    assert sum(1 for i, _ in win.fx_presses if i == esc.light_index) == 1
    win.fx_presses.clear()
    win._fx_tick(t=100.0)
    assert len(win.fx_presses) == 1                                              # демо-нажатие, когда пользователь ничего не жмёт


def test_preview_timer_runs_only_on_light_tab(win):
    win.tabs.setCurrentWidget(win.light_tab)
    assert win.fx_timer.isActive()
    win.tabs.setCurrentIndex(0)
    assert not win.fx_timer.isActive()


def test_apply_sends_selected_effect_code(win):
    _select(win, 19)                                                             # Shuttle -> режим 19 (0x13)
    win.bright_sl[1].setValue(4)
    win._apply_light()
    spin(600)
    assert "TX 00 13 FF" in win.log.toPlainText() or "TX 00 13 " in win.log.toPlainText()
    assert win.storage.load_light()["mode"] == 19
    _select(win, 0)                                                              # LED Off -> режим 0
    win._apply_light()
    spin(600)
    assert win.storage.load_light()["mode"] == 0


def test_effects_and_userlight_persist_on_error_and_reload(tmp_path):
    from ak980.protocol import ProtocolError

    db = tmp_path / "persist.db"
    QApplication.instance() or QApplication([])
    w1 = MainWindow(parse_layout(LAYOUT), Storage(db), dry_run=True)
    _select(w1, 7)
    w1.bright_sl[1].setValue(2)
    w1.speed_sl[1].setValue(4)
    w1._set_light_color((10, 20, 30))
    w1.colorful_chk.setChecked(False)
    # Имитируем сбой отправки — настройки всё равно должны сохраниться в БД
    w1.kb.set_light = lambda *a, **k: (_ for _ in ()).throw(ProtocolError("boom", io_error=True))
    w1._apply_light()
    esc = keyname(w1, "Esc")
    w1.paint_color = (12, 34, 56)
    click(w1.kview, esc)
    w1.ul_bright.setValue(3)
    w1.kb.set_userlight = lambda *a, **k: (_ for _ in ()).throw(ProtocolError("boom", io_error=True))
    w1._send_userlight()
    spin(500)
    w1.close()

    w2 = MainWindow(parse_layout(LAYOUT), Storage(db), dry_run=True)
    assert w2.effect_combo.currentData() == 7
    assert w2.bright_sl[1].value() == 2 and w2.speed_sl[1].value() == 4
    assert w2.light_color == (10, 20, 30) and not w2.colorful_chk.isChecked()
    assert w2.kview.colors == {esc.light_index: (12, 34, 56)}
    assert w2.ul_bright.value() == 3
    w2.close()


def test_colorful_only_mode_sends_colorful_flag(win):
    win.colorful_chk.setChecked(False)
    win._set_light_color((0, 0, 0))
    _select(win, 6)                                                              # Colourful (без чекбокса цвета/многоцвета)
    win._apply_light()
    spin(500)
    assert "TX 00 06 00 00 00 00 00 00 00 01" in win.log.toPlainText()


def test_io_error_recovery_and_auto_disconnect(win, monkeypatch):
    import ak980.gui as g
    from ak980.protocol import DeviceInfo, MODES

    class Dev:
        def __init__(self, fail_once=False):
            self.fail_once = fail_once
            self.closed = False
            self.calls = 0

        def send_feature_report(self, data):
            self.calls += 1
            if self.fail_once:
                self.fail_once = False
                return -1
            return len(data)

        def get_feature_report(self, rid, n):
            return [0, 4, 0x18, 0, 1] + [0] * 60

        def error(self):
            return "io fail"

        def close(self):
            self.closed = True

    info = DeviceInfo(b"path1", MODES[0], 0, 0xFF00, 1, "AK980", dict(input=65, output=65, feature=65))
    old_dev = Dev(fail_once=True)
    new_dev = Dev(fail_once=False)
    monkeypatch.setattr(g, "open_device", lambda _i: new_dev)
    win.transport.dry_run = False
    win.dev = win.transport.device = old_dev
    win.info = info
    win.link_kind = "feature"
    win.run_device_cmd(win.kb.handshake, what="Handshake")
    spin(600)
    assert win.dev is new_dev and old_dev.closed
    assert "Связь с клавиатурой восстановлена" in win.log.toPlainText()

    # Если переоткрыть устройство нельзя — соединение корректно сбрасывается и включается автопереподключение
    monkeypatch.setattr(g, "open_device", lambda _i: (_ for _ in ()).throw(OSError("gone")))
    new_dev.send_feature_report = lambda _d: -1
    win.run_device_cmd(win.kb.handshake, what="Handshake")
    spin(600)
    assert not win.connected and win._want_reconnect


def test_auto_connect_failure_does_not_popup_modal(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from ak980.protocol import DeviceInfo, MODES, ProtocolError
    import ak980.gui as g

    popups = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: popups.append(a))
    monkeypatch.setattr(g, "connect", lambda *a, **k: (_ for _ in ()).throw(ProtocolError("sleep")))
    info = DeviceInfo(b"p", MODES[1], 3, 0xFF60, 0x61, "AJAZZ", dict(input=33, output=33, feature=0))
    win._want_reconnect = True
    win.connect_devices([info], interactive=False)
    spin(300)
    win.connect_devices([info], interactive=False)
    spin(300)
    assert popups == [] and not win.connected and win._want_reconnect
    assert win.log.toPlainText().count("ERR подключение: sleep") == 1


def test_profiles_system_keys_and_live_light_in_gui(tmp_path):
    from ak980.protocol import SYSTEM_KEYS, entry_system

    db = tmp_path / "profiles.db"
    QApplication.instance() or QApplication([])
    w = MainWindow(parse_layout(LAYOUT), Storage(db), dry_run=True)
    w.live_chk.setChecked(True)
    _select(w, 12)
    wait_for(lambda: "TX 00 0C " in w.log.toPlainText())
    assert "TX 00 0C " in w.log.toPlainText()

    # Системная клавиша и синхронизация контролов при выборе клавиши
    esc = keyname(w, "Esc")
    click(w.keys_view, esc)
    w.act_combo.setCurrentIndex(3)
    w.sys_combo.setCurrentIndex(w.sys_combo.findData(SYSTEM_KEYS["Калькулятор"]))
    w._assign_key()
    assert w.overrides[0][esc.key_index] == entry_system(SYSTEM_KEYS["Калькулятор"])
    w.act_combo.setCurrentIndex(0)
    click(w.keys_view, esc)
    assert w.act_combo.currentIndex() == 3

    # Переключение профиля изолирует настройки
    p2 = w.storage.create_profile("Работа")
    w.profile_id = p2
    w._refresh_profile_combo()
    w.profile_combo.setCurrentIndex(w.profile_combo.findData(1))
    assert w.profile_id == 1
    w.close()


def test_raw_no_prefix_and_gif_playback(win, tmp_path):
    win.raw_no_prefix.setChecked(True)
    win.raw_op.setText("01")
    win.raw_payload.setText("5A 1A")
    win._send_raw()
    spin(400)
    assert "TX 00 01 5A 1A" in win.log.toPlainText()

    from ak980.rgb565 import load_frames
    p = tmp_path / "anim.gif"
    imgs = [Image.new("RGB", (12, 12), (i * 80, 0, 0)) for i in range(3)]
    imgs[0].save(p, save_all=True, append_images=imgs[1:], duration=60)
    win._frames_loaded(load_frames(p))
    assert win.gif_play_btn.isEnabled()
    win._toggle_gif_play()
    assert win._gif_playing
    win._toggle_gif_play()
    assert not win._gif_playing


def test_no_monitor_tab_and_screen_capabilities_shown(win):
    titles = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert "Монитор" not in titles
    screen_tab = win.tabs.widget(titles.index("Экран"))
    texts = " ".join(lbl.text() for lbl in screen_tab.findChildren(type(win.screen_note)))
    assert "240×135" in texts and "RGB565" in texts and "140" in texts and "НЕ поддерживает" in texts


def test_key_categories_include_print_screen_and_extended_keys(win):
    from ak980.keymap import KEY_CATEGORIES, describe
    from ak980.protocol import entry_key

    # Проверяем наличие категорий и отсутствующих на физической клавиатуре клавиш
    assert win.key_cat_combo.count() == 1 + len(KEY_CATEGORIES)
    for expected in (0x46, 0x47, 0x48, 0x49, 0x4D, 0x65, 0x68, 0x73, 0xE6, 0xE7):
        assert win.hid_combo.findData(expected) >= 0

    # Выбираем категорию «Навигация и спецклавиши», назначаем Print Screen (0x46) на CapsLock
    win.key_cat_combo.setCurrentIndex(win.key_cat_combo.findData("Навигация и спецклавиши"))
    assert win.hid_combo.findData(0x46) >= 0 and win.hid_combo.findData(0x04) == -1
    caps = keyname(win, "CapsLock")
    click(win.keys_view, caps)
    win.act_combo.setCurrentIndex(0)
    win.hid_combo.setCurrentIndex(win.hid_combo.findData(0x46))
    win._assign_key()
    assert win.overrides[0][caps.key_index] == entry_key(0x46)
    assert "Print Screen" in describe(win.overrides[0][caps.key_index])

    # Если переключить категорию на буквы, а потом кликнуть по CapsLock, список сам переключится и выберет Print Screen
    win.key_cat_combo.setCurrentIndex(win.key_cat_combo.findData("Буквы (A–Z)"))
    click(win.keys_view, caps)
    assert win.hid_combo.currentData() == 0x46


def test_macros_tab_record_assign_and_upload_usb_and_24g(win, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QInputDialog, QMessageBox
    from ak980.protocol import MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP, entry_macro

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Комбо A", True))

    titles = [win.tabs.tabText(i) for i in range(win.tabs.count())]
    assert "Макросы" in titles
    win.tabs.setCurrentIndex(titles.index("Макросы"))

    # Создаём макрос и записываем шаги (как от захвата, так и вручную)
    win._new_macro()
    assert win.macro_list.count() == 1
    win.macro_rec_btn.setChecked(True)
    assert win.macro_rec_box.recording
    win.macro_rec_box.captured.emit(MACRO_ACT_KEY_DOWN, 0x04)
    win.macro_rec_box.captured.emit(MACRO_ACT_KEY_UP, 0x04)
    win.macro_rec_btn.setChecked(False)
    win.macro_step_kind_combo.setCurrentIndex(win.macro_step_kind_combo.findData("mouse_pair"))
    win._add_macro_step()
    assert win.macro_table.rowCount() == 4

    # Экспорт и импорт XML
    xml_path = tmp_path / "macro.xml"
    monkeypatch.setattr("ak980.gui.QFileDialog.getSaveFileName", lambda *a, **k: (str(xml_path), "XML (*.xml)"))
    win._export_macro_xml()
    assert xml_path.is_file()
    monkeypatch.setattr("ak980.gui.QFileDialog.getOpenFileName", lambda *a, **k: (str(xml_path), "XML (*.xml)"))
    win._import_macro_xml()
    assert win.macro_list.count() == 2

    # Привязываем первый макрос к CapsLock (режим 1, 3 повтора) и загружаем слой по USB
    win.tabs.setCurrentIndex(titles.index("Клавиши"))
    caps = keyname(win, "CapsLock")
    click(win.keys_view, caps)
    win.act_combo.setCurrentIndex(6)
    win.macro_assign_combo.setCurrentIndex(0)
    win.macro_mode_combo.setCurrentIndex(win.macro_mode_combo.findData(1))
    win.macro_repeat_spin.setValue(3)
    win._assign_key()
    assert win.overrides[0][caps.key_index] == entry_macro(0, 1, 3)

    win.log.clear()
    win._upload_keymap()
    spin(1800)
    usb_log = win.log.toPlainText()
    assert "TX 00 04 19" in usb_log and "TX 00 04 15" in usb_log
    assert "TX 00 04 11" in usb_log and "TX 00 04 F0" in usb_log

    # Загрузка макросов по 2.4G в dry-run
    win.mode_combo.setCurrentIndex(win.mode_combo.findData("2.4g"))
    win.log.clear()
    win._upload_macros()
    spin(1200)
    raw_log = win.log.toPlainText()
    assert "TX 00 09 " in raw_log


def test_multikey_windows_shortcuts_respond_hints_and_example_xml_import(win, monkeypatch, tmp_path):
    import xml.etree.ElementTree as ET
    from ak980.protocol import WINDOWS_SHORTCUTS, entry_key, entry_multikey

    # Импорт example_macro.xml из корня проекта и проверка экспорта совместимого XML
    ex_path = ROOT / "example_macro.xml"
    monkeypatch.setattr("ak980.gui.QFileDialog.getOpenFileName", lambda *a, **k: (str(ex_path), "XML (*.xml)"))
    win._import_macro_xml()
    assert win.macro_list.count() == 1 and win.macro_table.rowCount() == 8

    out_xml = tmp_path / "out.xml"
    monkeypatch.setattr("ak980.gui.QFileDialog.getSaveFileName", lambda *a, **k: (str(out_xml), "XML (*.xml)"))
    win._export_macro_xml()
    root = ET.parse(out_xml).getroot()
    info = root.find("macroinfo")
    assert info is not None and "times" in info.attrib and "type" in info.attrib and "delaytime" in info.attrib
    first_item = info.find("macroitems/item")
    assert first_item is not None and first_item.attrib["value"] == "162" and first_item.attrib["hid"] == "0xE0"

    # Мульти-клавиша (индекс 7) и синхронизация выбора обратно
    caps = keyname(win, "CapsLock")
    esc = keyname(win, "Esc")
    click(win.keys_view, caps)
    win.act_combo.setCurrentIndex(7)
    win.mk_combos[0].setCurrentIndex(win.mk_combos[0].findData(0xE0))
    win.mk_combos[1].setCurrentIndex(win.mk_combos[1].findData(0xE1))
    win.mk_combos[2].setCurrentIndex(win.mk_combos[2].findData(0x06))
    win._assign_key()
    assert win.overrides[0][caps.key_index] == entry_multikey([0xE0, 0xE1, 0x06])
    click(win.keys_view, esc)
    win.act_combo.setCurrentIndex(8)                                         # Шорткаты Windows
    win.win_sc_combo.setCurrentIndex(2)                                      # Win+L
    win._assign_key()
    assert win.overrides[0][esc.key_index] == entry_key(WINDOWS_SHORTCUTS[2][2], WINDOWS_SHORTCUTS[2][1])
    click(win.keys_view, caps)
    assert win.act_combo.currentIndex() == 7 and win.mk_combos[2].currentData() == 0x06

    # Подсказка миллисекунд для «Время отклика клавиш»
    win.resp_combo.setCurrentIndex(0)
    assert "2–3 мс" in win.resp_hint_lbl.text()
    win.resp_combo.setCurrentIndex(4)
    assert "17–18 мс" in win.resp_hint_lbl.text() and "27–28 мс" in win.resp_hint_lbl.text()
