"""SQLite-хранилище: схема 14 таблиц из 02_DATABASE; типы колонок — по 03_DATA_MODEL (где не заданы — INTEGER/TEXT)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Sequence

from .protocol import MACRO_MIN_DELAY_MS, MacroStep

SCHEMA = """
CREATE TABLE IF NOT EXISTS t_config_data (config_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER DEFAULT 1, key TEXT, value TEXT);
CREATE TABLE IF NOT EXISTS t_profile_data (profile INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT DEFAULT 'Profile 1', status INTEGER DEFAULT 0, app TEXT DEFAULT '', type INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS profileindex ON t_profile_data (profile);
CREATE TABLE IF NOT EXISTS t_key_macro_data (key_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER DEFAULT 1, fn_layer INTEGER DEFAULT 0, key_code INTEGER, layout_value INTEGER, layout_desc TEXT, macro_type INTEGER DEFAULT 0, macro_value INTEGER DEFAULT 0, macro_value2 INTEGER DEFAULT 0, macro_value3 INTEGER DEFAULT 0, macro_desc TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS keyindex ON t_key_macro_data (profile, fn_layer, key_code);
CREATE TABLE IF NOT EXISTS t_key_otherdata (macro_value INTEGER PRIMARY KEY, macro_desc TEXT, param TEXT, type INTEGER);
CREATE INDEX IF NOT EXISTS otheridindex ON t_key_otherdata (macro_value);
CREATE TABLE IF NOT EXISTS t_macro_data (macro_id INTEGER PRIMARY KEY AUTOINCREMENT, play_times INTEGER, delay_type INTEGER, delay_time INTEGER, link_count INTEGER, name TEXT);
CREATE INDEX IF NOT EXISTS macroidindex ON t_macro_data (macro_id);
CREATE TABLE IF NOT EXISTS t_macrorecord (record_id INTEGER PRIMARY KEY AUTOINCREMENT, macro_id INTEGER, type INTEGER, record_index INTEGER, desc TEXT, value INTEGER, delay_time INTEGER);
CREATE INDEX IF NOT EXISTS macrorecordindex ON t_macrorecord (macro_id, record_index);
CREATE TABLE IF NOT EXISTS t_light_data (light_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER, name TEXT, mode INTEGER, brightness INTEGER, speed INTEGER, direction INTEGER, colorful INTEGER, colorindex INTEGER, color_value INTEGER, config_func INTEGER, reserved INTEGER, status INTEGER);
CREATE TABLE IF NOT EXISTS t_userlight_data (userlight_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER, name TEXT, speed INTEGER, brightness INTEGER, status INTEGER);
CREATE TABLE IF NOT EXISTS t_userlightrgb_data (userlightrgb_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER, userlight_id INTEGER, key_code INTEGER, key_rgb INTEGER);
CREATE TABLE IF NOT EXISTS t_customlight_data (customlight_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER, name TEXT, speed INTEGER, brightness INTEGER, status INTEGER);
CREATE INDEX IF NOT EXISTS customlightindex ON t_customlight_data (customlight_id);
CREATE TABLE IF NOT EXISTS t_customrgb_data (customrgb_id INTEGER PRIMARY KEY AUTOINCREMENT, customlight_id INTEGER, keycode INTEGER, rgbvalue INTEGER, light_mode INTEGER, colortype INTEGER, light_type INTEGER);
CREATE INDEX IF NOT EXISTS customrgbindex ON t_customrgb_data (customlight_id);
CREATE TABLE IF NOT EXISTS t_musiclayer_data (layer_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER, name TEXT, deviceindex INTEGER, foremode INTEGER, fore_amplitude INTEGER, backmode INTEGER, backb_right INTEGER, sel INTEGER);
CREATE TABLE IF NOT EXISTS t_ledlayer_data (led_id INTEGER PRIMARY KEY AUTOINCREMENT, profile INTEGER, type INTEGER, name TEXT, frame_size INTEGER, file_dir TEXT, first_file TEXT);
CREATE TABLE IF NOT EXISTS t_ledframe_data (frame_id INTEGER PRIMARY KEY AUTOINCREMENT, led_id INTEGER, name TEXT, delay_time INTEGER, frame_index INTEGER, file_name TEXT);
CREATE TABLE IF NOT EXISTS t_keymap_raw (profile INTEGER, fn_layer INTEGER, key_index INTEGER, entry BLOB, PRIMARY KEY (profile, fn_layer, key_index));
"""

# значения по умолчанию из таблицы режимов оригинала (0x42B350): colorful=1, цвет — красный (0xFF), яркость 5, скорость 3
DEFAULT_LIGHT = dict(mode=11, brightness=5, speed=3, direction=0, color=(255, 0, 0), colorful=True)
DEFAULT_SETTINGS = dict(disable_alttab="0", disable_altf4="0", disable_win="0", fn_switch="0",
                        sleep_time="0", key_respondtime="0")


def default_db_path() -> Path:
    return Path.home() / ".ak980_config" / "ak980.db"


class Storage:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        with self._lock:
            self.db.executescript(SCHEMA)
            if not self.db.execute("SELECT 1 FROM t_profile_data").fetchone():
                self.db.execute("INSERT INTO t_profile_data (name, status, app, type) VALUES ('Profile 1', 1, '', 0)")
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()

    # --- профили (t_profile_data) ---
    def list_profiles(self) -> list[tuple[int, str, bool]]:
        with self._lock:
            rows = self.db.execute(
                "SELECT profile, name, status FROM t_profile_data ORDER BY profile ASC"
            ).fetchall()
            return [(int(pid), str(name or f"Profile {pid}"), bool(status)) for pid, name, status in rows]

    def active_profile(self) -> int:
        with self._lock:
            row = self.db.execute(
                "SELECT profile FROM t_profile_data WHERE status = 1 ORDER BY profile ASC LIMIT 1"
            ).fetchone()
            if row:
                return int(row[0])
            first = self.db.execute("SELECT profile FROM t_profile_data ORDER BY profile ASC LIMIT 1").fetchone()
            return int(first[0]) if first else 1

    def set_active_profile(self, profile: int) -> None:
        with self._lock, self.db:
            self.db.execute("UPDATE t_profile_data SET status = 0")
            self.db.execute("UPDATE t_profile_data SET status = 1 WHERE profile = ?", (profile,))

    def create_profile(self, name: str) -> int:
        clean = name.strip() or "Новый профиль"
        with self._lock, self.db:
            self.db.execute("UPDATE t_profile_data SET status = 0")
            cur = self.db.execute(
                "INSERT INTO t_profile_data (name, status, app, type) VALUES (?, 1, '', 0)", (clean,))
            return int(cur.lastrowid)

    def rename_profile(self, profile: int, name: str) -> None:
        clean = name.strip()
        if not clean:
            return
        with self._lock, self.db:
            self.db.execute("UPDATE t_profile_data SET name = ? WHERE profile = ?", (clean, profile))

    def delete_profile(self, profile: int) -> int:
        with self._lock, self.db:
            count = self.db.execute("SELECT COUNT(*) FROM t_profile_data").fetchone()[0]
            if count <= 1:
                raise ValueError("Нельзя удалить последний профиль")
            for table in ("t_light_data", "t_userlightrgb_data", "t_userlight_data", "t_config_data", "t_keymap_raw"):
                self.db.execute(f"DELETE FROM {table} WHERE profile = ?", (profile,))
            self.db.execute("DELETE FROM t_profile_data WHERE profile = ?", (profile,))
            next_id = self.db.execute("SELECT profile FROM t_profile_data ORDER BY profile ASC LIMIT 1").fetchone()[0]
            self.db.execute("UPDATE t_profile_data SET status = 1 WHERE profile = ?", (next_id,))
            return int(next_id)

    # --- встроенная подсветка (t_light_data) ---
    def save_light(self, mode: int, brightness: int, speed: int, direction: int,
                   color: tuple[int, int, int], colorful: bool = False, profile: int = 1) -> None:
        rgb = (color[0] << 16) | (color[1] << 8) | color[2]
        with self._lock, self.db:
            self.db.execute("DELETE FROM t_light_data WHERE profile = ?", (profile,))
            self.db.execute(
                "INSERT INTO t_light_data (profile, name, mode, brightness, speed, direction, colorful, colorindex,"
                " color_value, config_func, reserved, status) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, 0, 0, 1)",
                (profile, f"Mode {mode}", mode, brightness, speed, direction, int(colorful), rgb))

    def load_light(self, profile: int = 1) -> dict:
        with self._lock:
            row = self.db.execute(
                "SELECT mode, brightness, speed, direction, color_value, colorful FROM t_light_data"
                " WHERE profile = ? AND status = 1", (profile,)).fetchone()
        if not row:
            return dict(DEFAULT_LIGHT)
        mode, brightness, speed, direction, rgb, colorful = row
        rgb = int(rgb or 0)
        return dict(mode=max(0, min(19, int(mode))),
                    brightness=max(0, min(5, int(brightness))),
                    speed=max(0, min(5, int(speed))),
                    direction=max(0, min(3, int(direction))),
                    color=((rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255),
                    colorful=bool(colorful))

    # --- поклавишная подсветка (t_userlight_data / t_userlightrgb_data); в key_code хранится light_index ---
    def save_userlight(self, colors: dict[int, tuple[int, int, int]], profile: int = 1,
                       brightness: int = 5) -> None:
        br = max(0, min(5, int(brightness)))
        with self._lock, self.db:
            self.db.execute("DELETE FROM t_userlightrgb_data WHERE profile = ?", (profile,))
            self.db.execute("DELETE FROM t_userlight_data WHERE profile = ?", (profile,))
            cur = self.db.execute(
                "INSERT INTO t_userlight_data (profile, name, speed, brightness, status) VALUES (?, 'User Light', 0, ?, 1)",
                (profile, br))
            self.db.executemany(
                "INSERT INTO t_userlightrgb_data (profile, userlight_id, key_code, key_rgb) VALUES (?, ?, ?, ?)",
                [(profile, cur.lastrowid, idx, (r << 16) | (g << 8) | b) for idx, (r, g, b) in colors.items()])

    def load_userlight(self, profile: int = 1) -> dict[int, tuple[int, int, int]]:
        with self._lock:
            rows = self.db.execute(
                "SELECT key_code, key_rgb FROM t_userlightrgb_data WHERE profile = ?", (profile,)).fetchall()
        return {idx: ((v >> 16) & 255, (v >> 8) & 255, v & 255) for idx, v in rows}

    def load_userlight_brightness(self, profile: int = 1) -> int:
        with self._lock:
            row = self.db.execute(
                "SELECT brightness FROM t_userlight_data WHERE profile = ? AND status = 1 ORDER BY userlight_id DESC LIMIT 1",
                (profile,)).fetchone()
        return max(0, min(5, int(row[0]))) if row and row[0] is not None else 5

    # --- настройки (t_config_data: key/value, как в оригинале; profile=0 — глобальные настройки UI) ---
    def save_config(self, values: dict[str, object], profile: int = 1) -> None:
        with self._lock, self.db:
            for key, value in values.items():
                self.db.execute("DELETE FROM t_config_data WHERE profile = ? AND key = ?", (profile, key))
                self.db.execute("INSERT INTO t_config_data (profile, key, value) VALUES (?, ?, ?)",
                                (profile, key, str(value)))

    def load_config(self, profile: int = 1) -> dict[str, str]:
        with self._lock:
            rows = self.db.execute("SELECT key, value FROM t_config_data WHERE profile = ?", (profile,)).fetchall()
        return {**DEFAULT_SETTINGS, **dict(rows)} if profile != 0 else dict(rows)

    def save_app_config(self, values: dict[str, object]) -> None:
        self.save_config(values, profile=0)

    def load_app_config(self) -> dict[str, str]:
        return self.load_config(profile=0)

    # --- переопределения клавиш (собственная таблица: формат типов оригинала нам не нужен) ---
    def save_keymap(self, layer: int, overrides: dict[int, bytes], profile: int = 1) -> None:
        with self._lock, self.db:
            self.db.execute("DELETE FROM t_keymap_raw WHERE profile = ? AND fn_layer = ?", (profile, layer))
            self.db.executemany("INSERT INTO t_keymap_raw VALUES (?, ?, ?, ?)",
                                [(profile, layer, idx, bytes(e)) for idx, e in overrides.items()])

    def load_keymap(self, layer: int, profile: int = 1) -> dict[int, bytes]:
        with self._lock:
            rows = self.db.execute("SELECT key_index, entry FROM t_keymap_raw WHERE profile = ? AND fn_layer = ?",
                                   (profile, layer)).fetchall()
        return {idx: bytes(e) for idx, e in rows}

    # --- макросы (t_macro_data / t_macrorecord) ---
    def list_macros(self) -> list[tuple[int, str, int]]:
        with self._lock:
            rows = self.db.execute(
                "SELECT m.macro_id, m.name, COUNT(r.record_id) FROM t_macro_data m"
                " LEFT JOIN t_macrorecord r ON r.macro_id = m.macro_id"
                " GROUP BY m.macro_id ORDER BY m.macro_id ASC"
            ).fetchall()
        return [(int(mid), str(name or f"Макрос {mid}"), int(cnt)) for mid, name, cnt in rows]

    def create_macro(self, name: str) -> int:
        clean = name.strip() or "Новый макрос"
        with self._lock, self.db:
            cur = self.db.execute(
                "INSERT INTO t_macro_data (play_times, delay_type, delay_time, link_count, name)"
                " VALUES (1, 1, ?, 0, ?)", (MACRO_MIN_DELAY_MS, clean))
            return int(cur.lastrowid)

    def rename_macro(self, macro_id: int, name: str) -> None:
        clean = name.strip()
        if not clean:
            return
        with self._lock, self.db:
            self.db.execute("UPDATE t_macro_data SET name = ? WHERE macro_id = ?", (clean, macro_id))

    def delete_macro(self, macro_id: int) -> None:
        with self._lock, self.db:
            ids = [int(r[0]) for r in self.db.execute(
                "SELECT macro_id FROM t_macro_data ORDER BY macro_id ASC").fetchall()]
            slot = ids.index(macro_id) if macro_id in ids else -1
            self.db.execute("DELETE FROM t_macrorecord WHERE macro_id = ?", (macro_id,))
            self.db.execute("DELETE FROM t_macro_data WHERE macro_id = ?", (macro_id,))
            if slot >= 0:
                rows = self.db.execute("SELECT profile, fn_layer, key_index, entry FROM t_keymap_raw").fetchall()
                for prof, layer, kidx, raw_entry in rows:
                    b = bytes(raw_entry)
                    if len(b) == 4 and b[0] == 6:
                        if b[1] == slot:
                            self.db.execute(
                                "DELETE FROM t_keymap_raw WHERE profile = ? AND fn_layer = ? AND key_index = ?",
                                (prof, layer, kidx))
                        elif b[1] > slot:
                            upd = bytes((6, b[1] - 1, b[2], b[3]))
                            self.db.execute(
                                "UPDATE t_keymap_raw SET entry = ? WHERE profile = ? AND fn_layer = ? AND key_index = ?",
                                (upd, prof, layer, kidx))

    def load_macro_steps(self, macro_id: int) -> list[MacroStep]:
        with self._lock:
            rows = self.db.execute(
                "SELECT type, value, delay_time FROM t_macrorecord WHERE macro_id = ? ORDER BY record_index ASC",
                (macro_id,)).fetchall()
        return [MacroStep(int(t), int(v), max(MACRO_MIN_DELAY_MS, int(d or MACRO_MIN_DELAY_MS)))
                for t, v, d in rows]

    def save_macro_steps(self, macro_id: int, steps: Sequence[MacroStep]) -> None:
        with self._lock, self.db:
            self.db.execute("DELETE FROM t_macrorecord WHERE macro_id = ?", (macro_id,))
            self.db.executemany(
                "INSERT INTO t_macrorecord (macro_id, type, record_index, desc, value, delay_time)"
                " VALUES (?, ?, ?, '', ?, ?)",
                [(macro_id, int(s.kind), idx, int(s.code), max(MACRO_MIN_DELAY_MS, int(s.delay_ms)))
                 for idx, s in enumerate(steps)])
            self.db.execute("UPDATE t_macro_data SET link_count = ? WHERE macro_id = ?", (len(steps), macro_id))

    def load_all_macro_steps(self) -> list[list[MacroStep]]:
        with self._lock:
            mids = [int(r[0]) for r in self.db.execute(
                "SELECT macro_id FROM t_macro_data ORDER BY macro_id ASC").fetchall()]
            return [self.load_macro_steps(mid) for mid in mids]

    # --- экспорт / импорт профиля в JSON-словарь ---
    def export_profile(self, profile: int = 1) -> dict:
        with self._lock:
            row = self.db.execute("SELECT name FROM t_profile_data WHERE profile = ?", (profile,)).fetchone()
            name = str(row[0]) if row and row[0] else f"Profile {profile}"
            return {
                "version": 1,
                "name": name,
                "light": self.load_light(profile),
                "userlight": {str(k): list(v) for k, v in self.load_userlight(profile).items()},
                "userlight_brightness": self.load_userlight_brightness(profile),
                "config": self.load_config(profile),
                "keymap": {
                    "0": {str(k): bytes(v).hex() for k, v in self.load_keymap(0, profile).items()},
                    "1": {str(k): bytes(v).hex() for k, v in self.load_keymap(1, profile).items()},
                },
            }

    def import_profile(self, data: dict, profile: int = 1) -> None:
        light = data.get("light") or {}
        color = tuple(int(c) & 255 for c in (light.get("color") or DEFAULT_LIGHT["color"])[:3])
        if len(color) != 3:
            color = DEFAULT_LIGHT["color"]
        ul_raw = data.get("userlight") or {}
        ul = {int(k): (int(v[0]) & 255, int(v[1]) & 255, int(v[2]) & 255)
              for k, v in ul_raw.items() if isinstance(v, (list, tuple)) and len(v) == 3}
        ul_br = int(data.get("userlight_brightness", 5))
        cfg = {str(k): str(v) for k, v in (data.get("config") or {}).items()}
        km_raw = data.get("keymap") or {}
        km0 = {int(k): bytes.fromhex(v) for k, v in (km_raw.get("0") or {}).items() if len(bytes.fromhex(v)) == 4}
        km1 = {int(k): bytes.fromhex(v) for k, v in (km_raw.get("1") or {}).items() if len(bytes.fromhex(v)) == 4}
        with self._lock:
            self.save_light(
                max(0, min(19, int(light.get("mode", DEFAULT_LIGHT["mode"])))),
                max(0, min(5, int(light.get("brightness", DEFAULT_LIGHT["brightness"])))),
                max(0, min(5, int(light.get("speed", DEFAULT_LIGHT["speed"])))),
                max(0, min(3, int(light.get("direction", DEFAULT_LIGHT["direction"])))),
                color, bool(light.get("colorful", DEFAULT_LIGHT["colorful"])), profile=profile)
            self.save_userlight(ul, profile=profile, brightness=ul_br)
            if cfg:
                self.save_config(cfg, profile=profile)
            self.save_keymap(0, km0, profile=profile)
            self.save_keymap(1, km1, profile=profile)
