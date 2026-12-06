"""Local audio simulation: a generated test tone, no real radio hardware."""

from __future__ import annotations

import io
import math
import wave


def _tone_wav(duration_sec: float = 4.0, freq: float = 523.25, rate: int = 22050) -> bytes:
    """Short beep pattern used only to prove the local source path is wired."""
    frames = bytearray()
    total = int(rate * duration_sec)
    for i in range(total):
        t = i / rate
        # 0.35s tone, 0.15s gap, repeated; amplitude kept low
        phase = t % 0.5
        if 0.05 <= phase < 0.30:
            val = int(0.22 * 32767 * math.sin(2 * math.pi * freq * t))
        else:
            val = 0
        frames += int(val).to_bytes(2, "little", signed=True)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


TONE_WAV = _tone_wav()
