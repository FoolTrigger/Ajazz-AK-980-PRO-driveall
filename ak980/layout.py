"""Загрузка layouts/rgb-keyboard.xml (03_DATA_MODEL §2.2) и запасная сетка 6x19."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional


class LayoutError(Exception):
    pass


@dataclass
class KeyDef:
    code: int
    name: str
    desc: str
    key_index: int
    light_index: int
    row: int
    col: int
    left: int
    top: int
    width: int
    height: int
    fn_disable: bool = False


@dataclass
class Layout:
    keys: list[KeyDef]
    width: int = 800
    height: int = 300
    cmd_delay_ms: Optional[int] = None
    source: str = ""
    is_fallback: bool = False

    @property
    def led_count(self) -> int:
        return max((k.light_index for k in self.keys), default=0)


def _int(value: Optional[str], default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value, 0)
    except ValueError:
        return default


def _row_col(text: Optional[str]) -> tuple[int, int]:
    try:
        r, c = (text or "").split("#")
        return int(r), int(c)
    except ValueError:
        return 0, 0


def parse_layout(path: Path) -> Layout:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise LayoutError(f"Не удалось разобрать {path}: {exc}") from exc

    def first(tag: str):
        return next((e for e in root.iter() if e.tag.lower() == tag), None)

    keys: list[KeyDef] = []
    for el in root.iter():
        if el.tag.lower() != "key":
            continue
        row, col = _row_col(el.get("row_col"))
        key_index = _int(el.get("key_index"))
        keys.append(KeyDef(
            code=_int(el.get("code")), name=el.get("name", ""), desc=el.get("desc", ""),
            key_index=key_index, light_index=_int(el.get("light_index"), key_index),
            row=row, col=col,
            left=_int(el.get("rect_left")), top=_int(el.get("rect_top")),
            width=_int(el.get("rect_width")), height=_int(el.get("rect_height")),
            fn_disable=_int(el.get("fnlayer_disable")) == 1))
    if not keys:
        raise LayoutError(f"В {path} нет тегов <key>")

    kb = first("keyboard")
    delay = first("cmd_delaytime")
    return Layout(
        keys=keys,
        width=_int(kb.get("width"), 800) if kb is not None else 800,
        height=_int(kb.get("height"), 300) if kb is not None else 300,
        cmd_delay_ms=_int(delay.get("value"), 0) or None if delay is not None else None,
        source=str(path))


def fallback_layout(rows: int = 6, cols: int = 19, width: int = 800, height: int = 300) -> Layout:
    """Заглушка: сетка матрицы 6x19. Реальные индексы светодиодов и геометрию даёт только rgb-keyboard.xml."""
    cw, ch = width // cols, height // rows
    keys = [KeyDef(code=0, name=f"{r}.{c}", desc="", key_index=r * cols + c + 1,
                   light_index=r * cols + c + 1, row=r, col=c,
                   left=c * cw, top=r * ch, width=cw - 2, height=ch - 2)
            for r in range(rows) for c in range(cols)]
    return Layout(keys, width, height, source="(запасная сетка 6×19)", is_fallback=True)


def find_layout(search_dirs: Iterable[Path]) -> Layout:
    for base in search_dirs:
        for rel in ("layouts/rgb-keyboard.xml", "rgb-keyboard.xml"):
            candidate = Path(base) / rel
            if candidate.is_file():
                return parse_layout(candidate)
    return fallback_layout()
