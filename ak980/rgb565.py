"""Конвертация изображений/GIF в RGB565 little-endian 240x135 (04_TFT_SCREEN, 03_DATA_MODEL §4.1)."""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageSequence

SCREEN_W, SCREEN_H = 240, 135
FRAME_BYTES = SCREEN_W * SCREEN_H * 2   # 64 800
MAX_FRAMES = 140


def rgb888_to_565(r: int, g: int, b: int) -> int:
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def image_to_rgb565(img: Image.Image, width: int = SCREEN_W, height: int = SCREEN_H,
                    fit: str = "stretch") -> bytes:
    """Преобразует изображение в 240x135 RGB565 LE.
    fit: 'stretch' (растянуть, как оригинал), 'contain' (вписать с чёрными полями), 'cover' (заполнить с обрезкой)."""
    rgba = img.convert("RGBA")
    flat = Image.new("RGB", rgba.size, (0, 0, 0))
    flat.paste(rgba, mask=rgba.split()[3])
    if fit == "contain":
        iw, ih = max(flat.width, 1), max(flat.height, 1)
        scale = min(width / iw, height / ih)
        nw, nh = max(1, round(iw * scale)), max(1, round(ih * scale))
        resized = flat.resize((nw, nh), Image.Resampling.BICUBIC)
        scaled = Image.new("RGB", (width, height), (0, 0, 0))
        scaled.paste(resized, ((width - nw) // 2, (height - nh) // 2))
    elif fit == "cover":
        iw, ih = max(flat.width, 1), max(flat.height, 1)
        scale = max(width / iw, height / ih)
        nw, nh = max(width, round(iw * scale)), max(height, round(ih * scale))
        resized = flat.resize((nw, nh), Image.Resampling.BICUBIC)
        x0, y0 = (nw - width) // 2, (nh - height) // 2
        scaled = resized.crop((x0, y0, x0 + width, y0 + height))
    else:
        scaled = flat.resize((width, height), Image.Resampling.BICUBIC)
    pixels = getattr(scaled, "get_flattened_data", scaled.getdata)()
    words = [rgb888_to_565(r, g, b) for r, g, b in pixels]
    return struct.pack(f"<{len(words)}H", *words)


@dataclass
class Frame:
    data: bytes
    delay_ms: int


def load_frames(path: Path, max_frames: int = MAX_FRAMES, fit: str = "stretch") -> list[Frame]:
    """Статичная картинка -> 1 кадр; GIF/WebP/APNG -> до max_frames кадров с их задержками."""
    with Image.open(path) as im:
        total = getattr(im, "n_frames", 1)
        if total > max_frames:
            raise ValueError(f"В файле {total} кадров, максимум {max_frames}")
        return [Frame(image_to_rgb565(fr, fit=fit), int(fr.info.get("duration", im.info.get("duration", 100))))
                for fr in ImageSequence.Iterator(im)]


def export_bin(frames: list[Frame], path: Path) -> None:
    """Сырой дамп кадров подряд (без заголовка — формат заголовка в спецификации не определён)."""
    path.write_bytes(b"".join(f.data for f in frames))
