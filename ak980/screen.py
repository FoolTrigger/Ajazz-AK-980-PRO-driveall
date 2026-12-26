"""Загрузка анимации на TFT-экран (функция 0x422920 оригинала). Только USB-провод.

Подтверждено дизассемблированием:
  * поток данных = заголовок 256 Б + кадры RGB565 LE подряд (по 240*135*2 = 64 800 Б); весь буфер сначала
    заполняется 0xFF, поэтому неиспользованные байты заголовка и хвост последней порции — 0xFF, а не нули;
  * заголовок: [0] = число кадров, [1..N] = задержка кадра в единицах 2 мс (delay_ms/2, минимум 1);
  * порций ceil(размер / 4096); сессия: 04 18 -> 04 72 -> порции -> 04 02 (commit);
  * 04 72: [2] = слот (номер в списке +1), [8..9] = число порций uint16 LE (n & 0xFF, (n >> 8) & 0xFF — 0x422F22);
  * порция = output-отчёт 4097 Б (Report ID 0 + 4096 Б) в ОТДЕЛЬНЫЙ HID-интерфейс (OutputReportByteLength == 0x1001),
    после каждой порции читается ответ до 300 мс (результат не проверяется), пауз Sleep нет.
Отклонение от оригинала: задержка кадра ограничена 255 (в оригинале старшие биты просто отбрасываются).
"""
from __future__ import annotations

from typing import Callable, Optional, Sequence

from .protocol import Keyboard, Op, ProtocolError, _device_error, make_pdata
from .rgb565 import FRAME_BYTES, MAX_FRAMES, Frame

HEAD_LEN = 256
CHUNK = 4096
SCREEN_REPORT_LEN = CHUNK + 1
ACK_READ_TIMEOUT_MS = 300


def delay_byte(delay_ms: int) -> int:
    half = delay_ms // 2
    return min(255, half) if half > 1 else 1


def chunk_count(n_frames: int) -> int:
    return -(-(HEAD_LEN + FRAME_BYTES * n_frames) // CHUNK)


def build_stream(frames: Sequence[Frame]) -> bytes:
    n = len(frames)
    if not 1 <= n <= MAX_FRAMES:
        raise ValueError(f"кадров должно быть 1..{MAX_FRAMES}, получено {n}")
    if any(len(f.data) != FRAME_BYTES for f in frames):
        raise ValueError(f"каждый кадр должен быть {FRAME_BYTES} байт RGB565")
    buf = bytearray(b"\xff" * HEAD_LEN)
    buf[0] = n
    for i, f in enumerate(frames):
        buf[1 + i] = delay_byte(f.delay_ms)
    for f in frames:
        buf += f.data
    buf += b"\xff" * (-len(buf) % CHUNK)
    return bytes(buf)


def upload_screen(kb: Keyboard, screen_dev, frames: Sequence[Frame], slot: int = 1,
                  progress: Optional[Callable[[int], None]] = None,
                  cancelled: Optional[Callable[[], bool]] = None) -> int:
    """Возвращает число отправленных порций. При ошибке/отмене commit НЕ отправляется."""
    t = kb.t
    if t.mode != "feature":
        raise ProtocolError("Загрузка экрана доступна только по USB-проводу (по 2.4G — заблокирована, как в оригинале)")
    if not 1 <= slot <= 9:
        raise ValueError("слот 1..9")
    stream = build_stream(frames)
    n = len(stream) // CHUNK
    with t.session():
        kb.handshake()
        kb._send(make_pdata(Op.SCREEN, {2: slot, 8: n & 0xFF, 9: (n >> 8) & 0xFF}))
        t.log(f"Экран: {len(frames)} кадров, {n} порций по {CHUNK} Б (заголовок: кадров={len(frames)}, "
              f"задержки={[delay_byte(f.delay_ms) for f in frames[:8]]}…)")
        step = max(1, n // 10)
        for i in range(n):
            if cancelled and cancelled():
                raise ProtocolError("Отменено: commit не отправлен, содержимое экрана не изменено")
            if not t.dry_run:
                report = b"\x00" + stream[i * CHUNK:(i + 1) * CHUNK]
                if i == 0:
                    t.log(f"Экран: отправка порции 1/{n} (ожидание стирания флеш-памяти до 60 с)…")
                try:
                    if hasattr(screen_dev, "write_screen"):
                        written = screen_dev.write_screen(
                            report, timeout_ms=60_000 if i == 0 else 15_000, cancelled=cancelled)
                    else:
                        written = screen_dev.write(report)
                except (OSError, ValueError) as exc:
                    raise ProtocolError(f"Порция {i + 1}/{n}: ошибка записи: {exc}. Commit не отправлен.",
                                        io_error=True) from exc
                if cancelled and cancelled():
                    raise ProtocolError("Отменено: commit не отправлен, содержимое экрана не изменено")
                if written is None or written < 0:
                    err = _device_error(screen_dev, "запись не удалась")
                    raise ProtocolError(f"Порция {i + 1}/{n}: {err}. Commit не отправлен.",
                                        io_error=True)
                try:
                    screen_dev.read(SCREEN_REPORT_LEN, ACK_READ_TIMEOUT_MS)     # как у оригинала: ждём ответ, не проверяя
                except (OSError, ValueError):
                    pass
            if progress:
                progress(int((i + 1) * 100 / n))
            if (i + 1) % step == 0 or i + 1 == n:
                t.log(f"Экран: порция {i + 1}/{n}")
        kb._commit(None)
    return n
