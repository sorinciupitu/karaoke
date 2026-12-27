import os
import traceback

from ..config import settings
from ..db import SessionLocal
from ..models import Track, UserSettings
from .download import download, ensure_wav_source
from .encode import encode_to_m4a
from .key_detect import detect_bpm, detect_key
from .lyrics import dedupe_lines, drop_junk_lines, group_words
from .ollama import correct_lines
from .separate import separate
from .silence import (
    clear_pitched_cache,
    detect_silence_edges,
    shift_timestamps,
    trim_file,
)
from .sources import fetch_synced_lyrics
from .transcribe import transcribe


def _lines_to_json(lines) -> list[dict]:
    return [{"text": l.text, "start": l.start, "end": l.end} for l in lines]


_TRIM_EXTS = (".wav", ".m4a", ".mp4", ".aac", ".mp3", ".ogg", ".opus", ".webm")



def _audio_files(track: Track) -> list[str]:
    paths: list[str] = []
    for p in (
        track.original_path,
        track.instrumental_path,
        track.vocals_path,
        track.source_path,
    ):
        if (
            p
            and p not in paths
            and p.lower().endswith(_TRIM_EXTS)
            and os.path.exists(p)
        ):
            paths.append(p)
    return paths


def normalize_silence(track: Track, db) -> None:
    """Cut long leading/trailing silence from a track's audio files.

    One set of bounds is applied to every file (original, instrumental,
    vocals and the WAV source), so the stems stay aligned. Lyric timestamps
    and the stored duration move by the same amount. Safe to run again: an
    already-trimmed file has no silence left at its edges.
    """
    try:
        paths = _audio_files(track)
        if not paths:
            track.lead_trim = track.lead_trim or 0.0
            db.commit()
            return
        detect_on = track.source_path if track.source_path in paths else paths[0]
        lead, tail = detect_silence_edges(detect_on)
        if lead <= 0 and tail <= 0:
            track.lead_trim = track.lead_trim or 0.0
            db.commit()
            return
        for path in paths:
            trim_file(path, lead, tail)
            clear_pitched_cache(path)
        if lead > 0 and track.lyrics:
            track.lyrics = shift_timestamps(track.lyrics, -lead)
        if track.duration:
            track.duration = max(0.0, round(track.duration - lead - tail, 3))
        track.lead_trim = round((track.lead_trim or 0.0) + lead, 3)
        db.commit()
    except Exception:
        traceback.print_exc()
        try:
            track.lead_trim = track.lead_trim or 0.0
            db.commit()
        except Exception:
            pass


def normalize_track_silence(track_id: int, session_factory=None) -> None:
    factory = session_factory or SessionLocal
    db = factory()
    try:
        track = db.get(Track, track_id)
        if track is None:
            return
        normalize_silence(track, db)
    finally:
        db.close()


def _separation_model(track: Track, db) -> str:
    """Per-track override, else the user's setting, else the global default."""
    if track.demucs_model:
        return track.demucs_model
    us = db.get(UserSettings, track.user_id)
    if us and us.demucs_model:
        return us.demucs_model
    return settings.DEMUCS_MODEL


def _transcribe_with_progress(track: Track, db, prompt: str | None = None) -> list:
    """Transcribe vocals, updating track.progress as segments stream in."""
    track.progress = 0
    db.commit()
    last = {"t": 0.0}

    def cb(current_time: float) -> None:
        dur = track.duration or 0.0
        if dur <= 0:
            return
        import time

        now = time.time()
        if now - last["t"] < 2.0:
            return
        pct = max(1, min(95, int(current_time / dur * 100)))
        track.progress = pct
        db.commit()
        last["t"] = now

    return transcribe(
        track.vocals_path,
        track.language,
        settings.WHISPER_MODEL,
        settings.MODELS_DIR,
        initial_prompt=prompt or None,
        progress_cb=cb,
    )


def _apply_lyrics(track: Track, db, mode: str) -> None:
    try:
        if mode == "transcribe":
            if not track.vocals_path:
                track.lyrics = track.lyrics or []
            else:
                words = _transcribe_with_progress(track, db)
                lines = drop_junk_lines(correct_lines(dedupe_lines(group_words(words))))
                track.lyrics = _lines_to_json(lines)
                track.lyrics_source = "whisper"
        elif mode == "resync":
            if not track.vocals_path:
                track.lyrics = track.lyrics or []
            else:
                prompt = "\n".join(l["text"] for l in (track.lyrics or [])).strip()
                words = _transcribe_with_progress(track, db, prompt=prompt)
                new_lines = drop_junk_lines(dedupe_lines(group_words(words)))
                edited = track.lyrics or []
                if len(new_lines) == len(edited):
                    # preserve the user's edited text, only re-time it
                    track.lyrics = [
                        {"text": old["text"], "start": nl.start, "end": nl.end}
                        for old, nl in zip(edited, new_lines)
                    ]
                else:
                    track.lyrics = _lines_to_json(new_lines)
                track.lyrics_source = track.lyrics_source or "whisper"
        else:  # "auto": real lyrics first, AI transcription as fallback
            # Provider timings start at the untrimmed original, so compare
            # with the full length and shift the lines back after cutting
            # the silence from the start.
            lead = track.lead_trim or 0.0
            hit = fetch_synced_lyrics(
                track.title, track.artist, (track.duration or 0.0) + lead
            )
            if hit is not None:
                lines = _lines_to_json(hit.lines)
                if lead > 0:
                    lines = shift_timestamps(lines, -lead)
                track.lyrics = lines
                track.lyrics_source = hit.source
            elif track.vocals_path:
                words = _transcribe_with_progress(track, db)
                lines = drop_junk_lines(correct_lines(dedupe_lines(group_words(words))))
                track.lyrics = _lines_to_json(lines)
                track.lyrics_source = "whisper"
            else:
                track.lyrics = []
                track.lyrics_source = None
        track.progress = 100
        track.lyrics_status = "ready"
    except Exception as e:
        traceback.print_exc()
        track.lyrics_status = "failed"
        track.error = f"versuri: {e}"
    db.commit()


def fill_track_metadata(track_id: int, session_factory=None) -> None:
    """Backfill musical key / BPM for tracks processed before they were stored."""
    factory = session_factory or SessionLocal
    db = factory()
    try:
        track = db.get(Track, track_id)
        if track is None or not track.instrumental_path:
            return
        if track.musical_key is None:
            track.musical_key = detect_key(track.instrumental_path)
        if track.bpm is None:
            track.bpm = detect_bpm(track.instrumental_path)
        db.commit()
    except Exception:
        pass
    finally:
        db.close()


def run_lyrics(track_id: int, mode: str | None = None, session_factory=None) -> None:
    factory = session_factory or SessionLocal
    db = factory()
    try:
        track = db.get(Track, track_id)
        if track is None:
            return
        mode = mode or track.lyrics_mode or "auto"
        # Older tracks may still need their silence normalization; do it
        # before timing lyrics so the timestamps match the trimmed audio.
        if track.lead_trim is None and track.status == "ready":
            normalize_silence(track, db)
        track.lyrics_status = "syncing"
        track.lyrics_mode = None
        db.commit()
        _apply_lyrics(track, db, mode)
    finally:
        db.close()


def run_track(track_id: int, session_factory=None) -> None:
    factory = session_factory or SessionLocal
    db = factory()
    try:
        track = db.get(Track, track_id)
        if track is None or track.status in ("ready", "failed"):
            return

        # 1. download
        if not track.original_path:
            track.status = "downloading"
            track.progress = 10
            db.commit()
            try:
                res = download(track.youtube_url, settings.MEDIA_DIR)
            except Exception as e:
                traceback.print_exc()
                track.status = "failed"
                track.error = f"descărcare: {e}"
                db.commit()
                return
            track.original_path = res.original_path
            track.source_path = res.original_path
            track.title = res.title
            track.artist = res.artist
            track.duration = res.duration
            track.youtube_id = res.youtube_id
            db.commit()

        # 2. separate (skipped for already-instrumental uploads)
        if track.needs_separation and not (
            track.instrumental_path and track.vocals_path
        ):
            track.status = "separating"
            track.progress = 30
            db.commit()
            # Resolve the source WAV; if the stored source was deleted, re-derive
            # it from the (compressed) original so reprocessing never breaks.
            src = ensure_wav_source(track.source_path, track.original_path)
            if not src:
                track.status = "failed"
                track.error = "separare: sursa audio lipsește"
                db.commit()
                return
            if src != track.source_path:
                track.source_path = src
                db.commit()
            model = _separation_model(track, db)
            try:
                res = separate(
                    src, settings.MEDIA_DIR, settings.MODELS_DIR, model_name=model
                )
            except Exception as e:
                traceback.print_exc()
                track.status = "failed"
                track.error = f"separare: {e}"
                db.commit()
                return
            track.instrumental_path = res.instrumental_path
            track.vocals_path = res.vocals_path
            track.demucs_model = model
            track.progress = 60
            db.commit()

        # 2.4 cut long leading/trailing silence so every song starts and ends
        #     with music (the same crossfade setting then feels the same).
        normalize_silence(track, db)

        # 2.5 detect the musical key and tempo from the instrumental
        if track.musical_key is None and track.instrumental_path:
            try:
                track.musical_key = detect_key(track.instrumental_path)
                db.commit()
            except Exception:
                pass
        if track.bpm is None and track.instrumental_path:
            try:
                track.bpm = detect_bpm(track.instrumental_path)
                db.commit()
            except Exception:
                pass

        # 3. encode (atomic; bounded retries before marking failed).
        #    Lyrics are handled separately (see run_lyrics) so the track becomes
        #    playable immediately, while transcription continues in the background.
        if track.status != "ready":
            track.status = "encoding"
            track.progress = 80
            db.commit()
            try:
                inst = encode_to_m4a(
                    track.instrumental_path, track.instrumental_path + ".m4a"
                )
                if track.original_path and track.original_path != track.instrumental_path:
                    orig = encode_to_m4a(
                        track.original_path, track.original_path + ".m4a"
                    )
                else:
                    orig = inst
                voc = (
                    encode_to_m4a(track.vocals_path, track.vocals_path + ".m4a")
                    if track.vocals_path
                    else None
                )
            except Exception as e:
                traceback.print_exc()
                track.error_count = (track.error_count or 0) + 1
                track.error = f"encodare: {e}"
                if track.error_count >= 3:
                    track.status = "failed"
                db.commit()
                return
            track.instrumental_path = inst
            track.original_path = orig
            track.vocals_path = voc
            track.error_count = 0
            track.status = "ready"
            track.progress = 100
            db.commit()
    finally:
        db.close()
