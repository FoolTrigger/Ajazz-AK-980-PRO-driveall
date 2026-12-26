import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ak980.effects import (BY_MODE, DISCLAIMER, EFFECTS, REACTIVE_MODES, brightness_factor, render, speed_factor)
from ak980.layout import parse_layout

LAYOUT = parse_layout(ROOT / "layouts" / "rgb-keyboard.xml")
KEYS = LAYOUT.keys
G = next(k for k in KEYS if k.name == "G").light_index

# Значения из таблицы по умолчанию в DeviceDriver.exe (0x42B350): режим -> маска config_func
EXE_CFG = {1: 0x31, 2: 0x33, 3: 0x33, 4: 0x33, 5: 0x33, 6: 0x03, 7: 0x33, 8: 0x03, 9: 0x33, 10: 0x3B,
           11: 0x37, 12: 0x37, 13: 0x33, 14: 0x33, 15: 0x33, 16: 0x37, 17: 0x33, 18: 0x37, 19: 0x33, 0: 0x00}
EXE_NAMES = {1: "Static", 2: "SingleOn", 3: "SingleOff", 4: "Glittering", 5: "Falling", 6: "Colourful", 7: "Breath",
             8: "Spectrum", 9: "Outward", 10: "Scrolling", 11: "Rolling", 12: "Rotating", 13: "Explode",
             14: "Launch", 15: "Ripples", 16: "Flowing", 17: "Pulsating", 18: "Tilt", 19: "Shuttle", 0: "LED Off"}


def frame(mode, t=5.0, **kw):
    return render(mode, t, KEYS, **kw)


def test_table_matches_original_exe():
    assert len(EFFECTS) == 20 and sorted(BY_MODE) == list(range(20))
    assert {e.mode: e.cfg for e in EFFECTS} == EXE_CFG
    assert {e.mode: e.name_en for e in EFFECTS} == EXE_NAMES
    assert all(e.name_ru and e.description and e.title for e in EFFECTS)
    assert [e.mode for e in EFFECTS] == list(range(1, 20)) + [0]          # порядок как в оригинале: 1..19, затем «выкл»
    assert BY_MODE[11].name_en == "Rolling"                              # default_mode=11 из rgb-keyboard.xml


def test_capabilities_from_config_masks():
    st, col, scr, rol, off, spec = (BY_MODE[m] for m in (1, 6, 10, 11, 0, 8))
    assert st.has_brightness and not st.has_speed and st.has_color and st.has_colorful
    assert col.has_speed and not col.has_color and not col.has_colorful and not spec.has_color
    assert scr.direction_count == 4 and rol.direction_count == 2 and st.direction_count == 1 and not st.has_direction
    assert not (off.has_brightness or off.has_speed or off.has_color or off.has_direction)
    assert {e.mode for e in EFFECTS if e.reactive} == set(REACTIVE_MODES) == {2, 3, 13, 14, 15}


@pytest.mark.parametrize("mode", range(20))
def test_every_mode_renders_valid_frames(mode):
    for t in (0.0, 1.7, 9.3):
        f = frame(mode, t, presses=[(G, t - 0.4)])
        assert len(f) == 97 and all(len(c) == 3 and all(0 <= x <= 255 for x in c) for c in f.values())


def test_off_and_static():
    assert all(c == (0, 0, 0) for c in frame(0).values())
    f = frame(1, colorful=False, color=(200, 100, 50), brightness=5)
    assert set(f.values()) == {(200, 100, 50)}
    dim = frame(1, colorful=False, color=(200, 100, 50), brightness=0)
    assert all(sum(d) < sum(b) for d, b in zip(dim.values(), f.values())) and brightness_factor(0) < brightness_factor(5)
    assert len(set(frame(1, colorful=True).values())) > 10                # статичная радуга


def test_motion_and_speed():
    for mode in (6, 7, 8, 9, 10, 11, 12, 16, 17, 18, 19):
        assert frame(mode, 2.0) != frame(mode, 4.5), mode                  # эффект действительно анимирован
    assert frame(8, 3.0, speed=0) != frame(8, 3.0, speed=5) and speed_factor(0) < speed_factor(5)
    assert frame(8, 3.0, speed=3) == frame(8, 3.0, speed=3)                # детерминированность


def test_direction_changes_picture():
    for mode in (10, 11, 12, 16, 18):
        assert frame(mode, 3.3, direction=0) != frame(mode, 3.3, direction=1), mode
    assert len({tuple(sorted(frame(10, 3.3, direction=d).items())) for d in range(4)}) == 4


def test_reactive_effects_need_presses():
    for mode in (2, 13, 14, 15):
        assert all(sum(c) == 0 for c in frame(mode, 5.0).values()), mode   # без нажатий — тёмная клавиатура
        lit = frame(mode, 5.2, presses=[(G, 5.0)])
        assert sum(1 for c in lit.values() if sum(c) > 30) >= 1, mode
    near = frame(2, 5.05, presses=[(G, 5.0)])
    assert sum(near[G]) > 100 and sum(near[KEYS[0].light_index]) == 0      # SingleOn: светится именно нажатая клавиша
    base = frame(3, 5.0)
    assert all(sum(c) > 0 for c in base.values())                         # SingleOff: всё светится…
    assert sum(frame(3, 5.05, presses=[(G, 5.0)])[G]) < sum(base[G]) * 0.3     # …а нажатая гаснет


def test_non_reactive_ignore_presses():
    for mode in (1, 6, 8):
        assert frame(mode, 4.0) == frame(mode, 4.0, presses=[(G, 3.9)])


def test_glittering_and_falling_are_sparse():
    g = frame(4, 3.1)
    lit = sum(1 for c in g.values() if sum(c) > 60)
    assert 0 < lit < 60
    assert 0 < sum(1 for c in frame(5, 3.1).values() if sum(c) > 60) < 90


def test_disclaimer_is_honest():
    assert "ориентировочн" in DISCLAIMER and "прошивк" in DISCLAIMER
