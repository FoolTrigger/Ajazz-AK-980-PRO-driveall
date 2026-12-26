"""Протокол AJAZZ AK980, восстановленный из DeviceDriver.exe (Beta 1.0.0.6).

Что здесь ПОДТВЕРЖДЕНО дизассемблированием оригинала (адреса — виртуальные адреса в DeviceDriver.exe):
  * Транспорт: HID Feature Report, 65 байт = Report ID 0x00 + 64 байта pData (SendPacket 0x44EED0).
  * Любая операция — «сессия»: handshake 04 18 -> заголовок 04 <op> -> данные -> commit 04 02 [-> exit 04 F0].
  * Трейлер AA 55 (mov word 0x55AA => байты AA 55) есть ТОЛЬКО в пакетах данных/блобах, а не в каждом пакете.
  * 0x13 = встроенная подсветка (0x42B0A0), 0x17 = настройки (0x414020), 0x28 = синхронизация времени (0x4238E0),
    0x11/0x27 = раскладка клавиш Normal/FN (0x4183A0), 0x23 = поклавишная подсветка (0x44BA20).
  * 2.4G (приёмник) работает НЕ через feature-отчёты, а через 33-байтный канал (вход=выход=33, usage FF60:0061):
    отдельные кадры [00][опкод][длина][номер куска][данные][контрольная сумма] (SendPacket33, 0x44F5F0).
    Выбор интерфейса у оригинала — по возможностям коллекции (HidP_GetCaps), а не по номеру MI (0x44FA70).
  * ВНИМАНИЕ: спецификация ошибочно называла 0x28 «подсветкой», 0x23 «сбросом», а трейлер «55 AA» везде.
    Опкода сброса к заводским в оригинале нет.

Что ВЫВЕДЕНО, но не проверено на железе — помечено «INFERRED».
"""
from __future__ import annotations

from contextlib import contextmanager
import datetime as _dt
import struct
import sys
import threading
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Callable, Mapping, Optional, Sequence

try:  # hidapi нужен только для работы с реальным устройством
    import hid
except ImportError:  # pragma: no cover
    hid = None

# --- Константы -----------------------------------------------------------------------------------
REPORT_LEN = 65           # Report ID (0x00) + 64 байта
PDATA_LEN = 64
PREFIX = 0x04
TRAILER = b"\xAA\x55"
CMD_DELAY_MS = 35
ACK_INDEX = 4             # в 65-байтном ответе: resp[4] == 1 -> ACK
BLOCK_RETRIES = 10
BLOB_LEN = 0x240          # 576 байт = 9 пакетов = 144 записи по 4 байта
BLOB_PACKETS = 9
BLOB_TRAILER_AT = BLOB_LEN - 2
MAX_ENTRY_INDEX = BLOB_TRAILER_AT // 4 - 1   # записи 0..142: запись 143 перекрывалась бы трейлером
LEVEL_MAX = 5
USERLIGHT_MODE = 0x80     # байт режима «поклавишная подсветка» в пакете 0x13 (0x44B910)


class Op(IntEnum):
    COMMIT = 0x02
    LIGHT = 0x13
    MACRO = 0x15
    SETTINGS = 0x17
    HANDSHAKE = 0x18
    MACRO_HANDSHAKE = 0x19
    TIME = 0x28
    KEYMAP = 0x11
    KEYMAP_FN = 0x27
    SCREEN = 0x72
    USERLIGHT = 0x23
    EXIT = 0xF0
    READ_USERLIGHT = 0xF5


# --- Макросы (0x42D820 USB / 0x42DDA0 2.4G) --------------------------------------------------------
MACRO_MAX_SLOTS = 100
MACRO_DIR_BYTES = 0x190         # 400 Б = 100 слотов по 4 байта
MACRO_MAX_BUF = 0xE00           # 3584 Б — размер буфера на стеке в оригинале (включая паддинг и AA 55)
MACRO_EMPTY_SLOT = b"\xFF\xFF\xFF\xFF"
MACRO_MIN_DELAY_MS = 10
MACRO_DELAY_S = 0.030

MACRO_ACT_KEY_DOWN = 2
MACRO_ACT_KEY_UP = 3
MACRO_ACT_MOUSE_DOWN = 4
MACRO_ACT_MOUSE_UP = 5

# value в t_macrorecord -> аппаратный код кнопки мыши в 0x42DAEA..0x42DB43
MACRO_MOUSE_BUTTONS: dict[int, int] = {1: 0x01, 2: 0x04, 3: 0x02}
MACRO_MOUSE_NAMES: dict[int, str] = {1: "ЛКМ", 2: "СКМ", 3: "ПКМ"}

# Режимы воспроизведения (combobox 0x30c в оригинале: строки 242, 243, 244, 246, 247)
MACRO_MODES: tuple[tuple[int, str], ...] = (
    (0, "Один раз"),
    (1, "Несколько раз (циклы)"),
    (2, "Стоп при повторном нажатии"),
    (3, "Пока удерживается клавиша"),
    (4, "Старт/стоп по клику"),
)

# Таблица VK -> HID из функции 0x451A20 (DeviceDriver.exe)
VK_TO_HID: dict[int, int] = {
    **{0x41 + i: 0x04 + i for i in range(26)},
    **{0x31 + i: 0x1E + i for i in range(9)},
    0x30: 0x27,
    0x0D: 0x28, 0x1B: 0x29, 0x08: 0x2A, 0x09: 0x2B, 0x20: 0x2C,
    0xBD: 0x2D, 0xBB: 0x2E, 0xDB: 0x2F, 0xDD: 0x30, 0xDC: 0x31, 0x29A: 0x32,
    0xBA: 0x33, 0xDE: 0x34, 0xC0: 0x35, 0xBC: 0x36, 0xBE: 0x37, 0xBF: 0x38, 0x14: 0x39,
    **{0x70 + i: 0x3A + i for i in range(12)},
    **{0x7C + i: 0x68 + i for i in range(12)},
    0x2C: 0x46, 0x91: 0x47, 0x13: 0x48, 0x2D: 0x49, 0x24: 0x4A, 0x21: 0x4B,
    0x2E: 0x4C, 0x23: 0x4D, 0x22: 0x4E, 0x27: 0x4F, 0x25: 0x50, 0x28: 0x51, 0x26: 0x52,
    0x90: 0x53, 0x6F: 0x54, 0x6A: 0x55, 0x6D: 0x56, 0x6B: 0x57, 0x6C: 0x58,
    0x61: 0x59, 0x62: 0x5A, 0x63: 0x5B, 0x64: 0x5C, 0x65: 0x5D, 0x66: 0x5E,
    0x67: 0x5F, 0x68: 0x60, 0x69: 0x61, 0x60: 0x62, 0x6E: 0x63,
    0xA2: 0xE0, 0xA0: 0xE1, 0xA4: 0xE2, 0x5B: 0xE3, 0xA3: 0xE4, 0xA1: 0xE5, 0xA5: 0xE6, 0x5C: 0xE7,
    0x5D: 0x65, 0xFE: 0xAF, 0xE2: 0x64,
    0x88: 0x88, 0x89: 0x89, 0x8A: 0x8A, 0x8B: 0x8B,
    0xAD: 0xEB, 0xAE: 0xE9, 0xAF: 0xEA, 0xB0: 0xEF, 0xB1: 0xED, 0xB2: 0xEC, 0xB3: 0xEE,
    0xA6: 0xF3, 0xA7: 0xF4, 0xA8: 0xF6, 0xA9: 0xF5, 0xAA: 0xF7, 0xAB: 0xF8,
    0xAC: 0xF1, 0xB6: 0xF9, 0xB7: 0xF2, 0xB4: 0xF0, 0xB5: 0xE8,
}


def vk_to_hid(vk: int) -> int:
    """Переводит Windows Virtual-Key в USB HID Usage (функция 0x451A20 оригинала)."""
    return VK_TO_HID.get(int(vk), 0)


HID_TO_VK: dict[int, int] = {}
for _vk, _hid in VK_TO_HID.items():
    HID_TO_VK.setdefault(_hid, _vk)


def hid_to_vk(hid_code: int) -> int:
    """Обратное преобразование USB HID Usage -> Windows Virtual-Key (для экспорта XML)."""
    return HID_TO_VK.get(int(hid_code), 0)


# Системные шорткаты Windows (macro_type = 7 в 0x411870 / 0x4182C2 оригинала -> [02, mod, hid, 00])
WINDOWS_SHORTCUTS: tuple[tuple[str, int, int], ...] = (
    ("Показать рабочий стол (Win+D)", 0x08, 0x07),
    ("Мой компьютер (Win+E)", 0x08, 0x08),
    ("Заблокировать ПК (Win+L)", 0x08, 0x0F),
    ("Закрыть окно (Ctrl+W)", 0x01, 0x1A),
    ("Переключить окна (Alt+Tab)", 0x04, 0x2B),
    ("Копировать (Ctrl+C)", 0x01, 0x06),
    ("Вставить (Ctrl+V)", 0x01, 0x19),
    ("Вырезать (Ctrl+X)", 0x01, 0x1B),
)

# Официальные задержки дребезга (антидребезг) для уровней 1–5 из 1049.lan (строки 600–624)
RESPOND_LEVEL_DETAILS: tuple[str, ...] = (
    "Уровень 1 · Провод: ~2–3 мс · 2.4G: ~5–6 мс · Bluetooth: ~12–13 мс",
    "Уровень 2 · Провод: ~5–6 мс · 2.4G: ~7–9 мс · Bluetooth: ~15–16 мс",
    "Уровень 3 · Провод: ~8–9 мс · 2.4G: ~10–12 мс · Bluetooth: ~18–19 мс",
    "Уровень 4 · Провод: ~13–14 мс · 2.4G: ~15–17 мс · Bluetooth: ~23–24 мс",
    "Уровень 5 · Провод: ~17–18 мс · 2.4G: ~19–21 мс · Bluetooth: ~27–28 мс",
)


@dataclass(frozen=True)
class MacroStep:
    kind: int           # 2=KeyDown, 3=KeyUp, 4=MouseDown, 5=MouseUp
    code: int           # HID usage (0x04..0xFF) для клавиши или кнопка мыши (1=ЛКМ, 2=СКМ, 3=ПКМ)
    delay_ms: int = MACRO_MIN_DELAY_MS


# --- 2.4G: 33-байтный канал (0x44F5F0) ---------------------------------------------------------------
RAW_LEN = 33              # Report ID (0x00) + 32 байта; последний байт — контрольная сумма
RAW_CHECKSUM_AT = 32
RAW_CHUNK = 28            # байт блоба в одном кадре
RAW_CONFIG_LEN = 0x10     # длина полезной части конфиг-кадра
RAW_TRAILER_AT = 14       # трейлер AA 55 внутри полезной части (байты 18..19 кадра)
RAW_ECHO_TRIES = 8
RAW_WRITE_RETRY_S = 0.010
RAW_AFTER_WRITE_S = 0.005
RAW_BETWEEN_TRIES_S = 0.008
RAW_READ_TIMEOUT_MS = 80
RAW_BETWEEN_CHUNKS_S = 0.002
RAW_PING_TRIES = 3
RAW_PING_RETRY_S = 0.100


class RawOp(IntEnum):
    PING = 0x02
    LIGHT = 0x05
    SETTINGS = 0x07
    MACRO = 0x09
    TIME = 0x0C
    KEYMAP = 0x10
    KEYMAP_FN = 0x12
    USERLIGHT = 0x14


@dataclass(frozen=True)
class ModeInfo:
    key: str
    label: str
    vid: int
    pid: int
    interface: int           # ожидаемый MI_xx из config.xml
    value: Optional[int]     # значение <mode value=...>


MODES = (
    ModeInfo("usb", "USB (провод)", 0x0C45, 0x8009, 0, 0),
    ModeInfo("2.4g", "2.4G (приёмник)", 0x0C45, 0xFEFE, 3, 2),
    ModeInfo("apple", "Apple-совместимый", 0x05AC, 0x024F, 0, 0),
)


class ProtocolError(Exception):
    def __init__(self, message: str = "", *, io_error: bool = False):
        super().__init__(message)
        self.io_error = io_error


# --- Сборка пакетов ---------------------------------------------------------------------------
def make_pdata(opcode: Optional[int] = None, fields: Optional[Mapping[int, int]] = None,
               trailer_at: Optional[int] = None) -> bytes:
    """64 байта pData. opcode=None — без префикса 04 <op> (так устроен пакет времени)."""
    buf = bytearray(PDATA_LEN)
    if opcode is not None:
        buf[0], buf[1] = PREFIX, int(opcode)
    for idx, val in (fields or {}).items():
        buf[idx] = val & 0xFF
    if trailer_at is not None:
        buf[trailer_at:trailer_at + 2] = TRAILER
    return bytes(buf)


def wire(pdata: bytes) -> bytes:
    """pData -> 65 байт для hid_send_feature_report (Report ID 0x00 первым байтом)."""
    if len(pdata) != PDATA_LEN:
        raise ValueError(f"pData должен быть {PDATA_LEN} байт, получено {len(pdata)}")
    return b"\x00" + pdata


def normalize_response(resp: Sequence[int]) -> bytes:
    """hidapi на разных ОС отдаёт ответ с Report ID или без него — приводим к 65 байтам."""
    data = bytes(resp)
    return b"\x00" + data if len(data) == PDATA_LEN else data


def is_ack(resp: bytes) -> bool:
    return len(resp) > ACK_INDEX and resp[ACK_INDEX] == 0x01


def frame_checksum(frame: bytes) -> int:
    """Сумма байтов 0..31 кадра (Report ID + 31 байт) по модулю 256 — кладётся в байт 32."""
    return sum(frame[:RAW_CHECKSUM_AT]) & 0xFF


def make_frame(opcode: int, length: int, sub: int = 0, data: bytes = b"") -> bytes:
    """Кадр 2.4G (33 байта): [0]=Report ID 0, [1]=опкод, [2]=длина, [3]=sub/номер куска, [4..]=данные, [32]=сумма."""
    if len(data) > RAW_CHECKSUM_AT - 4:
        raise ValueError("данные не помещаются в кадр (макс. 28 байт)")
    buf = bytearray(RAW_LEN)
    buf[1], buf[2], buf[3] = int(opcode), length & 0xFF, sub & 0xFF
    buf[4:4 + len(data)] = data
    buf[RAW_CHECKSUM_AT] = frame_checksum(buf)
    return bytes(buf)


def config_frame(opcode: int, fields: Mapping[int, int]) -> bytes:
    """Конфиг-кадр: те же индексы полей, что в pData проводного режима (но от начала полезной части),
    длина 0x10, трейлер AA 55 на смещении 14."""
    data = bytearray(RAW_CONFIG_LEN)
    for idx, val in fields.items():
        data[idx] = val & 0xFF
    data[RAW_TRAILER_AT:RAW_TRAILER_AT + 2] = TRAILER
    return make_frame(opcode, RAW_CONFIG_LEN, 0, bytes(data))


def blob_frames(opcode: int, blob: bytes) -> list[bytes]:
    """Блоб режется на куски по 28 байт: 576 Б -> 21 кадр (последний 16 Б), 192 Б -> 7 кадров."""
    return [make_frame(opcode, len(chunk), n, chunk)
            for n, chunk in enumerate(blob[i:i + RAW_CHUNK] for i in range(0, len(blob), RAW_CHUNK))]


def echo_ok(frame: bytes, resp: Sequence[int]) -> bool:
    """Подтверждение: первые три байта ответа повторяют [опкод, длина, sub] запроса (0x44F6F0)."""
    data = bytes(resp)
    if len(data) == RAW_LEN:                 # hidapi мог вернуть Report ID первым байтом
        data = data[1:]
    return len(data) >= 3 and data[:3] == frame[1:4]


def hex_dump(data: bytes) -> str:
    body = data.rstrip(b"\x00")
    return " ".join(f"{b:02X}" for b in body) + (" …" if len(body) < len(data) else "")


@dataclass
class Result:
    ok: bool
    response: Optional[bytes] = None
    error: str = ""
    io_error: bool = False


class Transport:
    """Отправка с паузой cmd_delaytime (35 мс) — как SendPacket оригинала."""

    def __init__(self, device=None, delay_ms: int = CMD_DELAY_MS, wait_ack: bool = True,
                 dry_run: bool = False, log: Optional[Callable[[str], None]] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.device, self.delay_ms, self.wait_ack, self.dry_run = device, delay_ms, wait_ack, dry_run
        self.mode = "feature"        # "feature" — USB (SetFeature, 65 Б), "raw" — 2.4G (кадры по 33 Б)
        self._log = log or (lambda _m: None)
        self._sleep = sleep
        self._lock = threading.RLock()

    @contextmanager
    def session(self):
        """Удерживает блокировку на всю многопакетную сессию (USB/2.4G), исключая перемешивание команд."""
        with self._lock:
            yield

    def log(self, msg: str) -> None:
        self._log(msg)

    def _nap(self) -> None:
        self._sleep(self.delay_ms / 1000)

    def _set_feature(self, packet: bytes) -> Optional[str]:
        try:
            if self.device.send_feature_report(packet) < 0:
                return _device_error(self.device, "send_feature_report вернул -1")
        except (OSError, ValueError) as exc:
            return f"Ошибка отправки: {exc}"
        return None

    def send_packet(self, pdata: bytes, wait: bool = True) -> Result:
        """Одиночный пакет: пауза -> SetFeature -> [пауза -> GetFeature -> resp[4]==1]."""
        packet = wire(pdata)
        with self._lock:
            if self.device is None and not self.dry_run:
                return Result(False, error="Устройство не подключено", io_error=True)
            self._nap()
            self._log(f"TX {hex_dump(packet)}")
            if self.dry_run:
                return Result(True)
            err = self._set_feature(packet)
            if err:
                return Result(False, error=err, io_error=True)
            if not (wait and self.wait_ack):
                return Result(True)
            self._nap()
            try:
                raw = self.device.get_feature_report(0x00, REPORT_LEN)
            except (OSError, ValueError) as exc:
                return Result(False, error=f"Ошибка чтения ответа: {exc}", io_error=True)
            resp = normalize_response(raw) if raw else b""
            self._log(f"RX {hex_dump(resp) if resp else '(пусто)'}")
            if not is_ack(resp):
                code = f"0x{resp[ACK_INDEX]:02X}" if len(resp) > ACK_INDEX else "нет данных"
                return Result(False, resp, f"Нет подтверждения (байт ACK: {code})")
            return Result(True, resp)

    def _drain_raw(self) -> None:
        """Очищает буфер входных отчётов 2.4G (timeout=1 мс без переключения nonblocking,
        чтобы на Windows hidapi не оставлять висящий overlapped ReadFile)."""
        for _ in range(8):
            try:
                if not self.device.read(RAW_LEN, 1):
                    break
            except (OSError, ValueError):
                break

    def send_frame(self, frame: bytes, wait: bool = True) -> Result:
        """2.4G: WriteFile 33 байт (одна повторная попытка через 10 мс), затем чтения эха."""
        if len(frame) != RAW_LEN:
            raise ValueError(f"кадр должен быть {RAW_LEN} байт")
        with self._lock:
            if self.device is None and not self.dry_run:
                return Result(False, error="Устройство не подключено", io_error=True)
            self._log(f"TX {hex_dump(frame)}")
            if self.dry_run:
                return Result(True)
            self._drain_raw()
            err = self._write(frame)
            if err:
                self._sleep(RAW_WRITE_RETRY_S)
                err = self._write(frame)
                if err:
                    return Result(False, error=err, io_error=True)
            if not (wait and self.wait_ack):
                return Result(True)
            self._sleep(RAW_AFTER_WRITE_S)
            for _ in range(RAW_ECHO_TRIES):
                try:
                    resp = self.device.read(RAW_LEN, RAW_READ_TIMEOUT_MS)
                except (OSError, ValueError) as exc:
                    return Result(False, error=f"Ошибка чтения ответа: {exc}", io_error=True)
                if resp:
                    self._log(f"RX {hex_dump(bytes(resp))}")
                    if echo_ok(frame, resp):
                        return Result(True, bytes(resp))
                self._sleep(RAW_BETWEEN_TRIES_S)
            return Result(False, error="Нет эха от приёмника (канал 33 байта)")

    def _write(self, frame: bytes) -> Optional[str]:
        try:
            if self.device.write(frame) < 0:
                return _explain_write_error(_device_error(self.device, "write вернул -1"))
        except (OSError, ValueError) as exc:
            return _explain_write_error(f"Ошибка записи: {exc}")
        return None

    def send_blob(self, blob: bytes) -> Result:
        """Многопакетный режим SendPacket (>65 байт): пауза, затем по 64 байта; после каждого блока пауза
        35 мс; при ошибке до 10 повторов; ответ не читается."""
        if not blob or len(blob) % PDATA_LEN:
            raise ValueError("длина блоба должна быть кратна 64")
        with self._lock:
            if self.device is None and not self.dry_run:
                return Result(False, error="Устройство не подключено", io_error=True)
            self._nap()
            self._log(f"TX blob {len(blob)} Б = {len(blob) // PDATA_LEN} пакетов "
                      f"(последние 4 байта: {hex_dump(blob[-4:])})")
            if self.dry_run:
                return Result(True)
            for n in range(len(blob) // PDATA_LEN):
                packet = wire(blob[n * PDATA_LEN:(n + 1) * PDATA_LEN])
                err = self._set_feature(packet)
                self._nap()
                for _ in range(BLOCK_RETRIES if err else 0):
                    err = self._set_feature(packet)
                    self._nap()
                    if not err:
                        break
                if err:
                    return Result(False, error=f"Блок {n + 1}: {err}", io_error=True)
            return Result(True)

    def read_blob(self, packets: int = BLOB_PACKETS) -> Result:
        """Читает `packets` 65-байтных Feature-отчётов подряд (для чтения поклавишной подсветки 0xF5)."""
        with self._lock:
            if self.device is None and not self.dry_run:
                return Result(False, error="Устройство не подключено", io_error=True)
            if self.dry_run:
                return Result(True, bytes(packets * PDATA_LEN))
            chunks: list[bytes] = []
            for idx in range(packets):
                self._nap()
                try:
                    raw = self.device.get_feature_report(0x00, REPORT_LEN)
                except (OSError, ValueError) as exc:
                    return Result(False, error=f"Ошибка чтения блока {idx + 1}: {exc}", io_error=True)
                resp = normalize_response(raw) if raw else b""
                self._log(f"RX[{idx + 1}] {hex_dump(resp) if resp else '(пусто)'}")
                if len(resp) < REPORT_LEN:
                    return Result(False, resp, f"Неполный ответ на блоке {idx + 1}: {len(resp)} Б")
                chunks.append(resp[1:REPORT_LEN])
            return Result(True, b"".join(chunks))


def _explain_write_error(text: str) -> str:
    """0x3E5 (ERROR_IO_PENDING) из hid_write/WaitForSingleObject — таймаут: приёмник не принял кадр за 1 с."""
    if "WaitForSingleObject" in text or "0x000003E5" in text:
        return ("Приёмник не принял кадр за 1 с (таймаут). Обычно это значит, что клавиатура спит или не в режиме 2.4G: "
                "переключите её на 2.4G, нажмите любую клавишу и повторите. [" + text + "]")
    return text


def _device_error(device, fallback: str) -> str:
    try:
        return device.error() or fallback
    except Exception:  # noqa: BLE001
        return fallback


# --- Блобы (раскладка клавиш и поклавишная подсветка) ---------------------------------------------
def _new_blob() -> bytearray:
    return bytearray(BLOB_LEN)


def _finish_blob(blob: bytearray) -> bytes:
    blob[BLOB_TRAILER_AT:BLOB_TRAILER_AT + 2] = TRAILER
    return bytes(blob)


def build_keymap_blob(entries: Mapping[int, bytes]) -> bytes:
    """entries: {key_index: 4 байта}. Блоб ЗАМЕНЯЕТ всю таблицу слоя — клавиши без записи обнуляются."""
    blob = _new_blob()
    for idx, entry in entries.items():
        if not 0 <= idx <= MAX_ENTRY_INDEX or len(entry) != 4:
            raise ValueError(f"запись клавиши {idx}: индекс 0..{MAX_ENTRY_INDEX}, 4 байта")
        blob[idx * 4:idx * 4 + 4] = entry
    return _finish_blob(blob)


def build_userlight_blob(colors: Mapping[int, tuple[int, int, int]]) -> bytes:
    """Запись светодиода: [light_index, R, G, B] по смещению light_index*4 (0x44BA20)."""
    blob = _new_blob()
    for idx, (r, g, b) in colors.items():
        if not 1 <= idx <= MAX_ENTRY_INDEX:
            raise ValueError(f"light_index {idx}: допустимо 1..{MAX_ENTRY_INDEX}")
        blob[idx * 4:idx * 4 + 4] = bytes((idx, r, g, b))
    return _finish_blob(blob)


def parse_userlight_blob(blob: bytes) -> dict[int, tuple[int, int, int]]:
    """Разбирает 576-байтный блоб поклавишной подсветки в {light_index: (R, G, B)}."""
    colors: dict[int, tuple[int, int, int]] = {}
    for idx in range(1, MAX_ENTRY_INDEX + 1):
        off = idx * 4
        if off + 4 > len(blob):
            break
        rec_idx, r, g, b = blob[off:off + 4]
        if rec_idx == idx and (r or g or b):
            colors[idx] = (r, g, b)
    return colors


# --- Кодирование назначений клавиш (из 0x4183A0) ---------------------------------------------------
ENTRY_NONE = b"\x00\x00\x00\x00"
ENTRY_FN = b"\x05\x03\x00\x00"   # INFERRED: macro_type=1 в оригинале даёт ровно 05 03 — похоже на клавишу Fn
MOD_CTRL, MOD_SHIFT, MOD_ALT, MOD_GUI = 0x01, 0x02, 0x04, 0x08

MEDIA = {"Play/Pause": 0xCD, "Stop": 0xB7, "Предыдущий трек": 0xB6, "Следующий трек": 0xB5,
         "Громкость +": 0xE9, "Громкость −": 0xEA, "Без звука": 0xE2}
SYSTEM_KEYS = {
    "Мой компьютер": 0x0194,
    "Калькулятор": 0x0192,
    "Почта": 0x018A,
    "Медиаплеер": 0x0183,
    "Поиск": 0x0221,
    "Домашняя страница": 0x0223,
    "Браузер: назад": 0x0224,
    "Браузер: вперёд": 0x0225,
    "Браузер: стоп": 0x0226,
    "Браузер: обновить": 0x0227,
    "Избранное": 0x022A,
}
# INFERRED: порядок кнопок мыши совпадает с lan «Left, Middle, Right»; остальное — по логике HID
MOUSE = {"ЛКМ": (1, 0x01), "СКМ": (1, 0x04), "ПКМ": (1, 0x02), "Кнопка 4 (назад)": (1, 0x08),
         "Кнопка 5 (вперёд)": (1, 0x10), "Колесо вверх": (3, 0x01), "Колесо вниз": (3, 0xFF)}


def modifier_mask(hid_code: int) -> int:
    """Функция 0x451CA0: E0..E7 -> битовая маска, иначе — сам код."""
    return 1 << (hid_code - 0xE0) if 0xE0 <= hid_code <= 0xE7 else hid_code


def entry_key(hid_code: int, mods: int = 0) -> bytes:
    """Клавиша/сочетание: [02, маска_модификаторов, HID-код, 0]. Для самого модификатора: [02, маска, 0, 0]."""
    if mods == 0 and 0xE0 <= hid_code <= 0xE7:
        return bytes((2, modifier_mask(hid_code), 0, 0))
    return bytes((2, mods & 0xFF, modifier_mask(hid_code) & 0xFF, 0))


def entry_media(usage: int) -> bytes:
    return bytes((3, usage & 0xFF, (usage >> 8) & 0xFF, 0))


def entry_system(usage: int) -> bytes:
    """Системные / браузерные Consumer-команды (тип 0x03, 16-битный usage LE)."""
    return entry_media(usage)


def entry_mouse(kind: tuple[int, int]) -> bytes:
    return bytes((1, kind[0], kind[1], 0))


def entry_multikey(keys: Sequence[int]) -> bytes:
    """Мульти-клавиша (macro_type = 0xD в 0x4180E3): до 3 одновременных HID-кодов [07, k1, k2, k3]."""
    codes = [int(k) & 0xFF for k in keys if int(k)]
    if not 1 <= len(codes) <= 3:
        raise ValueError("нужно от 1 до 3 ненулевых HID-кодов клавиш")
    codes.extend([0] * (3 - len(codes)))
    return bytes((7, codes[0], codes[1], codes[2]))


def entry_macro(slot: int, mode: int = 0, repeats: int = 0) -> bytes:
    """Привязка макроса (0x418194 / 0x4186F3): [06, слот 0..99, режим 0..4, число повторов (при режиме 1)]."""
    if not 0 <= slot < MACRO_MAX_SLOTS:
        raise ValueError(f"слот макроса 0..{MACRO_MAX_SLOTS - 1}, получено {slot}")
    if not 0 <= mode <= 4:
        raise ValueError(f"режим макроса 0..4, получено {mode}")
    cnt = max(1, min(255, int(repeats))) if mode == 1 else 0
    return bytes((6, slot, mode, cnt))


def build_macro_raw(macros: Sequence[Sequence[MacroStep]]) -> bytes:
    """Собирает бинарную таблицу макросов (0x42D8A5 / 0x42DDFB):
    каталог 400 Б (100×uint32 смещение или FFFFFFFF) + для каждого непустого макроса
    8-байтный заголовок (uint16_le число_4Б_слов + 6 нулей) и пары слов [событие 4 Б][задержка 4 Б]."""
    if len(macros) > MACRO_MAX_SLOTS:
        raise ValueError(f"максимум {MACRO_MAX_SLOTS} макросов, передано {len(macros)}")
    buf = bytearray(MACRO_DIR_BYTES)
    for slot, steps in enumerate(macros):
        if not steps:
            buf[slot * 4:slot * 4 + 4] = MACRO_EMPTY_SLOT
            continue
        offset = len(buf)
        buf[slot * 4:slot * 4 + 4] = struct.pack("<I", offset)
        buf.extend(struct.pack("<H6x", len(steps) * 2))
        for step in steps:
            if step.kind in (MACRO_ACT_KEY_DOWN, MACRO_ACT_KEY_UP):
                flags = 0xB0 if step.kind == MACRO_ACT_KEY_DOWN else 0x30
                code = step.code & 0xFF
            elif step.kind in (MACRO_ACT_MOUSE_DOWN, MACRO_ACT_MOUSE_UP):
                if step.code not in MACRO_MOUSE_BUTTONS:
                    raise ValueError(f"код кнопки мыши 1..3 (ЛКМ/СКМ/ПКМ), получено {step.code}")
                flags = 0x90 if step.kind == MACRO_ACT_MOUSE_DOWN else 0x10
                code = MACRO_MOUSE_BUTTONS[step.code]
            else:
                raise ValueError(f"тип шага макроса 2..5, получено {step.kind}")
            delay = max(MACRO_MIN_DELAY_MS, min(0xFFFF, int(step.delay_ms)))
            buf.extend((0, 0, code, flags))
            buf.extend((delay & 0xFF, (delay >> 8) & 0xFF, 0, 0x50))
    return bytes(buf)


def build_macro_usb_blob(raw: bytes) -> tuple[int, bytes]:
    """USB-блоб макросов (0x42DCD3): (q + 1 if rem==0 else q + 2) пакетов по 64 Б, AA 55 в конце."""
    q, rem = divmod(len(raw), PDATA_LEN)
    packets = q + (1 if rem == 0 else 2)
    total = packets * PDATA_LEN
    if total > MACRO_MAX_BUF:
        raise ValueError(f"превышен объём памяти макросов: {total} > {MACRO_MAX_BUF} Б")
    blob = bytearray(total)
    blob[:len(raw)] = raw
    blob[-2:] = TRAILER
    return packets, bytes(blob)


def build_macro_frames(raw: bytes) -> list[bytes]:
    """2.4G-кадры макросов (0x42E22A): опкод 0x09, куски по 28 Б, AA 55 в конце, у последнего кадра len=rem."""
    q, rem = divmod(len(raw), RAW_CHUNK)
    chunks = q + (1 if rem == 0 else 2)
    total = chunks * RAW_CHUNK
    if total > MACRO_MAX_BUF:
        raise ValueError(f"превышен объём памяти макросов: {total} > {MACRO_MAX_BUF} Б")
    buf = bytearray(total)
    buf[:len(raw)] = raw
    buf[-2:] = TRAILER
    return [
        make_frame(RawOp.MACRO, rem if idx == chunks - 1 else RAW_CHUNK, idx,
                   bytes(buf[idx * RAW_CHUNK:(idx + 1) * RAW_CHUNK]))
        for idx in range(chunks)
    ]


# --- Высокоуровневые команды ---------------------------------------------------------------------------
class Keyboard:
    """Каждый метод — одна полная операция. Канал выбирается по transport.mode:
    "feature" — USB (сессия handshake/commit, pData 64 Б); "raw" — 2.4G (кадры 33 Б, без commit)."""

    def __init__(self, transport: Transport):
        self.t = transport

    @property
    def raw(self) -> bool:
        return self.t.mode == "raw"

    # -- низкий уровень
    def _send(self, pdata: bytes, wait: bool = True) -> None:
        res = self.t.send_packet(pdata, wait)
        if not res.ok:
            raise ProtocolError(res.error, io_error=res.io_error)

    def _blob(self, blob: bytes) -> None:
        res = self.t.send_blob(blob)
        if not res.ok:
            raise ProtocolError(res.error, io_error=res.io_error)

    def _frame(self, frame: bytes, wait: bool = True) -> None:
        last: Optional[ProtocolError] = None
        for attempt in range(RAW_PING_TRIES):
            res = self.t.send_frame(frame, wait)
            if res.ok:
                return
            last = ProtocolError(res.error, io_error=res.io_error)
            if res.io_error:
                raise last
            if attempt + 1 < RAW_PING_TRIES:
                self.t._sleep(RAW_PING_RETRY_S)
        if last is not None:
            raise last

    def _frames(self, frames: list[bytes]) -> None:
        with self.t.session():
            for n, frame in enumerate(frames):
                self._frame(frame)
                if n + 1 < len(frames):
                    self.t._sleep(RAW_BETWEEN_CHUNKS_S)

    def _commit(self, expected_sum: Optional[int] = None, strict: bool = True) -> bool:
        """commit 04 02. В ответе клавиатура возвращает 16-битную сумму байт пакета данных (resp[5..6], LE) —
        подтверждено по журналу реальной клавиатуры; сверяем и пишем результат в журнал."""
        res = self.t.send_packet(make_pdata(Op.COMMIT), True)
        if not res.ok:
            raise ProtocolError(res.error, io_error=res.io_error)
        if expected_sum is None or not res.response or len(res.response) < 7:
            return True
        got = res.response[5] | (res.response[6] << 8)
        want = expected_sum & 0xFFFF
        if got == want:
            self.t.log(f"✓ контрольная сумма устройства совпала (0x{got:04X})")
            return True
        if strict:
            self.t.log(f"⚠ контрольная сумма НЕ совпала: устройство 0x{got:04X}, ожидалось 0x{want:04X} — данные могли дойти повреждёнными")
            return False
        self.t.log(f"сумма в ответе commit: устройство 0x{got:04X}, наша сумма блоба 0x{want:04X} (для блобов формат не подтверждён)")
        return True

    def _best_effort_exit(self, wait: bool) -> None:
        self.t.send_packet(make_pdata(Op.EXIT), wait)   # оригинал игнорирует результат

    def _begin(self, header_op: int, header_fields: Optional[Mapping[int, int]] = None) -> None:
        self._send(make_pdata(Op.HANDSHAKE))
        self._send(make_pdata(header_op, header_fields))

    def _usb_session(self, header_op: int, header_fields: Optional[Mapping[int, int]],
                     body_fn: Callable[[], None], *, commit_sum: Optional[int] = None,
                     strict: bool = True, exit_wait: Optional[bool] = None) -> bool:
        """Полная USB-сессия под session-блокировкой; при сбое после _begin закрывает сеанс 04 F0."""
        with self.t.session():
            self._begin(header_op, header_fields)
            try:
                body_fn()
                matched = self._commit(commit_sum, strict=strict)
            except ProtocolError as exc:
                if not exc.io_error:
                    self._best_effort_exit(wait=False)
                raise
            if exit_wait is not None:
                self._best_effort_exit(wait=exit_wait)
            return matched

    def exit_session(self) -> None:
        """USB: 04 F0 при завершении (как в оригинале). 2.4G: сессий нет — ничего не отправляется."""
        if not self.raw:
            with self.t.session():
                self._best_effort_exit(wait=False)

    # -- команды
    def handshake(self) -> None:
        """USB: 04 18 (ACK). 2.4G: кадр-пинг с опкодом 02 и эхом (до 3 попыток, как любой 2.4G-кадр)."""
        with self.t.session():
            if self.raw:
                self._frame(make_frame(RawOp.PING, 0, 0))
            else:
                self._send(make_pdata(Op.HANDSHAKE))

    def set_light(self, mode: int, rgb: tuple[int, int, int], brightness: int, speed: int,
                  direction: int, colorful: bool = False) -> None:
        """Данные: [0]=режим [1..3]=R,G,B [8]=colorful [9]=яркость [10]=скорость [11]=направление.
        Порядок RGB — INFERRED (COLORREF: R в младшем байте)."""
        if not 0 <= mode <= 0x7F or not 0 <= brightness <= LEVEL_MAX or not 0 <= speed <= LEVEL_MAX \
                or not 0 <= direction <= 3:
            raise ValueError("режим 0..127, яркость и скорость 0..5, направление 0..3")
        fields = {0: mode, 1: rgb[0], 2: rgb[1], 3: rgb[2], 8: int(colorful), 9: brightness, 10: speed, 11: direction}
        self._light(fields)

    def _light(self, fields: Mapping[int, int]) -> None:
        with self.t.session():
            if self.raw:
                self._frame(config_frame(RawOp.LIGHT, fields))
                return
            data = make_pdata(None, fields, trailer_at=14)
            ok = self._usb_session(Op.LIGHT, {8: 1}, lambda: self._send(data, wait=False),
                                   commit_sum=sum(data), exit_wait=False)
            if not ok:
                self.t.log("Повторная отправка параметров подсветки после расхождения суммы…")
                self._usb_session(Op.LIGHT, {8: 1}, lambda: self._send(data, wait=False),
                                  commit_sum=sum(data), exit_wait=False)

    def read_userlight(self) -> dict[int, tuple[int, int, int]]:
        """Чтение поклавишных цветов с клавиатуры (команда 04 F5, 9 пакетов; только USB)."""
        if self.raw:
            raise ProtocolError("Чтение поклавишной подсветки доступно только по USB-проводу")
        with self.t.session():
            self._begin(Op.READ_USERLIGHT, {8: BLOB_PACKETS})
            try:
                res = self.t.read_blob(BLOB_PACKETS)
                if not res.ok or not res.response:
                    raise ProtocolError(res.error or "Пустой ответ чтения подсветки", io_error=res.io_error)
                return parse_userlight_blob(res.response)
            finally:
                self._best_effort_exit(wait=False)

    def activate_userlight(self, brightness: int) -> None:
        """Режим 0x80 в пакете подсветки: включить поклавишную подсветку."""
        if not 0 <= brightness <= LEVEL_MAX:
            raise ValueError("яркость 0..5")
        self._light({0: USERLIGHT_MODE, 9: brightness})

    def set_userlight(self, colors: Mapping[int, tuple[int, int, int]], activate: bool = True,
                      brightness: int = LEVEL_MAX) -> None:
        """Цвета клавиш (блоб 576 Б) + переключение в режим 0x80.
        USB: 0x23 -> блоб -> commit/exit, затем активация. 2.4G: активация, затем 21 кадр с опкодом 0x14."""
        blob = build_userlight_blob(colors)
        with self.t.session():
            if self.raw:
                if activate:
                    self.activate_userlight(brightness)
                self._frames(blob_frames(RawOp.USERLIGHT, blob))
                return
            self._usb_session(Op.USERLIGHT, {8: BLOB_PACKETS}, lambda: self._blob(blob),
                              commit_sum=sum(blob), strict=False, exit_wait=True)
            if activate:
                self.activate_userlight(brightness)

    def set_settings(self, *, lock_alttab: bool, lock_altf4: bool, lock_win: bool, fn_switch: int,
                     sleep: int, respond: int) -> None:
        """Данные: [1]=1 [2]=Alt+Tab [3]=Alt+F4 [4]=Win [5]=fn_switch [6]=sleep [8]=respond."""
        if not (0 <= fn_switch <= 1 and 0 <= sleep <= 3 and 0 <= respond <= 4):
            raise ValueError("fn_switch 0..1, sleep 0..3, respond 0..4")
        fields = {1: 1, 2: int(lock_alttab), 3: int(lock_altf4), 4: int(lock_win), 5: fn_switch,
                  6: sleep, 8: respond}
        with self.t.session():
            if self.raw:
                self._frame(config_frame(RawOp.SETTINGS, fields))
                return
            data = make_pdata(None, fields, trailer_at=62)
            self._usb_session(Op.SETTINGS, {2: 1, 8: 1}, lambda: self._send(data, wait=False),
                              commit_sum=sum(data), strict=False)

    def sync_time(self, when: Optional[_dt.datetime] = None, slot: int = 1) -> None:
        """Данные: [1]=slot(1-based) [2]=0x5A [3]=год%2000 [4]=мес [5]=день [6]=час [7]=мин [8]=сек [10]=день недели."""
        w = when or _dt.datetime.now()
        wday = (w.weekday() + 1) % 7                    # SYSTEMTIME: 0 = воскресенье
        fields = {1: slot, 2: 0x5A, 3: w.year % 2000, 4: w.month, 5: w.day, 6: w.hour, 7: w.minute,
                  8: w.second, 10: wday}
        with self.t.session():
            if self.raw:
                self._frame(config_frame(RawOp.TIME, fields))
                return
            data = make_pdata(None, fields, trailer_at=62)
            self._usb_session(Op.TIME, {8: 1}, lambda: self._send(data),
                              commit_sum=sum(data), strict=False)

    def set_keymap(self, entries: Mapping[int, bytes], layer: int = 0) -> None:
        """Раскладка слоя (блоб 576 Б). USB: 0x11/0x27; 2.4G: 21 кадр с опкодом 0x10/0x12.
        Заменяет таблицу слоя целиком."""
        blob = build_keymap_blob(entries)
        with self.t.session():
            if self.raw:
                self._frames(blob_frames(RawOp.KEYMAP_FN if layer else RawOp.KEYMAP, blob))
                return
            self._usb_session(Op.KEYMAP_FN if layer else Op.KEYMAP, {8: BLOB_PACKETS},
                              lambda: self._blob(blob), commit_sum=sum(blob), strict=False, exit_wait=True)

    def set_macros(self, macros: Sequence[Sequence[MacroStep]]) -> None:
        """Таблица всех макросов: USB (04 19 -> 04 15 -> блоб -> 04 02), 2.4G (кадры RawOp 0x09)."""
        raw = build_macro_raw(macros)
        with self.t.session():
            if self.raw:
                self._frames(build_macro_frames(raw))
                return
            packets, blob = build_macro_usb_blob(raw)
            self._send(make_pdata(Op.MACRO_HANDSHAKE))
            self._send(make_pdata(Op.MACRO, {8: packets}))
            self.t._sleep(MACRO_DELAY_S)
            self._blob(blob)
            self.t._sleep(MACRO_DELAY_S)
            self._commit(expected_sum=sum(blob), strict=False)


# --- Обнаружение и открытие -------------------------------------------------------------------------
def read_caps(path: bytes) -> Optional[dict]:
    """Возможности HID-коллекции (HidP_GetCaps) — только Windows; на других ОС и при ошибке -> None.
    Оригинал классифицирует каналы именно так (0x44FA70), а не по номеру MI."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class HIDP_CAPS(ctypes.Structure):
            _fields_ = [("Usage", wintypes.USHORT), ("UsagePage", wintypes.USHORT),
                        ("InputReportByteLength", wintypes.USHORT), ("OutputReportByteLength", wintypes.USHORT),
                        ("FeatureReportByteLength", wintypes.USHORT), ("Reserved", wintypes.USHORT * 17),
                        ("NumberLinkCollectionNodes", wintypes.USHORT)] + \
                       [(n, wintypes.USHORT) for n in (
                           "NumberInputButtonCaps", "NumberInputValueCaps", "NumberInputDataIndices",
                           "NumberOutputButtonCaps", "NumberOutputValueCaps", "NumberOutputDataIndices",
                           "NumberFeatureButtonCaps", "NumberFeatureValueCaps", "NumberFeatureDataIndices")]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        hidd = ctypes.WinDLL("hid", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        hidd.HidD_GetPreparsedData.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
        hidd.HidD_GetPreparsedData.restype = wintypes.BOOLEAN
        hidd.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
        hidd.HidP_GetCaps.restype = ctypes.c_long
        hidd.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
        hidd.HidD_FreePreparsedData.restype = wintypes.BOOLEAN
        handle = k32.CreateFileW(path.decode("utf-8", "ignore"), 0, 3, None, 3, 0, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            return None
        try:
            ppd = ctypes.c_void_p()
            if not hidd.HidD_GetPreparsedData(handle, ctypes.byref(ppd)):
                return None
            try:
                caps = HIDP_CAPS()
                if hidd.HidP_GetCaps(ppd, ctypes.byref(caps)) != 0x110000:      # HIDP_STATUS_SUCCESS
                    return None
                return dict(usage_page=caps.UsagePage, usage=caps.Usage, input=caps.InputReportByteLength,
                            output=caps.OutputReportByteLength, feature=caps.FeatureReportByteLength)
            finally:
                hidd.HidD_FreePreparsedData(ppd)
        finally:
            k32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 — диагностика не должна ронять программу
        return None


def classify_caps(caps: Optional[dict]) -> Optional[str]:
    """feature-отчёт 65 Б -> канал настроек USB; вход=выход=33 -> канал 2.4G; выход 4097 -> канал экрана."""
    if not caps:
        return None
    if caps["feature"] == 65:
        return "feature"
    if caps["input"] == 33 and caps["output"] == 33:
        return "raw"
    if caps["output"] == 0x1001:
        return "screen"
    return "other"


@dataclass
class DeviceInfo:
    path: bytes
    mode: ModeInfo
    interface: int
    usage_page: int
    usage: int
    product: str
    caps: Optional[dict] = None

    @property
    def matches_spec(self) -> bool:
        return self.interface == self.mode.interface

    @property
    def kind(self) -> Optional[str]:
        return classify_caps(self.caps)

    def link_kinds(self) -> list[str]:
        """Какие протоколы пробовать на этой коллекции."""
        if self.kind in ("feature", "raw"):
            return [self.kind]
        return ["raw", "feature"] if self.mode.value == 2 else ["feature", "raw"]

    def label(self) -> str:
        mark = "" if (self.matches_spec or self.caps) else " (не тот MI из config.xml)"
        caps = (f" · in/out/feat {self.caps['input']}/{self.caps['output']}/{self.caps['feature']}"
                f" → {self.kind}") if self.caps else ""
        return (f"{self.mode.label}: {self.product or 'HID'} · MI_{self.interface:02d} · "
                f"usage {self.usage_page:04X}:{self.usage:04X}{caps}{mark}")


def enumerate_devices(hid_module=None, caps_reader=read_caps) -> list[DeviceInfo]:
    hid_module = hid_module or hid
    if hid_module is None:
        raise ProtocolError("Не установлен hidapi (pip install hidapi)")
    found: list[DeviceInfo] = []
    for mode in MODES:
        for d in hid_module.enumerate(mode.vid, mode.pid):
            found.append(DeviceInfo(d["path"], mode, d.get("interface_number", -1), d.get("usage_page", 0),
                                    d.get("usage", 0), d.get("product_string") or "",
                                    caps_reader(d["path"]) if caps_reader else None))
    rank = {"feature": 0, "raw": 1}
    found.sort(key=lambda i: (not i.matches_spec, rank.get(i.kind or "", 2), i.mode.key, i.interface))
    return found


def usable(infos: Sequence[DeviceInfo], include_all: bool = False) -> list[DeviceInfo]:
    """Коллекции, на которых имеет смысл пробовать протокол: по caps — как у оригинала (feature 65 / in=out=33);
    без caps (не Windows) — только вендорские usage page, чтобы не писать в клавиатурные/мышиные коллекции."""
    if include_all:
        return list(infos)
    if any(i.caps for i in infos):
        return [i for i in infos if i.kind in ("feature", "raw")]
    return [i for i in infos if i.usage_page >= 0xFF00]


def find_screen_device(infos: Sequence[DeviceInfo], connected: DeviceInfo) -> Optional[DeviceInfo]:
    """Канал экрана — коллекция с OutputReportByteLength == 0x1001 у того же устройства (VID/PID), что и канал настроек."""
    return next((i for i in infos if i.kind == "screen" and (i.mode.vid, i.mode.pid) == (connected.mode.vid, connected.mode.pid)),
                None)


def open_device(info: DeviceInfo, hid_module=None):
    hid_module = hid_module or hid
    dev = hid_module.device()
    try:
        dev.open_path(info.path)
    except OSError as exc:
        raise ProtocolError(f"Не удалось открыть {info.label()}: {exc}. "
                            "На Linux нужны udev-правила (см. README).") from exc
    return dev


class _Win32ScreenDevice:
    """Overlapped HID WriteFile/ReadFile для канала экрана (0x1001 Б) на Windows.

    В отличие от hidapi, жёстко ограничивающего hid_write 1000 мс (WaitForSingleObject),
    даёт контроллеру до write_timeout_ms (по умолчанию 10 с) на стирание SPI-флеша перед первым блоком —
    как CreateFileA + WriteFile + GetOverlappedResult(..., TRUE) в оригинальном DeviceDriver.exe (0x4516D0).
    """

    def __init__(self, path: bytes | str, write_timeout_ms: int = 10_000):
        import ctypes
        from ctypes import wintypes

        class _OVERLAPPED_OFFSET(ctypes.Structure):
            _fields_ = [("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD)]

        class _OVERLAPPED_UNION(ctypes.Union):
            _fields_ = [("s", _OVERLAPPED_OFFSET), ("Pointer", ctypes.c_void_p)]

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),
                ("InternalHigh", ctypes.c_size_t),
                ("u", _OVERLAPPED_UNION),
                ("hEvent", wintypes.HANDLE),
            ]

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._OVERLAPPED = OVERLAPPED
        self._write_timeout_ms = int(write_timeout_ms)
        self._error = ""
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateEventW.restype = wintypes.HANDLE
        k32.ResetEvent.argtypes = [wintypes.HANDLE]
        k32.ResetEvent.restype = wintypes.BOOL
        k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(OVERLAPPED)]
        k32.WriteFile.restype = wintypes.BOOL
        k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(OVERLAPPED)]
        k32.ReadFile.restype = wintypes.BOOL
        k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.GetOverlappedResult.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED),
                                            ctypes.POINTER(wintypes.DWORD), wintypes.BOOL]
        k32.GetOverlappedResult.restype = wintypes.BOOL
        k32.CancelIo.argtypes = [wintypes.HANDLE]
        k32.CancelIo.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        self._k32 = k32
        path_str = path.decode("utf-8", "replace") if isinstance(path, bytes) else path
        invalid = wintypes.HANDLE(-1).value
        handle = k32.CreateFileW(path_str, 0xC0000000, 3, None, 3, 0x40000000, None)
        if handle in (None, invalid):
            err = ctypes.get_last_error()
            raise OSError(err, ctypes.FormatError(err))
        self._handle = handle
        self._write_ev = k32.CreateEventW(None, True, False, None)
        self._read_ev = k32.CreateEventW(None, True, False, None)

    def error(self) -> str:
        return self._error

    def write(self, data: bytes) -> int:
        return self.write_screen(data)

    def write_screen(self, data: bytes, timeout_ms: Optional[int] = None,
                     cancelled: Optional[Callable[[], bool]] = None) -> int:
        raw = bytes(data)
        self._error = ""
        self._k32.ResetEvent(self._write_ev)
        ol = self._OVERLAPPED(hEvent=self._write_ev)
        buf = self._ctypes.create_string_buffer(raw, len(raw))
        written = self._wintypes.DWORD(0)
        ok = self._k32.WriteFile(self._handle, buf, len(raw), None, self._ctypes.byref(ol))
        if ok:
            self._k32.GetOverlappedResult(self._handle, self._ctypes.byref(ol), self._ctypes.byref(written), False)
            return int(written.value or len(raw))
        err = self._ctypes.get_last_error()
        if err != 997:  # ERROR_IO_PENDING
            self._error = f"WriteFile (0x{err:08X}): {self._ctypes.FormatError(err).strip()}"
            return -1
        limit_ms = self._write_timeout_ms if timeout_ms is None else max(1, int(timeout_ms))
        deadline = time.monotonic() + limit_ms / 1000.0
        wait_res = 0x102
        while True:
            rem_ms = int((deadline - time.monotonic()) * 1000)
            if rem_ms <= 0:
                break
            wait_res = self._k32.WaitForSingleObject(self._write_ev, min(250, rem_ms))
            if wait_res == 0:
                if not self._k32.GetOverlappedResult(self._handle, self._ctypes.byref(ol),
                                                     self._ctypes.byref(written), False):
                    err = self._ctypes.get_last_error()
                    self._error = f"GetOverlappedResult (0x{err:08X}): {self._ctypes.FormatError(err).strip()}"
                    return -1
                return int(written.value or len(raw))
            if wait_res != 0x102:  # не WAIT_TIMEOUT -> ошибка ожидания
                break
            if cancelled and cancelled():
                self._k32.CancelIo(self._handle)
                self._k32.WaitForSingleObject(self._write_ev, 200)
                self._error = "Отменено пользователем"
                return -1
        self._k32.CancelIo(self._handle)
        self._k32.WaitForSingleObject(self._write_ev, 200)
        self._error = f"Таймаут записи HID-отчёта ({limit_ms} мс, wait=0x{wait_res:08X})"
        return -1

    def read(self, size: int, timeout_ms: int = 300) -> bytes:
        self._k32.ResetEvent(self._read_ev)
        ol = self._OVERLAPPED(hEvent=self._read_ev)
        buf = self._ctypes.create_string_buffer(size)
        got = self._wintypes.DWORD(0)
        ok = self._k32.ReadFile(self._handle, buf, size, self._ctypes.byref(got), self._ctypes.byref(ol))
        if ok:
            return buf.raw[:got.value]
        err = self._ctypes.get_last_error()
        if err != 997:
            return b""
        if self._k32.WaitForSingleObject(self._read_ev, max(0, int(timeout_ms))) != 0:
            self._k32.CancelIo(self._handle)
            self._k32.WaitForSingleObject(self._read_ev, 50)
            return b""
        if not self._k32.GetOverlappedResult(self._handle, self._ctypes.byref(ol), self._ctypes.byref(got), False):
            return b""
        return buf.raw[:got.value]

    def close(self) -> None:
        for attr in ("_handle", "_write_ev", "_read_ev"):
            h = getattr(self, attr, None)
            if h:
                setattr(self, attr, None)
                try:
                    self._k32.CloseHandle(h)
                except Exception:  # noqa: BLE001
                    pass


def open_screen_device(info: DeviceInfo, hid_module=None, open_fn=None, write_timeout_ms: int = 10_000):
    """Открывает канал экрана (0x1001 Б). На Windows для реального HID-пути использует overlapped WriteFile
    с таймаутом write_timeout_ms (10 с) вместо встроенного 1 с предела hidapi."""
    path_str = info.path.decode("utf-8", "ignore") if isinstance(info.path, bytes) else str(info.path or "")
    if sys.platform == "win32" and hid_module is None and open_fn is None and path_str.startswith("\\\\"):
        try:
            return _Win32ScreenDevice(info.path, write_timeout_ms=write_timeout_ms)
        except OSError as exc:
            raise ProtocolError(f"Не удалось открыть канал экрана {info.label()}: {exc}", io_error=True) from exc
    return (open_fn or open_device)(info, hid_module=hid_module) if open_fn is None else open_fn(info)


def connect(transport: Transport, infos: Sequence[DeviceInfo], open_fn=open_device):
    """Перебирает кандидатов, на каждом пробует нужный протокол (handshake / пинг с эхом).
    Возвращает (info, kind); transport.device и transport.mode настроены."""
    errors: list[str] = []
    with transport.session():
        for info in infos:
            try:
                dev = open_fn(info)
            except ProtocolError as exc:
                errors.append(str(exc))
                continue
            transport.device = dev
            for kind in info.link_kinds():
                transport.mode = kind
                try:
                    Keyboard(transport).handshake()
                    return info, kind
                except ProtocolError as exc:
                    errors.append(f"{info.label()} [{kind}]: {exc}")
            transport.device = None
            try:
                dev.close()
            except Exception:  # noqa: BLE001
                pass
    raise ProtocolError("\n".join(errors) or "Подходящих HID-интерфейсов не найдено")
