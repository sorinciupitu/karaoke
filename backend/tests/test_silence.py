import array
import math
import shutil
import wave

import pytest

from app.models import Track, User
from app.pipeline.runner import normalize_silence
from app.pipeline.silence import (
    SAMPLE_RATE,
    clear_pitched_cache,
    detect_edges_from_pcm,
    shift_timestamps,
    trim_file,
)

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not installed",
)


def _pcm(
    silence_s: float,
    tone_s: float,
    tail_s: float,
    freq: float = 440.0,
    sr: int = SAMPLE_RATE,
) -> bytes:
    data = array.array("h")
    data.extend([0] * int(silence_s * sr))
    for i in range(int(tone_s * sr)):
        v = int(10000 * math.sin(2 * math.pi * freq * i / sr))
        data.append(v)
    data.extend([0] * int(tail_s * sr))
    return data.tobytes()


def _write_wav(path, silence_s: float, tone_s: float, tail_s: float) -> None:
    pcm = array.array("h")
    pcm.frombytes(_pcm(silence_s, tone_s, tail_s, 440.0, sr=44100))
    stereo = array.array("h")
    for v in pcm:
        stereo.append(v)
        stereo.append(v)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(stereo.tobytes())


def test_detect_edges_finds_lead_and_tail():
    pcm = _pcm(4.0, 20.0, 6.0)
    lead, tail = detect_edges_from_pcm(pcm)
    assert 3.5 <= lead <= 4.0
    assert 5.5 <= tail <= 6.0


def test_detect_edges_no_silence_means_no_trim():
    lead, tail = detect_edges_from_pcm(_pcm(0.0, 20.0, 0.0))
    assert (lead, tail) == (0.0, 0.0)


def test_detect_edges_short_edges_are_ignored():
    lead, tail = detect_edges_from_pcm(_pcm(0.2, 20.0, 0.2))
    assert (lead, tail) == (0.0, 0.0)


def test_detect_edges_all_silent_is_untouched():
    assert detect_edges_from_pcm(bytes(SAMPLE_RATE * 2)) == (0.0, 0.0)


def test_detect_edges_never_shrinks_a_long_clip_below_min_track():
    # 20 s clip with 9 s of silence on each side: only ~2 s of music is left.
    lead, tail = detect_edges_from_pcm(_pcm(9.0, 2.0, 9.0))
    assert (lead, tail) == (0.0, 0.0)


def test_shift_timestamps_moves_and_clamps():
    lines = [
        {"text": "a", "start": 0.0, "end": 1.0},
        {"text": "b", "start": 2.0, "end": 3.5},
    ]
    out = shift_timestamps(lines, -1.5)
    assert out == [{"text": "b", "start": 0.5, "end": 2.0}]


def test_clear_pitched_cache_removes_only_pitch_copies(tmp_path):
    base = tmp_path / "song.m4a"
    base.write_bytes(b"x")
    pos = tmp_path / "song_pitch+2.m4a"
    neg = tmp_path / "song_pitch-3.m4a"
    other = tmp_path / "song_pitch+2.wav"
    for p in (pos, neg, other):
        p.write_bytes(b"y")
    clear_pitched_cache(str(base))
    assert base.exists()
    assert other.exists()
    assert not pos.exists() and not neg.exists()


@needs_ffmpeg
def test_trim_file_cuts_both_edges(tmp_path):
    src = tmp_path / "a.wav"
    _write_wav(src, 4.0, 20.0, 6.0)
    assert trim_file(str(src), 3.85, 5.85) is True

    with wave.open(str(src), "rb") as w:
        dur = w.getnframes() / w.getframerate()
    assert 19.5 <= dur <= 20.6


def _make_track(db, tmp_path, lyrics=None):
    u = User(username="u", password_hash="x")
    db.add(u)
    db.flush()
    t = Track(
        user_id=u.id,
        youtube_url="u",
        status="ready",
        duration=30.0,
        lyrics=lyrics or [],
    )
    db.add(t)
    db.commit()
    return t


def test_normalize_silence_trims_files_shifts_lyrics_and_duration(
    db, tmp_path, monkeypatch
):
    wav_a = tmp_path / "song.wav"
    wav_b = tmp_path / "song_mix.wav"
    for p in (wav_a, wav_b):
        p.write_bytes(b"x")
    track = _make_track(
        db,
        tmp_path,
        lyrics=[{"text": "hai", "start": 5.0, "end": 7.0}],
    )
    track.source_path = str(wav_a)
    track.instrumental_path = str(wav_b)
    db.commit()

    trimmed = []

    def fake_detect(path):
        assert path == str(wav_a)
        return (4.0, 2.0)

    monkeypatch.setattr("app.pipeline.runner.detect_silence_edges", fake_detect)
    monkeypatch.setattr(
        "app.pipeline.runner.trim_file",
        lambda path, lead, tail: trimmed.append((path, lead, tail)) or True,
    )

    normalize_silence(track, db)

    assert sorted(p for p, _, _ in trimmed) == sorted([str(wav_a), str(wav_b)])
    assert all(lead == 4.0 and tail == 2.0 for _, lead, tail in trimmed)
    assert track.lead_trim == 4.0
    assert track.duration == 24.0
    assert track.lyrics == [{"text": "hai", "start": 1.0, "end": 3.0}]


def test_normalize_silence_is_noop_when_no_silence(db, tmp_path, monkeypatch):
    wav = tmp_path / "song.wav"
    wav.write_bytes(b"x")
    track = _make_track(db, tmp_path, lyrics=[{"text": "a", "start": 1.0, "end": 2.0}])
    track.source_path = str(wav)
    track.instrumental_path = str(wav)
    db.commit()

    monkeypatch.setattr(
        "app.pipeline.runner.detect_silence_edges", lambda path: (0.0, 0.0)
    )
    monkeypatch.setattr(
        "app.pipeline.runner.trim_file",
        lambda *a: (_ for _ in ()).throw(AssertionError("must not trim")),
    )

    normalize_silence(track, db)

    assert track.lead_trim == 0.0
    assert track.duration == 30.0
    assert track.lyrics == [{"text": "a", "start": 1.0, "end": 2.0}]


def test_worker_picks_tracks_that_still_need_trimming(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db import Base
    from app.jobs.worker import next_trim_track

    engine = create_engine(f"sqlite:///{tmp_path}/w.db")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    u = User(username="u", password_hash="x")
    db.add(u)
    db.flush()
    old = Track(user_id=u.id, youtube_url="u", status="ready", instrumental_path="/x.m4a")
    done = Track(
        user_id=u.id,
        youtube_url="u",
        status="ready",
        instrumental_path="/y.m4a",
        lead_trim=0.0,
    )
    db.add_all([old, done])
    db.commit()
    assert next_trim_track(Session).id == old.id
    old.lead_trim = 2.0
    db.commit()
    assert next_trim_track(Session) is None
    db.close()
    engine.dispose()
