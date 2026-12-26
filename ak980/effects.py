"""Встроенные эффекты подсветки AK980: таблица из оригинала + ориентировочная симуляция для предпросмотра.

ДОСТОВЕРНО (из функции инициализации БД в DeviceDriver.exe, 0x42B350): режимы 0..19, ID названия = 520 + режим
(521 «Static» … 539 «Shuttle», 540 «LED Off» = режим 0) и маска config_func — какие настройки режим поддерживает:
  бит0 (0x01) яркость, бит1 (0x02) скорость, бит2 (0x04) и бит3 (0x08) направление, бит4 (0x10) цвет,
  бит5 (0x20) переключатель «Многоцветный». Назначение битов выведено из того, какие режимы их имеют
  (например, у Static нет бита скорости, у Colourful/Spectrum нет бит цвета).
ОРИЕНТИРОВОЧНО (мой текст и мои формулы): описания и анимации составлены по названиям эффектов. Реальные алгоритмы
зашиты в прошивку клавиатуры и в оригинальной программе не описаны, поэтому предпросмотр лишь даёт представление.
"""
from __future__ import annotations

import colorsys
import math
from dataclasses import dataclass
from typing import Mapping, Sequence

from .layout import KeyDef

CAP_BRIGHTNESS, CAP_SPEED, CAP_DIR_A, CAP_DIR_B, CAP_COLOR, CAP_COLORFUL = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
REACTIVE_MODES = frozenset({2, 3, 13, 14, 15})        # зависят от нажатий клавиш


@dataclass(frozen=True)
class Effect:
    mode: int
    name_en: str
    name_ru: str
    cfg: int
    description: str

    @property
    def title(self) -> str:
        return f"{self.name_ru} ({self.name_en})"

    @property
    def has_brightness(self) -> bool:
        return bool(self.cfg & CAP_BRIGHTNESS)

    @property
    def has_speed(self) -> bool:
        return bool(self.cfg & CAP_SPEED)

    @property
    def has_direction(self) -> bool:
        return bool(self.cfg & (CAP_DIR_A | CAP_DIR_B))

    @property
    def direction_count(self) -> int:
        return 4 if self.cfg & CAP_DIR_B else 2 if self.cfg & CAP_DIR_A else 1

    @property
    def has_color(self) -> bool:
        return bool(self.cfg & CAP_COLOR)

    @property
    def has_colorful(self) -> bool:
        return bool(self.cfg & CAP_COLORFUL)

    @property
    def reactive(self) -> bool:
        return self.mode in REACTIVE_MODES


# (mode, EN, RU — названия из языковых файлов оригинала, cfg — из кода оригинала, описание — моё)
_TABLE = [
    (1, "Static", "Статический", 0x31, "Все клавиши светятся одним неподвижным цветом (или статичной радугой, если включён «Многоцветный»)."),
    (2, "SingleOn", "Одноточечный Вкл", 0x33, "Клавиатура тёмная; нажатая клавиша загорается и постепенно гаснет."),
    (3, "SingleOff", "Одноточечный Выкл", 0x33, "Все клавиши светятся; нажатая клавиша гаснет и плавно возвращается."),
    (4, "Glittering", "Мерцание", 0x33, "Клавиши случайно вспыхивают и гаснут, как искры или звёзды."),
    (5, "Falling", "Падение", 0x33, "Яркие капли со шлейфом падают сверху вниз по колонкам клавиш, как дождь."),
    (6, "Colourful", "Многоцветный", 0x03, "Разноцветная радуга по всей клавиатуре, медленно смещающаяся. Цвет выбрать нельзя."),
    (7, "Breath", "Дыхание", 0x33, "Вся клавиатура плавно разгорается и затухает, как дыхание."),
    (8, "Spectrum", "Спектр", 0x03, "Вся клавиатура целиком плавно проходит по цветам спектра. Цвет выбрать нельзя."),
    (9, "Outward", "Внешний", 0x33, "Кольца света расходятся от центра клавиатуры к краям."),
    (10, "Scrolling", "Прокрутка", 0x3B, "Цветные полосы прокручиваются через клавиатуру; можно менять направление движения."),
    (11, "Rolling", "Катание", 0x37, "Волна света катится по клавиатуре по диагонали; направление можно менять."),
    (12, "Rotating", "Вращение", 0x37, "Цвета вращаются вокруг центра клавиатуры, как лопасти; направление можно менять."),
    (13, "Explode", "Взрыв", 0x33, "При нажатии от клавиши быстро расходится яркое кольцо-взрыв."),
    (14, "Launch", "Запуск", 0x33, "При нажатии от клавиши вверх «стартует» светящийся след, как ракета."),
    (15, "Ripples", "Рябь", 0x33, "При нажатии от клавиши расходятся мягкие круги, как по воде."),
    (16, "Flowing", "Течение", 0x37, "Плавная волна света перетекает по клавиатуре вбок; направление можно менять."),
    (17, "Pulsating", "Пульсация", 0x33, "Яркое ядро в центре клавиатуры ритмично пульсирует."),
    (18, "Tilt", "Наклон", 0x37, "Наклонные полосы света движутся по диагонали; направление можно менять."),
    (19, "Shuttle", "Трансфер", 0x33, "Световая полоса «челноком» бегает от края к краю и обратно."),
    (0, "LED Off", "Подсветка выключена", 0x00, "Вся подсветка выключена."),
]
EFFECTS: tuple[Effect, ...] = tuple(Effect(*row) for row in _TABLE)
BY_MODE: dict[int, Effect] = {e.mode: e for e in EFFECTS}

DISCLAIMER = ("Описания и анимация составлены по названиям эффектов и ориентировочны: настоящие алгоритмы зашиты в прошивку "
              "клавиатуры. Список режимов, их номера и набор настроек каждого режима взяты из оригинальной программы.")


# --------------------------------------------------------------------------------------------
RGB8 = tuple[int, int, int]
Vec = tuple[float, float, float]


def _hsv(h: float, s: float = 1.0, v: float = 1.0) -> Vec:
    return colorsys.hsv_to_rgb(h % 1.0, s, v)


def _hash(n: int, salt: int = 0) -> float:
    """Детерминированная псевдослучайность 0..1 (чтобы кадры не зависели от random)."""
    x = (n * 2654435761 + salt * 40503 + 0x9E3779B9) & 0xFFFFFFFF
    x ^= x >> 15
    x = (x * 2246822519) & 0xFFFFFFFF
    x ^= x >> 13
    return (x & 0xFFFF) / 65535.0


def speed_factor(level: int) -> float:
    return 0.3 + 0.35 * max(0, min(5, level))


def brightness_factor(level: int) -> float:
    return (max(0, min(5, level)) + 1) / 6


def key_positions(keys: Sequence[KeyDef], ref: float = 300.0) -> dict[int, tuple[float, float]]:
    """Центры клавиш в «высотах клавиатуры»: X 0..~2.7, Y 0..1."""
    return {k.light_index: ((k.left + k.width / 2) / ref, (k.top + k.height / 2) / ref) for k in keys}


def render(mode: int, t: float, keys: Sequence[KeyDef], *, brightness: int = 5, speed: int = 3, direction: int = 0,
           color: RGB8 = (255, 0, 0), colorful: bool = True, presses: Sequence[tuple[int, float]] = ()) -> dict[int, RGB8]:
    """Кадр симуляции: {light_index: (r, g, b)}. presses — [(light_index, момент_нажатия)] в тех же секундах, что t."""
    if mode not in BY_MODE or mode == 0 or not keys:
        return {k.light_index: (0, 0, 0) for k in keys}
    pos = key_positions(keys)
    xs = [p[0] for p in pos.values()]
    cx, cy = (min(xs) + max(xs)) / 2, 0.5
    width = max(max(xs) - min(xs), 1e-6)
    sf = speed_factor(speed)
    ts = t * sf
    base = (color[0] / 255, color[1] / 255, color[2] / 255)
    bf = brightness_factor(brightness)
    sign = 1.0 if direction % 2 == 0 else -1.0
    hits = [(pos[i], (t - t0) * sf) for i, t0 in presses if i in pos and t >= t0]
    out: dict[int, RGB8] = {}
    for k in keys:
        X, Y = pos[k.light_index]
        nx, ny = (X - min(xs)) / width, Y
        d = math.hypot(X - cx, (Y - cy) * 1.0)
        hue = lambda h: _hsv(h) if colorful else base                      # палитра: радуга или выбранный цвет
        v, c = 0.0, base
        if mode == 1:
            v, c = 1.0, hue(nx * 0.8)
        elif mode == 2:
            v = max((math.exp(-age / 1.1) for (px, py), age in hits if math.hypot(X - px, Y - py) < 0.12), default=0.0)
            c = hue(nx)
        elif mode == 3:
            dark = max((math.exp(-age / 0.9) for (px, py), age in hits if math.hypot(X - px, Y - py) < 0.12), default=0.0)
            v, c = 1.0 - dark, hue(nx * 0.8)
        elif mode == 4:
            h = _hash(k.light_index)
            v = max(0.0, math.sin(2 * math.pi * (ts * 0.55 + h))) ** 6
            c = hue(_hash(k.light_index, 7))
        elif mode == 5:
            col = int(X / 0.16)
            sp, off = 0.45 + 0.6 * _hash(col, 3), _hash(col, 9) * 2.0
            head = (ts * sp + off) % 1.9 - 0.45
            behind = head - Y
            v = math.exp(-behind * 4.5) if behind >= 0 else 0.0
            c = hue(_hash(col, 5))
        elif mode == 6:
            v, c = 1.0, _hsv(nx * 0.9 + ny * 0.2 + ts * 0.1)
        elif mode == 7:
            v = (math.sin(ts * 2 * math.pi * 0.4 - math.pi / 2) + 1) / 2
            c = hue(0.0 + int(ts * 0.4) * 0.17)
        elif mode == 8:
            v, c = 1.0, _hsv(ts * 0.08)
        elif mode == 9:
            ph = d * 1.4 - ts * 0.45
            v, c = 0.12 + 0.88 * (0.5 + 0.5 * math.cos(2 * math.pi * ph)), hue(d * 0.5)
        elif mode == 10:
            u = {0: nx, 1: -nx, 2: -ny * 1.6, 3: ny * 1.6}[direction % 4]
            v, c = 1.0, (_hsv(u * 1.2 - ts * 0.18) if colorful else base)
            if not colorful:
                v = 0.12 + 0.88 * (0.5 + 0.5 * math.sin(2 * math.pi * (u * 2.0 - ts * 0.4)))
        elif mode == 11:
            u = nx * 0.9 + ny * 0.6
            v, c = 0.1 + 0.9 * (0.5 + 0.5 * math.sin(2 * math.pi * (u * 1.4 - sign * ts * 0.45))), hue(u)
        elif mode == 12:
            ang = math.atan2(Y - cy, X - cx) / (2 * math.pi)
            v, c = 0.1 + 0.9 * (0.5 + 0.5 * math.cos(2 * math.pi * (2 * ang - sign * ts * 0.3))), hue(ang + sign * ts * 0.1)
        elif mode == 13:
            v = max((math.exp(-((math.hypot(X - px, Y - py) - age * 1.8) / 0.13) ** 2) * math.exp(-age * 0.9)
                     for (px, py), age in hits), default=0.0)
            c = hue(nx + ts * 0.1)
        elif mode == 14:
            best = 0.0
            for (px, py), age in hits:
                if abs(X - px) < 0.1 and Y <= py + 0.05:
                    head = py - age * 1.5
                    trail = Y - head
                    if trail >= 0:
                        best = max(best, math.exp(-trail * 4.0) * math.exp(-age * 0.5))
            v, c = best, hue(nx)
        elif mode == 15:
            best = 0.0
            for (px, py), age in hits:
                dd = math.hypot(X - px, Y - py) - age * 1.2
                best = max(best, (0.5 + 0.5 * math.cos(2 * math.pi * dd / 0.4)) * math.exp(-(dd / 0.5) ** 2) * math.exp(-age * 0.7))
            v, c = best, hue(nx + ts * 0.05)
        elif mode == 16:
            u = nx * 1.3 + 0.35 * math.sin(ny * 3.2 + ts * 0.5)
            v, c = 0.1 + 0.9 * (0.5 + 0.5 * math.sin(2 * math.pi * (u - sign * ts * 0.35))), hue(u)
        elif mode == 17:
            pulse = 0.5 + 0.5 * math.sin(ts * 2 * math.pi * 0.55)
            v, c = min(1.0, 0.08 + max(0.0, 1.0 - d * 0.75) * pulse * 1.2), hue(d * 0.4)
        elif mode == 18:
            u = nx * 0.8 + (1.0 - ny) * 0.8
            v, c = 0.1 + 0.9 * (0.5 + 0.5 * math.sin(2 * math.pi * (u * 1.5 - sign * ts * 0.4))), hue(u)
        elif mode == 19:
            p = abs((ts * 0.35) % 2.0 - 1.0)
            v, c = math.exp(-((nx - p) / 0.09) ** 2), hue(p)
        k_ = max(0.0, min(1.0, v)) * bf
        out[k.light_index] = tuple(int(round(max(0.0, min(1.0, ch * k_)) * 255)) for ch in c)  # type: ignore[assignment]
    return out
