"""Таблица назначений клавиш: значения по умолчанию из раскладки + пользовательские переопределения."""
from __future__ import annotations

from typing import Mapping, Sequence

from .layout import KeyDef, Layout
from .protocol import ENTRY_FN, ENTRY_NONE, MACRO_MODES, MAX_ENTRY_INDEX, MEDIA, SYSTEM_KEYS, entry_key

_MEDIA_NAMES = {v: k for k, v in MEDIA.items()}
_SYSTEM_NAMES = {v: k for k, v in SYSTEM_KEYS.items()}
_MACRO_MODE_NAMES = dict(MACRO_MODES)

# Каталог стандартных клавиш USB HID Keyboard/Keypad (Page 0x07), включая отсутствующие на 98%-раскладке AK980.
KEY_CATEGORIES: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = (
    ("Навигация и спецклавиши", (
        ("Print Screen", 0x46),
        ("Scroll Lock", 0x47),
        ("Pause / Break", 0x48),
        ("Insert", 0x49),
        ("Delete", 0x4C),
        ("Home", 0x4A),
        ("End", 0x4D),
        ("Page Up", 0x4B),
        ("Page Down", 0x4E),
        ("Menu (App)", 0x65),
        ("Стрелка ↑", 0x52),
        ("Стрелка ↓", 0x51),
        ("Стрелка ←", 0x50),
        ("Стрелка →", 0x4F),
    )),
    ("Управление и модификаторы", (
        ("Esc", 0x29),
        ("Tab", 0x2B),
        ("Caps Lock", 0x39),
        ("Enter", 0x28),
        ("Backspace", 0x2A),
        ("Space", 0x2C),
        ("Ctrl (левый)", 0xE0),
        ("Shift (левый)", 0xE1),
        ("Alt (левый)", 0xE2),
        ("Win (левый)", 0xE3),
        ("Ctrl (правый)", 0xE4),
        ("Shift (правый)", 0xE5),
        ("Alt (правый / AltGr)", 0xE6),
        ("Win (правый)", 0xE7),
    )),
    ("Функциональные (F1–F24)", tuple((f"F{n}", 0x3A + n - 1) for n in range(1, 13))
        + tuple((f"F{n}", 0x68 + n - 13) for n in range(13, 25))),
    ("Буквы (A–Z)", tuple((chr(ord("A") + i), 0x04 + i) for i in range(26))),
    ("Цифры и символы", (
        ("1 !", 0x1E), ("2 @", 0x1F), ("3 #", 0x20), ("4 $", 0x21), ("5 %", 0x22),
        ("6 ^", 0x23), ("7 &", 0x24), ("8 *", 0x25), ("9 (", 0x26), ("0 )", 0x27),
        ("~ `", 0x35), ("- _", 0x2D), ("= +", 0x2E), ("[ {", 0x2F), ("] }", 0x30),
        ("\\ |", 0x31), ("; :", 0x33), ("' \"", 0x34), (", <", 0x36), (". >", 0x37),
        ("/ ?", 0x38), ("ISO \\ | (Non-US)", 0x64),
    )),
    ("Цифровой блок (Numpad)", (
        ("Num Lock", 0x53),
        ("Num /", 0x54),
        ("Num *", 0x55),
        ("Num -", 0x56),
        ("Num +", 0x57),
        ("Num Enter", 0x58),
        ("Num 1", 0x59), ("Num 2", 0x5A), ("Num 3", 0x5B),
        ("Num 4", 0x5C), ("Num 5", 0x5D), ("Num 6", 0x5E),
        ("Num 7", 0x5F), ("Num 8", 0x60), ("Num 9", 0x61),
        ("Num 0", 0x62), ("Num .", 0x63), ("Num =", 0x67), ("Num ,", 0x85),
    )),
    ("Дополнительные (HID)", (
        ("Power (HID)", 0x66),
        ("Execute", 0x74),
        ("Help", 0x75),
        ("Select", 0x77),
        ("Stop (HID)", 0x78),
        ("Again", 0x79),
        ("Undo", 0x7A),
        ("Cut", 0x7B),
        ("Copy", 0x7C),
        ("Paste", 0x7D),
        ("Find", 0x7E),
        ("Mute (HID)", 0x7F),
        ("Volume Up (HID)", 0x80),
        ("Volume Down (HID)", 0x81),
        ("SysReq / Attn", 0x9A),
        ("Clear", 0x9C),
    )),
)

HID_KEY_NAMES: dict[int, str] = {code: name for _cat, items in KEY_CATEGORIES for name, code in items}


def is_fn_key(key: KeyDef) -> bool:
    return key.name.lower() == "fn"


def default_entry(key: KeyDef, fn_entry: bytes = ENTRY_FN) -> bytes:
    """Заводское назначение: сама клавиша (HID-код из XML). Fn — спец-запись (INFERRED)."""
    return fn_entry if is_fn_key(key) else entry_key(key.code)


def build_table(layout: Layout, overrides: Mapping[int, bytes], layer: int = 0,
                fn_entry: bytes = ENTRY_FN) -> dict[int, bytes]:
    """Полная таблица слоя {key_index: запись}. Блоб заменяет слой целиком, поэтому для Normal-слоя
    заполняем ВСЕ клавиши (иначе незаданные станут «пустыми»). Для FN-слоя заводские значения неизвестны —
    отправляются только явно заданные записи, остальные позиции будут пустыми."""
    table: dict[int, bytes] = {}
    if layer == 0:
        for k in layout.keys:
            if 0 <= k.key_index <= MAX_ENTRY_INDEX:
                table[k.key_index] = default_entry(k, fn_entry)
    for idx, entry in overrides.items():
        table[idx] = entry
    return table


def describe(entry: bytes, macro_names: Sequence[str] = ()) -> str:
    kind = entry[0]
    if entry == ENTRY_NONE:
        return "—"
    if entry == ENTRY_FN:
        return "Fn (05 03)"
    if kind == 2:
        mods = [n for bit, n in ((1, "Ctrl"), (2, "Shift"), (4, "Alt"), (8, "Win")) if entry[1] & bit]
        if entry[2]:
            name = HID_KEY_NAMES.get(entry[2])
            key_str = f"{name} (HID {entry[2]:02X})" if name else f"HID {entry[2]:02X}"
            return "+".join(mods + [key_str])
        return "+".join(mods)
    if kind == 3:
        usage16 = entry[1] | (entry[2] << 8)
        if usage16 in _MEDIA_NAMES:
            return f"Медиа: {_MEDIA_NAMES[usage16]}"
        if usage16 in _SYSTEM_NAMES:
            return f"Система: {_SYSTEM_NAMES[usage16]}"
        return f"Система {usage16:04X}" if entry[2] else f"Медиа {entry[1]:02X}"
    if kind == 6:
        slot, mode, repeats = entry[1], entry[2], entry[3]
        label = f"Макрос #{slot + 1}"
        if 0 <= slot < len(macro_names) and macro_names[slot]:
            label = f"Макрос «{macro_names[slot]}»"
        mode_str = f"×{repeats}" if mode == 1 else _MACRO_MODE_NAMES.get(mode, f"режим {mode}")
        return f"{label} ({mode_str})"
    if kind == 7:
        parts = [HID_KEY_NAMES.get(c, f"HID {c:02X}") for c in entry[1:4] if c]
        return f"Мульти-клавиша: {' + '.join(parts)}" if parts else "—"
    if kind == 1:
        return f"Мышь {entry[1]:02X}:{entry[2]:02X}"
    return entry.hex(" ").upper()
