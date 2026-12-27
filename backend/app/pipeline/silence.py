"""Trim long leading/trailing silence so every song starts and ends with music.

Crossfade and lyric timing depend on a predictable start and end: a 15 s
intro of dead air on one track and none on the next makes the same crossfade
setting feel different. This module finds the first/last audible moment and
cuts the dead air around it (with a small safety pad). The same bounds are
applied to every file of a track, so stems stay in sync.
"""

from __future__ import annotations

import array
import os
import subprocess

SAMPLE_RATE = 8000
BLOCK_SECONDS = 0.02
THRESHOLD_DB = -45.0
EDGE_PAD = 0.15  # keep this much silence next to the music (soft attacks)
MIN_TRIM = 0.3  # ignore trims shorter than this
MIN_TRACK = 15.0  # never shrink a longer track below this
FADE = 0.015

_AUDIO_CODECS = {
    ".wav": ["-c:a", "pcm_s16le"],
    ".m4a": ["-c:a", "aac", "-b:a", "192k"],
    ".mp4": ["-c:a", "aac", "-b:a", "192k"],
    ".aac": ["-c:a", "aac", "-b:a", "192k"],
    ".mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    ".ogg": ["-c:a", "libvorbis", "-q:a", "6"],
    ".opus": ["-c:a", "libopus", "-b:a", "128k"],
    ".webm": ["-c:a", "libopus", "-b:a", "128k"],
}


def decode_mono(path: str) -> bytes:
    """Decode any ffmpeg-readable file to mono 16-bit PCM at SAMPLE_RATE."""
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            path,
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-f",
            "s16le",
            "-",
        ],
        check=True,
        capture_output=True,
    )
    return res.stdout


def detect_edges_from_pcm(
    pcm: bytes, sample_rate: int = SAMPLE_RATE
) -> tuple[float, float]:
    """Return (lead, tail) seconds of silence that can be cut from the edges."""
    n = len(pcm) // 2
    if n == 0:
        return 0.0, 0.0

    samples = array.array("h")
    samples.frombytes(pcm[: n * 2])

    threshold = (10 ** (THRESHOLD_DB / 20.0)) * 32768.0
    block = max(1, int(sample_rate * BLOCK_SECONDS))
    first = -1
    last = -1
    for start in range(0, n, block):
        chunk = samples[start : start + block]
        if not chunk:
            break
        rms = (sum(v * v for v in chunk) / len(chunk)) ** 0.5
        if rms > threshold:
            idx = start // block
            if first < 0:
                first = idx
            last = idx

    if first < 0:
        return 0.0, 0.0  # completely silent: leave it untouched

    duration = n / float(sample_rate)
    lead = max(0.0, first * block / float(sample_rate) - EDGE_PAD)
    tail = max(0.0, duration - (last + 1) * block / float(sample_rate) - EDGE_PAD)
    if lead < MIN_TRIM:
        lead = 0.0
    if tail < MIN_TRIM:
        tail = 0.0
    if duration >= MIN_TRACK and duration - lead - tail < MIN_TRACK:
        return 0.0, 0.0
    return round(lead, 3), round(tail, 3)


def detect_silence_edges(path: str) -> tuple[float, float]:
    try:
        return detect_edges_from_pcm(decode_mono(path))
    except Exception:
        return 0.0, 0.0


def probe_duration(path: str) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            path,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(res.stdout.strip())


def trim_file(path: str, lead: float, tail: float) -> bool:
    """Cut `lead` seconds from the start and `tail` from the end, in place."""
    if lead <= 0 and tail <= 0:
        return False
    ext = os.path.splitext(path)[1].lower()
    codec = _AUDIO_CODECS.get(ext)
    if codec is None:
        return False
    try:
        duration = probe_duration(path)
    except Exception:
        return False
    end = duration - tail
    out_dur = end - lead
    if out_dur <= 0.5:
        return False
    fade = min(FADE, out_dur / 4)
    af = (
        f"afade=t=in:st=0:d={fade:.3f},"
        f"afade=t=out:st={max(0.0, out_dur - fade):.3f}:d={fade:.3f}"
    )
    tmp = f"{path}.trim{ext}"
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                path,
                "-ss",
                f"{lead:.3f}",
                "-to",
                f"{end:.3f}",
                "-af",
                af,
                *codec,
                tmp,
            ],
            check=True,
            capture_output=True,
        )
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False
    return True


def clear_pitched_cache(path: str) -> None:
    """Delete cached pitch-shifted copies (`<name>_pitch+2.m4a`) of `path`."""
    base, ext = os.path.splitext(path)
    folder = os.path.dirname(path) or "."
    prefix = os.path.basename(base) + "_pitch"
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.startswith(prefix) and name.endswith(ext):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass


def shift_timestamps(lines: list, delta: float) -> list[dict]:
    """Move lyric timestamps by `delta` seconds (negative = earlier)."""
    out: list[dict] = []
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        try:
            start = float(line.get("start", 0.0)) + delta
            end = float(line.get("end", start)) + delta
        except (TypeError, ValueError):
            continue
        start = max(0.0, start)
        end = max(start, end)
        if end <= 0.0:
            continue
        out.append({**line, "start": round(start, 3), "end": round(end, 3)})
    return out
