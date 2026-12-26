import datetime as dt
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ak980.keymap import build_table
from ak980.layout import LayoutError, fallback_layout, parse_layout
from ak980.protocol import (BLOB_LEN, ENTRY_FN, MAX_ENTRY_INDEX, MOUSE, Keyboard, Op, ProtocolError, Transport,
                            build_keymap_blob, build_userlight_blob, entry_key, entry_media, entry_mouse,
                            enumerate_devices, is_ack, make_pdata, modifier_mask, normalize_response, wire)
from ak980.rgb565 import FRAME_BYTES, MAX_FRAMES, image_to_rgb565, load_frames, rgb888_to_565
from ak980.storage import Storage

REAL_LAYOUT = ROOT / "layouts" / "rgb-keyboard.xml"


class FakeDevice:
    """Эмулирует клавиатуру: запоминает 65-байтные отчёты, на GetFeature отвечает ACK."""

    def __init__(self, ack=1, fail_sends=0, short=False):
        self.sent, self.ack, self.fail, self.short = [], ack, fail_sends, short

    def send_feature_report(self, data):
        if self.fail > 0:
            self.fail -= 1
            return -1
        self.sent.append(bytes(data))
        return len(data)

    bad_sum = False

    def get_feature_report(self, rid, n):
        resp = [0] * 65
        resp[1], resp[2], resp[4] = 0x04, self.sent[-1][2], self.ack
        if self.sent[-1][2] == 0x02 and len(self.sent) > 3:       # commit: клавиатура возвращает сумму данных (как в вашем журнале)
            total = sum(sum(p[1:]) for p in self.sent[2:-1]) & 0xFFFF
            total = (total + (1 if self.bad_sum else 0)) & 0xFFFF
            resp[5], resp[6] = total & 0xFF, total >> 8
        return resp[1:] if self.short else resp

    def error(self):
        return "boom"


def kb_with(dev=None, **kw):
    sleeps = []
    t = Transport(dev if dev is not None else FakeDevice(), sleep=sleeps.append, **kw)
    return Keyboard(t), t.device, sleeps


# ---- пакеты: ожидаемые байты взяты из дизассемблера DeviceDriver.exe ---------------------------------
def test_wire_format_and_trailer_byte_order():
    pd = make_pdata(None, {0: 1}, trailer_at=14)
    assert pd[14:16] == b"\xAA\x55"                 # mov word 0x55AA на x86 = AA 55, а не 55 AA как в спецификации
    w = wire(pd)
    assert len(w) == 65 and w[0] == 0 and w[15:17] == b"\xAA\x55"
    with pytest.raises(ValueError):
        wire(b"\x00" * 10)


def test_handshake_commit_exit_have_no_trailer():
    for op in (Op.HANDSHAKE, Op.COMMIT, Op.EXIT):
        pd = make_pdata(op)
        assert pd[:2] == bytes((4, op)) and set(pd[2:]) == {0}


def test_light_session_matches_original():
    kb, dev, sleeps = kb_with()
    kb.set_light(mode=11, rgb=(1, 2, 3), brightness=5, speed=3, direction=1, colorful=True)
    pd = [p[1:] for p in dev.sent]
    assert [p[1] for p in pd[:2]] + [pd[3][1], pd[4][1]] == [0x18, 0x13, 0x02, 0xF0]
    assert pd[1][8] == 1                              # заголовок 04 13 ... [8]=1
    data = pd[2]
    assert data[0] == 11 and data[1:4] == bytes((1, 2, 3))
    assert (data[8], data[9], data[10], data[11]) == (1, 5, 3, 1)
    assert data[14:16] == b"\xAA\x55" and len(dev.sent) == 5


def test_light_validation():
    kb, _, _ = kb_with()
    for bad in [dict(mode=200), dict(brightness=6), dict(speed=6), dict(direction=4)]:
        args = dict(mode=1, rgb=(0, 0, 0), brightness=0, speed=0, direction=0) | bad
        with pytest.raises(ValueError):
            kb.set_light(**args)


def test_settings_packet():
    kb, dev, _ = kb_with()
    kb.set_settings(lock_alttab=True, lock_altf4=False, lock_win=True, fn_switch=1, sleep=2, respond=3)
    pd = [p[1:] for p in dev.sent]
    assert [p[1] for p in pd[:2]] == [0x18, 0x17] and pd[1][2] == 1 and pd[1][8] == 1
    d = pd[2]
    assert d[1] == 1 and (d[2], d[3], d[4]) == (1, 0, 1)    # [2]=Alt+Tab [3]=Alt+F4 [4]=Win
    assert (d[5], d[6], d[8]) == (1, 2, 3) and d[62:64] == b"\xAA\x55"
    assert pd[3][1] == 0x02 and len(pd) == 4                # без exit, как в оригинале
    with pytest.raises(ValueError):
        kb.set_settings(lock_alttab=0, lock_altf4=0, lock_win=0, fn_switch=0, sleep=4, respond=0)


def test_time_packet_layout():
    kb, dev, _ = kb_with()
    kb.sync_time(dt.datetime(2026, 10, 30, 14, 5, 59), slot=1)    # пятница
    d = dev.sent[2][1:]
    assert d[0] == 0 and d[1] == 1 and d[2] == 0x5A
    assert list(d[3:9]) == [26, 10, 30, 14, 5, 59] and d[10] == 5 and d[62:64] == b"\xAA\x55"
    assert dev.sent[1][2] == Op.TIME and dev.sent[1][9] == 1


def test_keymap_blob_and_session():
    blob = build_keymap_blob({1: entry_key(0x29), 142: entry_key(0x04)})
    assert len(blob) == BLOB_LEN == 576
    assert blob[4:8] == bytes((2, 0, 0x29, 0)) and blob[-2:] == b"\xAA\x55"
    with pytest.raises(ValueError):
        build_keymap_blob({143: entry_key(1)})
    for layer, op in ((0, 0x11), (1, 0x27)):
        kb, dev, _ = kb_with()
        kb.set_keymap({1: entry_key(0x29)}, layer)
        assert [p[2] for p in dev.sent[:2]] == [0x18, op] and dev.sent[1][9] == 9     # [8]=9 пакетов
        blocks = dev.sent[2:11]
        assert len(blocks) == 9 and b"".join(b[1:] for b in blocks)[:8] == bytes(4) + bytes((2, 0, 0x29, 0))
        assert [p[2] for p in dev.sent[11:]] == [0x02, 0xF0]


def test_userlight_blob_and_session():
    blob = build_userlight_blob({5: (255, 128, 1)})
    assert blob[20:24] == bytes((5, 255, 128, 1)) and blob[-2:] == b"\xAA\x55"
    kb, dev, _ = kb_with()
    kb.set_userlight({5: (255, 0, 0)}, activate=True, brightness=4)
    ops = [p[2] for p in dev.sent]
    assert ops[:2] == [0x18, 0x23] and dev.sent[1][9] == 9
    assert ops[11:14] == [0x02, 0xF0, 0x18]               # затем сессия активации режима 0x80
    activate = dev.sent[-3][1:]
    assert activate[0] == 0x80 and activate[9] == 4 and activate[14:16] == b"\xAA\x55"


def test_entry_encoding():
    assert entry_key(0x06, 0x01) == bytes((2, 1, 6, 0))                  # Ctrl+C
    assert entry_key(0xE0) == bytes((2, 1, 0, 0)) and entry_key(0xE7) == bytes((2, 0x80, 0, 0))
    assert entry_media(0xCD) == bytes((3, 0xCD, 0, 0))
    assert entry_mouse(MOUSE["ПКМ"]) == bytes((1, 1, 2, 0))
    assert modifier_mask(0xE2) == 4 and modifier_mask(0x29) == 0x29


@pytest.mark.skipif(not REAL_LAYOUT.exists(), reason="нужен layouts/rgb-keyboard.xml")
def test_real_layout_default_keymap():
    lay = parse_layout(REAL_LAYOUT)
    assert len(lay.keys) == 97 and lay.led_count == 123 and lay.cmd_delay_ms == 35
    table = build_table(lay, {})
    assert len(table) == 97
    by_name = {k.name: k for k in lay.keys}
    assert table[by_name["Esc"].key_index] == entry_key(0x29)
    assert table[by_name["Fn"].key_index] == ENTRY_FN
    assert table[by_name["Ctrl_L"].key_index] == bytes((2, 1, 0, 0))
    assert max(table) <= MAX_ENTRY_INDEX
    assert len(build_table(lay, {}, layer=1)) == 0                       # FN: заводские значения неизвестны
    assert build_table(lay, {5: entry_media(0xE2)}, layer=1) == {5: entry_media(0xE2)}


# ---- транспорт ------------------------------------------------------------------------------------------
def test_delays_single_and_blob():
    kb, dev, sleeps = kb_with()
    kb.t.send_packet(make_pdata(Op.HANDSHAKE))
    assert sleeps == [0.035, 0.035]                       # перед SetFeature и перед GetFeature
    kb.t.send_packet(make_pdata(Op.HANDSHAKE), wait=False)
    assert sleeps[2:] == [0.035]
    del sleeps[:]
    kb.t.send_blob(bytes(576))
    assert len(sleeps) == 1 + 9                           # старт + пауза после каждого из 9 блоков


def test_blob_retries_then_gives_up():
    kb, dev, _ = kb_with(FakeDevice(fail_sends=3))
    assert kb.t.send_blob(bytes(64)).ok and len(dev.sent) == 1           # 3 сбоя, повтор помогает
    kb, dev, _ = kb_with(FakeDevice(fail_sends=99))
    res = kb.t.send_blob(bytes(64))
    assert not res.ok and "Блок 1" in res.error


def test_nak_and_errors():
    kb, _, _ = kb_with(FakeDevice(ack=0))
    with pytest.raises(ProtocolError, match="ACK"):
        kb.handshake()
    kb, _, _ = kb_with(FakeDevice(fail_sends=1))
    with pytest.raises(ProtocolError, match="boom"):
        kb.handshake()
    k2 = Keyboard(Transport(None, sleep=lambda _s: None))
    with pytest.raises(ProtocolError, match="не подключено"):
        k2.handshake()
    k3 = Keyboard(Transport(None, dry_run=True, sleep=lambda _s: None))
    k3.set_light(1, (0, 0, 0), 0, 0, 0)                   # dry-run без устройства


def test_ack_with_and_without_report_id():
    full = bytes([0, 4, 0x18, 0, 1] + [0] * 60)
    assert is_ack(normalize_response(full)) and is_ack(normalize_response(full[1:]))
    kb, _, _ = kb_with(FakeDevice(short=True))
    kb.handshake()


def test_wait_ack_disabled():
    kb, _, sleeps = kb_with(FakeDevice(ack=0), wait_ack=False)
    kb.handshake()
    assert len(sleeps) == 1


# ---- RGB565 (08_TEST_CASES 2.x) ----------------------------------------------------------------------------
def test_rgb565_values_and_order():
    assert [rgb888_to_565(*c) for c in [(255, 255, 255), (0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255)]] == \
        [0xFFFF, 0, 0xF800, 0x07E0, 0x001F]
    for color, expected in [((255, 0, 0), b"\x00\xf8"), ((0, 255, 0), b"\xe0\x07"), ((0, 0, 255), b"\x1f\x00")]:
        data = image_to_rgb565(Image.new("RGB", (10, 10), color))
        assert len(data) == FRAME_BYTES == 64800 and data[:2] == expected


def test_gif_frames(tmp_path):
    frames = [Image.new("RGB", (32, 32), c) for c in [(255, 0, 0), (0, 255, 0), (0, 0, 255)]]
    p = tmp_path / "a.gif"
    frames[0].save(p, save_all=True, append_images=frames[1:], duration=[50, 60, 70], loop=0)
    got = load_frames(p)
    assert [f.delay_ms for f in got] == [50, 60, 70] and got[1].data[:2] == b"\xe0\x07"


def test_gif_too_many_frames(tmp_path):
    imgs = [Image.new("RGB", (4, 4), (i, 255 - i, 0)) for i in range(MAX_FRAMES + 1)]
    p = tmp_path / "big.gif"
    imgs[0].save(p, save_all=True, append_images=imgs[1:], duration=10)
    with pytest.raises(ValueError):
        load_frames(p)


# ---- раскладка / БД / устройства ---------------------------------------------------------------------------
def test_layout_errors_and_fallback(tmp_path):
    bad = tmp_path / "bad.xml"
    bad.write_text("<a/>")
    with pytest.raises(LayoutError):
        parse_layout(bad)
    assert len(fallback_layout().keys) == 114 and fallback_layout().is_fallback


def test_storage_roundtrip():
    s = Storage(":memory:")
    tables = s.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    assert len(tables) == 15                              # 14 таблиц оригинала + t_keymap_raw
    s.save_light(7, 4, 2, 1, (10, 20, 30), True)
    s.save_light(8, 3, 1, 0, (1, 2, 3))
    assert s.load_light() == dict(mode=8, brightness=3, speed=1, direction=0, color=(1, 2, 3), colorful=False)
    s.save_userlight({1: (255, 0, 0), 5: (0, 1, 2)})
    assert s.load_userlight() == {1: (255, 0, 0), 5: (0, 1, 2)}
    s.save_config({"sleep_time": 2, "disable_win": 1})
    assert s.load_config()["sleep_time"] == "2" and s.load_config()["fn_switch"] == "0"
    s.save_keymap(1, {5: b"\x03\xe2\x00\x00"})
    assert s.load_keymap(1) == {5: b"\x03\xe2\x00\x00"} and s.load_keymap(0) == {}


def test_enumerate_prefers_spec_interface():
    class H:
        @staticmethod
        def enumerate(vid, pid):
            if (vid, pid) == (0x0C45, 0xFEFE):
                return [dict(path=b"a", interface_number=1, usage_page=0xFF00, usage=1, product_string="D"),
                        dict(path=b"b", interface_number=3, usage_page=0xFF13, usage=1, product_string="D")]
            return []
    devs = enumerate_devices(H)
    assert [d.path for d in devs] == [b"b", b"a"] and devs[0].matches_spec and not devs[1].matches_spec


# ======================= 2.4G: 33-байтный канал (0x44F5F0 и двойники) =======================
from ak980.protocol import (RawOp, blob_frames, classify_caps, config_frame, connect, echo_ok, frame_checksum,
                            make_frame, usable, DeviceInfo, MODES)


class FakeRawDevice:
    """Эмулирует приёмник: write принимает 33 байта, read возвращает эхо [опкод, длина, sub, ...] (32 байта)."""

    def __init__(self, echo=True, with_report_id=False, fail_writes=0, bad_echo=False):
        self.frames, self.echo, self.rid, self.fail, self.bad = [], echo, with_report_id, fail_writes, bad_echo
        self.closed = False

    def write(self, data):
        if self.fail > 0:
            self.fail -= 1
            return -1
        self.frames.append(bytes(data))
        return len(data)

    def read(self, n, timeout=0):
        if not self.echo or not self.frames:
            return []
        f = self.frames[-1]
        body = bytes((f[1] ^ 0xFF if self.bad else f[1], f[2], f[3])) + bytes(29)
        return list(b"\x00" + body) if self.rid else list(body)

    def send_feature_report(self, data):
        return -1                      # у приёмника feature-отчётов нет (как на вашей клавиатуре)

    def error(self):
        return "Неверная функция"

    def close(self):
        self.closed = True


def raw_kb(dev=None, **kw):
    sleeps = []
    t = Transport(dev if dev is not None else FakeRawDevice(), sleep=sleeps.append, **kw)
    t.mode = "raw"
    return Keyboard(t), t.device, sleeps


def test_frame_layout_and_checksum():
    f = make_frame(0x05, 0x10, 0, bytes((0x0B, 0xFF)))
    assert len(f) == 33 and f[0] == 0 and f[1:4] == bytes((5, 0x10, 0)) and f[4:6] == bytes((0x0B, 0xFF))
    assert f[32] == frame_checksum(f) == (0x05 + 0x10 + 0x0B + 0xFF) & 0xFF
    with pytest.raises(ValueError):
        make_frame(1, 1, 0, bytes(29))


def test_config_frames_are_wired_fields_shifted_by_four():
    # свет: данные [0]=режим -> байт 4 кадра; RGB -> 5..7; colorful/яркость/скорость/направление -> 12..15; трейлер 18..19
    f = config_frame(RawOp.LIGHT, {0: 11, 1: 1, 2: 2, 3: 3, 8: 1, 9: 5, 10: 3, 11: 1})
    assert f[1:4] == bytes((0x05, 0x10, 0))
    assert f[4] == 11 and f[5:8] == bytes((1, 2, 3)) and list(f[12:16]) == [1, 5, 3, 1] and f[18:20] == b"\xAA\x55"
    # настройки: [6]=Alt+Tab [7]=Alt+F4 [8]=Win [9]=fn [10]=sleep [12]=отклик, [5]=1
    kb, dev, _ = raw_kb()
    kb.set_settings(lock_alttab=True, lock_altf4=False, lock_win=True, fn_switch=1, sleep=2, respond=3)
    s = dev.frames[0]
    assert s[1:4] == bytes((0x07, 0x10, 0)) and s[5] == 1 and list(s[6:9]) == [1, 0, 1]
    assert (s[9], s[10], s[12]) == (1, 2, 3) and s[18:20] == b"\xAA\x55" and s[32] == frame_checksum(s)


def test_raw_light_time_and_activation():
    kb, dev, _ = raw_kb()
    kb.set_light(11, (255, 0, 0), 5, 3, 0, True)
    assert dev.frames[0][1] == 0x05 and dev.frames[0][4] == 11 and len(dev.frames) == 1     # один кадр, без сессии
    kb.sync_time(dt.datetime(2026, 10, 30, 14, 5, 59), slot=1)
    t = dev.frames[1]
    assert t[1] == 0x0C and list(t[5:13]) == [1, 0x5A, 26, 10, 30, 14, 5, 59] and t[14] == 5
    kb.activate_userlight(4)
    a = dev.frames[2]
    assert a[1] == 0x05 and a[4] == 0x80 and a[13] == 4 and a[18:20] == b"\xAA\x55"


def test_raw_keymap_chunks():
    entries = {1: entry_key(0x29), 142: entry_key(0x04)}
    for layer, op in ((0, 0x10), (1, 0x12)):
        kb, dev, sleeps = raw_kb()
        kb.set_keymap(entries, layer)
        assert len(dev.frames) == 21 and all(f[1] == op for f in dev.frames)
        assert [f[2] for f in dev.frames] == [28] * 20 + [16] and [f[3] for f in dev.frames] == list(range(21))
        data = b"".join(f[4:4 + f[2]] for f in dev.frames)
        assert data == build_keymap_blob(entries) and all(f[32] == frame_checksum(f) for f in dev.frames)
        assert sleeps.count(0.002) == 20                      # пауза 2 мс между кадрами


def test_raw_userlight_order_and_chunks():
    kb, dev, _ = raw_kb()
    kb.set_userlight({5: (255, 0, 0)}, activate=True, brightness=4)
    assert dev.frames[0][1] == 0x05 and dev.frames[0][4] == 0x80          # сначала активация режима
    chunks = dev.frames[1:]
    assert len(chunks) == 21 and all(f[1] == 0x14 for f in chunks)
    assert b"".join(f[4:4 + f[2]] for f in chunks) == build_userlight_blob({5: (255, 0, 0)})


def test_raw_echo_and_errors():
    kb, dev, sleeps = raw_kb()
    kb.handshake()
    assert dev.frames[0][1] == 0x02 and sleeps[:1] == [0.005]            # пауза 5 мс перед чтением эха
    raw_kb(FakeRawDevice(with_report_id=True))[0].handshake()            # эхо с Report ID тоже принимается
    with pytest.raises(ProtocolError, match="эха"):
        raw_kb(FakeRawDevice(echo=False))[0].handshake()
    with pytest.raises(ProtocolError, match="эха"):
        raw_kb(FakeRawDevice(bad_echo=True))[0].handshake()
    kb, dev, sleeps = raw_kb(FakeRawDevice(fail_writes=1))
    kb.handshake()                                                        # одна повторная запись через 10 мс
    assert 0.010 in sleeps and len(dev.frames) == 1
    with pytest.raises(ProtocolError, match="Неверная функция"):
        raw_kb(FakeRawDevice(fail_writes=2))[0].handshake()
    kb, _, _ = raw_kb(FakeRawDevice(echo=False), wait_ack=False)
    kb.handshake()                                                        # без проверки эха
    assert echo_ok(make_frame(2, 0, 0), bytes((2, 0, 0)))

    # 2.4G wake-retry: первый пинг без эха будит радиоканал, второй отвечает -> handshake успешен
    class WakeupRawDevice(FakeRawDevice):
        def read(self, n, timeout=0):
            if timeout <= 1:
                return []
            if len(self.frames) == 1:
                return []
            return super().read(n, timeout)

    wkb, wdev, wsleeps = raw_kb(WakeupRawDevice())
    wkb.handshake()
    assert len(wdev.frames) == 2 and 0.100 in wsleeps

    # То же для 2.4G-подсветки: первый кадр 0x05 без эха автоматически повторяется и применяется с 1-й команды
    lkb, ldev, lsleeps = raw_kb(WakeupRawDevice())
    lkb.set_light(4, (0, 255, 127), 5, 0, 0, False)
    assert len(ldev.frames) == 2 and ldev.frames[0][1] == 0x05 and 0.100 in lsleeps


def test_exit_session_only_for_usb():
    kb, dev, _ = kb_with()
    kb.exit_session()
    assert dev.sent[0][2] == 0xF0
    kb, dev, _ = raw_kb()
    kb.exit_session()
    assert dev.frames == []


# ---- выбор интерфейса по возможностям коллекции (0x44FA70) ----
def _info(mi, up, caps, mode=1):
    return DeviceInfo(f"p{mi}{up}".encode(), MODES[mode], mi, up, 0x61, "AJAZZ", caps)


def test_classify_caps():
    assert classify_caps(dict(input=0, output=0, feature=65)) == "feature"
    assert classify_caps(dict(input=33, output=33, feature=0)) == "raw"
    assert classify_caps(dict(input=0, output=0x1001, feature=0)) == "screen"
    assert classify_caps(dict(input=9, output=2, feature=0)) == "other" and classify_caps(None) is None


def test_usable_uses_caps_or_vendor_pages():
    kbd = _info(0, 1, dict(input=9, output=2, feature=0))
    raw = _info(3, 0xFF60, dict(input=33, output=33, feature=0))
    assert usable([kbd, raw]) == [raw] and usable([kbd, raw], include_all=True) == [kbd, raw]
    nocaps = [_info(0, 1, None), _info(3, 0xFF60, None), _info(2, 0xFFFF, None)]
    assert [i.interface for i in usable(nocaps)] == [3, 2]               # без caps — только вендорские страницы


def test_connect_picks_raw_channel_like_your_dongle():
    """Ваш случай: feature-отчёты не работают нигде, рабочий канал — 33 байта на MI_03."""
    dead = _info(4, 0xFF60, None)                                         # не откликается
    good = _info(3, 0xFF60, dict(input=33, output=33, feature=0))
    devs = {good.path: FakeRawDevice(), dead.path: FakeRawDevice(echo=False)}
    t = Transport(sleep=lambda _s: None)
    info, kind = connect(t, [dead, good], open_fn=lambda i: devs[i.path])
    assert info is good and kind == "raw" and t.mode == "raw" and t.device is devs[good.path]


def test_connect_without_caps_tries_raw_first_for_dongle_and_reports_errors():
    nocaps = _info(3, 0xFF60, None)                                       # приёмник: сначала 33-байтный протокол
    dev = FakeRawDevice()
    t = Transport(sleep=lambda _s: None)
    assert connect(t, [nocaps], open_fn=lambda i: dev)[1] == "raw"
    wired = _info(0, 0xFF00, None, mode=0)                                # USB: сначала feature
    t = Transport(sleep=lambda _s: None)
    assert connect(t, [wired], open_fn=lambda i: FakeDevice())[1] == "feature"
    t = Transport(sleep=lambda _s: None)
    bad = FakeRawDevice(echo=False)
    with pytest.raises(ProtocolError) as exc:
        connect(t, [nocaps], open_fn=lambda i: bad)
    assert "[raw]" in str(exc.value) and "[feature]" in str(exc.value) and bad.closed and t.device is None
    with pytest.raises(ProtocolError, match="не найдено"):
        connect(Transport(), [])


# ---- контрольная сумма из ответа на commit (проверено по журналу реальной клавиатуры) ----
def test_commit_checksum_logged():
    log = []
    dev = FakeDevice()
    kb = Keyboard(Transport(dev, sleep=lambda _s: None, log=log.append))
    kb.set_light(11, (255, 0, 0), 5, 3, 0, False)
    assert any("✓ контрольная сумма устройства совпала (0x0211)" in m for m in log)    # ровно как в журнале: 11 02
    log.clear()
    dev.bad_sum = True
    kb.set_light(11, (255, 0, 0), 5, 3, 0, False)
    assert any("⚠ контрольная сумма НЕ совпала" in m for m in log)
    log.clear()
    kb.set_userlight({5: (255, 0, 0)}, activate=False)
    assert any("для блобов формат не подтверждён" in m for m in log)


def test_real_device_sums_from_user_log():
    for hexs, total in (("0B FF 00 00 00 00 00 00 00 05 03 00 00 00 AA 55", 0x0211),
                        ("0B FF 80 00 00 00 00 00 00 05 03 00 00 00 AA 55", 0x0291),
                        ("0C FF 80 00 00 00 00 00 00 05 03 00 00 00 AA 55", 0x0292)):
        assert sum(bytes.fromhex(hexs)) == total


def test_write_timeout_message_is_actionable():
    class Timeout(FakeRawDevice):
        def write(self, data):
            raise OSError("hid_write/WaitForSingleObject: (0x000003E5) Протекает наложенное событие ввода/вывода.")
    kb, _, _ = raw_kb(Timeout())
    with pytest.raises(ProtocolError, match="клавиатура спит или не в режиме 2.4G"):
        kb.handshake()


# ======================= загрузка на экран (0x422920) =======================
from ak980.rgb565 import Frame
from ak980.screen import CHUNK, HEAD_LEN, build_stream, chunk_count, delay_byte, upload_screen
from ak980.protocol import find_screen_device


class FakeScreenDev:
    def __init__(self, fail_at=None, error_text=""):
        self.reports, self.reads, self.fail_at, self.error_text = [], 0, fail_at, error_text

    def write(self, data):
        if self.fail_at is not None and len(self.reports) == self.fail_at:
            return -1
        self.reports.append(bytes(data))
        return len(data)

    def error(self):
        return self.error_text

    def read(self, n, timeout=0):
        self.reads += 1
        return []


def frames(n, delay=80):
    return [Frame(bytes([i % 251]) * 64800, delay) for i in range(n)]


def test_screen_stream_layout():
    st = build_stream(frames(60))
    assert len(st) % CHUNK == 0 and len(st) // CHUNK == chunk_count(60) == 950
    assert st[0] == 60 and list(st[1:61]) == [40] * 60                     # 80 мс -> 40 (единицы по 2 мс)
    assert set(st[61:HEAD_LEN]) == {0xFF}                                  # остаток заголовка — 0xFF, не нули
    assert st[HEAD_LEN:HEAD_LEN + 64800] == bytes(64800)                   # кадр 0 сразу после заголовка
    assert st[HEAD_LEN + 64800:HEAD_LEN + 2 * 64800] == b"\x01" * 64800
    assert set(st[HEAD_LEN + 60 * 64800:]) == {0xFF}                       # хвост последней порции — 0xFF
    assert [delay_byte(x) for x in (0, 1, 3, 80, 510, 5000)] == [1, 1, 1, 40, 255, 255]
    with pytest.raises(ValueError):
        build_stream([])
    with pytest.raises(ValueError):
        build_stream(frames(141))
    with pytest.raises(ValueError):
        build_stream([Frame(b"x", 10)])


def test_screen_upload_session():
    kb, dev, sleeps = kb_with()
    screen = FakeScreenDev()
    progress = []
    n = upload_screen(kb, screen, frames(3), slot=1, progress=progress.append)
    assert n == chunk_count(3) == 48
    ops = [p[2] for p in dev.sent]
    assert ops == [0x18, 0x72, 0x02]                                        # handshake -> заголовок -> commit
    hdr = dev.sent[1][1:]
    assert hdr[2] == 1 and hdr[8] == 48 and hdr[9] == 0                      # слот и uint16 LE числа порций (48 = 0x0030)
    assert len(screen.reports) == 48 and screen.reads == 48
    assert all(len(r) == 4097 and r[0] == 0 for r in screen.reports)        # Report ID 0 + 4096 байт
    assert b"".join(r[1:] for r in screen.reports) == build_stream(frames(3))
    assert progress[-1] == 100 and progress == sorted(progress)


def test_screen_chunk_count_uint16_le_like_original():
    kb, dev, _ = kb_with()
    upload_screen(kb, FakeScreenDev(), frames(60), progress=None)
    assert dev.sent[1][9] == 0xB6 and dev.sent[1][10] == 0x03                # 950 = 0x03B6 -> байт 8=0xB6, байт 9=0x03


def test_screen_cancel_and_errors_do_not_commit():
    kb, dev, _ = kb_with()
    calls = []
    with pytest.raises(ProtocolError, match="Отменено"):
        upload_screen(kb, FakeScreenDev(), frames(2), cancelled=lambda: calls.append(1) or len(calls) > 5)
    assert [p[2] for p in dev.sent] == [0x18, 0x72]                         # commit не отправлен
    kb, dev, _ = kb_with()
    with pytest.raises(ProtocolError, match="Порция 4/.*WaitForSingleObject"):
        upload_screen(kb, FakeScreenDev(fail_at=3, error_text="WaitForSingleObject: 0x000003E5"), frames(2))
    assert 0x02 not in [p[2] for p in dev.sent]
    kb, dev, _ = kb_with()
    timeouts = []

    class CancellableScreenDev(FakeScreenDev):
        def write_screen(self, data, timeout_ms=None, cancelled=None):
            timeouts.append(timeout_ms)
            return super().write(data)

    upload_screen(kb, CancellableScreenDev(), frames(1))
    assert timeouts[0] == 60_000 and all(t == 15_000 for t in timeouts[1:])
    kb, _, _ = raw_kb()
    with pytest.raises(ProtocolError, match="только по USB"):
        upload_screen(kb, FakeScreenDev(), frames(1))


def test_screen_dry_run_needs_no_device():
    t = Transport(None, dry_run=True, sleep=lambda _s: None)
    assert upload_screen(Keyboard(t), None, frames(1)) == chunk_count(1)


def test_find_screen_device_by_caps():
    from ak980.protocol import open_screen_device

    wired = DeviceInfo(b"w", MODES[0], 3, 0xFF13, 1, "AK980 PRO", dict(input=65, output=65, feature=65))
    scr = DeviceInfo(b"s", MODES[0], 4, 0xFF14, 1, "AK980 PRO", dict(input=65, output=0x1001, feature=0))
    other_pid = DeviceInfo(b"x", MODES[1], 4, 0xFF14, 1, "dongle", dict(input=65, output=0x1001, feature=0))
    assert find_screen_device([wired, other_pid, scr], wired) is scr
    assert find_screen_device([wired, other_pid], wired) is None
    sentinel = object()
    assert open_screen_device(scr, open_fn=lambda _info: sentinel) is sentinel
    if sys.platform == "win32":
        missing = DeviceInfo(rb"\\?\hid#vid_0000&pid_0000#missing", MODES[0], 4, 0xFF14, 1, "x",
                             dict(input=65, output=0x1001, feature=0))
        with pytest.raises(ProtocolError, match="канал экрана"):
            open_screen_device(missing)


def test_raw_read_uses_full_33_bytes_and_drains_stale():
    from ak980.protocol import RAW_LEN

    class StaleRawDevice(FakeRawDevice):
        def __init__(self):
            super().__init__(with_report_id=True)
            self.read_sizes = []
            self.stale = [list(b"\x00\x02\x00\x00" + bytes(29))]

        def read(self, n, timeout=0):
            self.read_sizes.append((n, timeout))
            if timeout <= 1 and self.stale:
                return self.stale.pop(0)
            if timeout <= 1:
                return []
            return super().read(n, timeout)

    dev = StaleRawDevice()
    kb, _, _ = raw_kb(dev)
    kb.set_light(11, (255, 0, 0), 5, 3, 0, False)
    assert all(n == RAW_LEN for n, _ in dev.read_sizes)
    assert dev.stale == []


def test_usb_mid_session_failure_sends_exit():
    class CommitNakDevice(FakeDevice):
        def get_feature_report(self, rid, n):
            resp = [0] * 65
            op = self.sent[-1][2]
            resp[1], resp[2], resp[4] = 0x04, op, 0 if op == Op.COMMIT else 1
            return resp

    dev = CommitNakDevice()
    kb, _, _ = kb_with(dev)
    with pytest.raises(ProtocolError, match="ACK"):
        kb.set_light(11, (1, 2, 3), 5, 3, 0, False)
    assert [p[2] for p in dev.sent] == [Op.HANDSHAKE, Op.LIGHT, 1, Op.COMMIT, Op.EXIT]


def test_session_lock_prevents_interleaving():
    import threading
    import time

    dev = FakeDevice()
    t = Transport(dev, delay_ms=1, sleep=lambda _s: time.sleep(0.002))
    kb = Keyboard(t)
    t1 = threading.Thread(target=lambda: kb.set_light(11, (1, 2, 3), 5, 3, 0, False))
    t2 = threading.Thread(target=lambda: kb.set_settings(
        lock_alttab=False, lock_altf4=False, lock_win=False, fn_switch=0, sleep=0, respond=0))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    ops = [p[2] for p in dev.sent]
    assert ops in (
        [0x18, 0x13, 1, 0x02, 0xF0, 0x18, 0x17, 1, 0x02],
        [0x18, 0x17, 1, 0x02, 0x18, 0x13, 1, 0x02, 0xF0],
    )


def test_storage_userlight_brightness_and_clamping():
    s = Storage(":memory:")
    s.save_userlight({1: (10, 20, 30)}, brightness=2)
    assert s.load_userlight() == {1: (10, 20, 30)}
    assert s.load_userlight_brightness() == 2
    s.save_light(99, 99, -5, 9, (1, 2, 3), True)
    loaded = s.load_light()
    assert (loaded["mode"], loaded["brightness"], loaded["speed"], loaded["direction"]) == (19, 5, 0, 3)


def test_read_userlight_and_system_keys():
    from ak980.keymap import describe
    from ak980.protocol import SYSTEM_KEYS, entry_system, parse_userlight_blob

    blob = build_userlight_blob({1: (10, 20, 30), 5: (255, 0, 128)})
    assert parse_userlight_blob(blob) == {1: (10, 20, 30), 5: (255, 0, 128)}

    class ReadUserlightDev(FakeDevice):
        def __init__(self, blob_bytes):
            super().__init__()
            self.blob_bytes = blob_bytes
            self.block_idx = 0
            self.acked_for = 0

        def get_feature_report(self, rid, n):
            if self.acked_for < len(self.sent):
                self.acked_for = len(self.sent)
                return [0, 4, self.sent[-1][2], 0, 1] + [0] * 60
            chunk = self.blob_bytes[self.block_idx * 64:(self.block_idx + 1) * 64]
            self.block_idx += 1
            return [0] + list(chunk)

    kb, dev, _ = kb_with(ReadUserlightDev(blob))
    colors = kb.read_userlight()
    assert colors == {1: (10, 20, 30), 5: (255, 0, 128)}
    assert [p[2] for p in dev.sent] == [Op.HANDSHAKE, Op.READ_USERLIGHT, Op.EXIT]

    calc = entry_system(SYSTEM_KEYS["Калькулятор"])
    assert calc == bytes((3, 0x92, 0x01, 0))
    assert "Калькулятор" in describe(calc)


def test_rgb565_fit_modes():
    img = Image.new("RGB", (100, 100), (255, 0, 0))
    contain = image_to_rgb565(img, fit="contain")
    cover = image_to_rgb565(img, fit="cover")
    assert len(contain) == FRAME_BYTES and len(cover) == FRAME_BYTES
    # В режиме contain по краям (0, 0) чёрная рамка 0x0000, в cover — красный 0xF800 (LE: 00 F8)
    assert contain[:2] == b"\x00\x00" and cover[:2] == b"\x00\xf8"


def test_storage_profiles_and_export_import():
    s = Storage(":memory:")
    p2 = s.create_profile("Игровой")
    assert s.active_profile() == p2
    s.save_light(12, 4, 2, 1, (10, 20, 30), False, profile=p2)
    s.save_userlight({3: (1, 2, 3)}, profile=p2, brightness=4)
    s.save_keymap(0, {1: entry_key(0x29)}, profile=p2)
    exported = s.export_profile(p2)
    assert exported["name"] == "Игровой" and exported["light"]["mode"] == 12
    s.set_active_profile(1)
    s.import_profile(exported, profile=1)
    assert s.load_light(1)["mode"] == 12
    assert s.load_userlight(1) == {3: (1, 2, 3)} and s.load_userlight_brightness(1) == 4
    assert s.load_keymap(0, 1) == {1: entry_key(0x29)}
    assert s.delete_profile(p2) == 1


def test_macro_blob_usb_and_24g_match_original():
    from ak980.keymap import describe
    from ak980.protocol import (
        MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP, MACRO_ACT_MOUSE_DOWN, MACRO_ACT_MOUSE_UP,
        MACRO_DIR_BYTES, MACRO_EMPTY_SLOT, MacroStep, build_macro_frames, build_macro_raw,
        build_macro_usb_blob, entry_macro, vk_to_hid,
    )

    assert vk_to_hid(0x41) == 0x04 and vk_to_hid(0x2C) == 0x46 and vk_to_hid(0xA2) == 0xE0

    steps = [
        MacroStep(MACRO_ACT_KEY_DOWN, 0x04, 5),      # A down, 5 мс -> зажмётся до 10 мс (0x0A)
        MacroStep(MACRO_ACT_KEY_UP, 0x04, 300),      # A up, 300 мс (0x012C)
        MacroStep(MACRO_ACT_MOUSE_DOWN, 3, 20),      # ПКМ down -> код 0x02
        MacroStep(MACRO_ACT_MOUSE_UP, 2, 15),        # СКМ up -> код 0x04
    ]
    raw = build_macro_raw([[], steps])
    assert len(raw) == MACRO_DIR_BYTES + 8 + 4 * 8 == 440
    assert raw[0:4] == MACRO_EMPTY_SLOT
    assert raw[4:8] == bytes((0x90, 0x01, 0x00, 0x00))
    assert raw[400:408] == bytes((8, 0, 0, 0, 0, 0, 0, 0))
    assert raw[408:440] == bytes((
        0, 0, 0x04, 0xB0,  10, 0, 0, 0x50,
        0, 0, 0x04, 0x30,  0x2C, 0x01, 0, 0x50,
        0, 0, 0x02, 0x90,  20, 0, 0, 0x50,
        0, 0, 0x04, 0x10,  15, 0, 0, 0x50,
    ))

    # USB: 440 = 6*64 + 56 (rem != 0) -> 6 + 2 = 8 пакетов = 512 Б, AA 55 в конце
    pkts, blob = build_macro_usb_blob(raw)
    assert pkts == 8 and len(blob) == 512 and blob[-2:] == b"\xAA\x55"
    kb, dev, _ = kb_with()
    kb.set_macros([[], steps])
    assert [p[2] for p in dev.sent[:2]] == [0x19, 0x15]
    assert dev.sent[1][9] == 8
    assert dev.sent[-1][2] == 0x02
    assert b"".join(p[1:] for p in dev.sent[2:-1]) == blob

    # 2.4G: 440 = 15*28 + 20 -> 15 + 2 = 17 кадров опкода 0x09, последний длиной 20, AA 55 в конце
    frames_24g = build_macro_frames(raw)
    assert len(frames_24g) == 17
    assert all(f[1] == 0x09 and f[3] == i for i, f in enumerate(frames_24g))
    assert all(f[2] == 28 for f in frames_24g[:-1])
    assert frames_24g[-1][2] == 20 and frames_24g[-1][30:32] == b"\xAA\x55"
    rkb, rdev, _ = raw_kb()
    rkb.set_macros([[], steps])
    assert rdev.frames == frames_24g

    # Граница rem == 0: USB 448 B -> 7+1=8 пакетов; 2.4G 420 B -> 15+1=16 кадров (последний len=0)
    raw_5_steps = build_macro_raw([[MacroStep(MACRO_ACT_KEY_DOWN, 0x04, 10)] * 5])  # 400 + 8 + 40 = 448
    assert build_macro_usb_blob(raw_5_steps)[0] == 8
    raw_1_5_steps = build_macro_raw([[MacroStep(MACRO_ACT_KEY_DOWN, 0x04, 10),
                                      MacroStep(MACRO_ACT_KEY_UP, 0x04, 10)]][:1])  # 400 + 8 + 16 = 424
    assert build_macro_frames(raw_1_5_steps)[-1][2] == 4
    raw_zero_rem = b"\x00" * (15 * 28)  # 420 B
    zf = build_macro_frames(raw_zero_rem)
    assert len(zf) == 16 and zf[-1][2] == 0 and zf[-1][30:32] == b"\xAA\x55"

    # Запись привязки макроса в раскладке
    e_rep = entry_macro(1, 1, 5)
    assert e_rep == bytes((6, 1, 1, 5))
    assert "Тест" in describe(e_rep, ["Первый", "Тест"]) and "×5" in describe(e_rep, ["Первый", "Тест"])
    assert entry_macro(0, 2, 99) == bytes((6, 0, 2, 0))


def test_storage_macro_crud_and_slot_reindexing():
    from ak980.protocol import MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP, MacroStep, entry_macro

    s = Storage(":memory:")
    m1 = s.create_macro("M1")
    m2 = s.create_macro("M2")
    m3 = s.create_macro("M3")
    s.save_macro_steps(m2, [MacroStep(MACRO_ACT_KEY_DOWN, 0x04, 25), MacroStep(MACRO_ACT_KEY_UP, 0x04, 30)])
    s.save_keymap(0, {10: entry_macro(1, 1, 3), 11: entry_macro(2, 0, 0)}, profile=1)

    assert len(s.load_macro_steps(m2)) == 2
    assert len(s.load_all_macro_steps()) == 3

    # Удаляем первый макрос (слот 0): слоты 1 и 2 в keymap должны сдвинуться на 0 и 1
    s.delete_macro(m1)
    assert s.load_keymap(0, 1) == {10: entry_macro(0, 1, 3), 11: entry_macro(1, 0, 0)}

    # Удаляем M2 (теперь слот 0): ключ 10 удаляется, ключ 11 сдвигается на слот 0
    s.delete_macro(m2)
    assert s.load_keymap(0, 1) == {11: entry_macro(0, 0, 0)}
    assert [mid for mid, _n, _c in s.list_macros()] == [m3]


def test_multikey_windows_shortcuts_hid_to_vk_and_example_xml():
    import xml.etree.ElementTree as ET
    from ak980.keymap import describe
    from ak980.protocol import (
        WINDOWS_SHORTCUTS, build_macro_raw, entry_key, entry_multikey, hid_to_vk, vk_to_hid,
    )

    assert entry_multikey([0xE0, 0xE1, 0x06]) == bytes((7, 0xE0, 0xE1, 0x06))
    assert entry_multikey([0x04, 0]) == bytes((7, 0x04, 0, 0))
    assert "Мульти-клавиша" in describe(entry_multikey([0xE0, 0x06]))
    with pytest.raises(ValueError):
        entry_multikey([])
    with pytest.raises(ValueError):
        entry_multikey([4, 5, 6, 7])

    assert len(WINDOWS_SHORTCUTS) == 8
    assert entry_key(WINDOWS_SHORTCUTS[0][2], WINDOWS_SHORTCUTS[0][1]) == bytes((2, 0x08, 0x07, 0))
    assert hid_to_vk(0xE0) == 0xA2 and vk_to_hid(hid_to_vk(0x46)) == 0x46

    xml_path = ROOT / "example_macro.xml"
    assert xml_path.is_file()
    tree = ET.parse(xml_path)
    info = tree.find("macroinfo")
    assert info is not None and info.attrib.get("times") == "1"
    items = info.findall("macroitems/item")
    assert len(items) == 8
    from ak980.protocol import MacroStep
    steps = [
        MacroStep(int(it.attrib["type"]),
                  vk_to_hid(int(it.attrib["value"])) if int(it.attrib["type"]) in (2, 3) else int(it.attrib["value"]),
                  int(it.attrib["delay_time"]))
        for it in items
    ]
    assert len(build_macro_raw([steps])) == 400 + 8 + 8 * 8
