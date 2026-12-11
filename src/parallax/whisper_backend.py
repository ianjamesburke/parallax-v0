"""parallax.whisper_backend — WhisperX backend for word-level timestamps.

Single source of truth for:
- PARALLAX_WHISPER_MODEL / PARALLAX_WHISPER_DEVICE / PARALLAX_WHISPER_COMPUTE config
- Transcribing a wav to word-level timestamps via WhisperX

Output shape: [{"word": str, "start": float, "end": float}, ...]
"""
from __future__ import annotations

import importlib
import logging
import os
from pathlib import Path
from threading import RLock
from unittest.mock import patch

from .text_expand import expand_digits

log = logging.getLogger("parallax.whisper_backend")

_DEFAULT_MODEL = "base.en"
_DEFAULT_DEVICE = "cpu"
_DEFAULT_COMPUTE = "int8"

_whisperx = None
_alignment_lock = RLock()

ALIGN_INSTALL_MESSAGE = (
    "Word alignment needs the optional 'align' extra. Install it with: "
    'uv tool install --python 3.11 --force "parallax[align] @ git+https://github.com/ianjamesburke/parallax-v0"'
)


class AlignmentUnavailable(ImportError):
    """WhisperX is not installed in this environment."""


def _require_whisperx():
    global _whisperx
    if _whisperx is None:
        try:
            import whisperx
        except ImportError as exc:
            raise AlignmentUnavailable(ALIGN_INSTALL_MESSAGE) from exc
        _whisperx = whisperx
    return _whisperx


class _WholeTextSplitter:
    def span_tokenize(self, text: str) -> list[tuple[int, int]]:
        return [(0, len(text))] if text else []


def _no_nltk_download(*args, **kwargs):
    raise RuntimeError("WhisperX attempted to download NLTK data during alignment")


def _align_without_punkt(whisperx, *args, **kwargs):
    # Recent WhisperX versions import alignment lazily; older versions expose it
    # directly. Patching its loader only affects sentence grouping, not alignment.
    alignment = getattr(whisperx, "alignment", None)
    if alignment is None:
        alignment = importlib.import_module("whisperx.alignment")
    if not hasattr(alignment, "nltk_load"):
        raise RuntimeError("WhisperX alignment no longer exposes nltk_load; update the alignment integration")
    with _alignment_lock, patch.object(alignment, "nltk_load", return_value=_WholeTextSplitter()), \
            patch.object(alignment.nltk, "download", side_effect=_no_nltk_download):
        return whisperx.align(*args, **kwargs)


def get_config() -> tuple[str, str, str]:
    """Return (model_name, device, compute_type) from env with defaults."""
    return (
        os.environ.get("PARALLAX_WHISPER_MODEL", _DEFAULT_MODEL),
        os.environ.get("PARALLAX_WHISPER_DEVICE", _DEFAULT_DEVICE),
        os.environ.get("PARALLAX_WHISPER_COMPUTE", _DEFAULT_COMPUTE),
    )


def transcribe_wav(wav_path: str, label: str = "") -> list[dict]:
    """Transcribe a wav file to word-level timestamps using WhisperX.

    Returns [{"word": str, "start": float, "end": float}, ...].
    Raises RuntimeError if 0 words are produced.
    """
    _require_whisperx()
    model_name, device, compute_type = get_config()
    display = label or Path(wav_path).name
    log.info("whisper_backend: transcribing %s with whisperx (%s, %s)", display, model_name, device)
    model = _whisperx.load_model(model_name, device=device, compute_type=compute_type)  # type: ignore[union-attr]
    audio = _whisperx.load_audio(wav_path)  # type: ignore[union-attr]
    result = model.transcribe(audio, batch_size=8)

    language = result.get("language", "en")
    log.info("whisper_backend: detected language=%s, %d segments", language, len(result.get("segments", [])))

    align_model, metadata = _whisperx.load_align_model(language_code=language, device=device)  # type: ignore[union-attr]

    words: list[dict] = []
    for segment in result["segments"]:
        tokens = str(segment["text"]).split()
        if not tokens:
            continue
        # WhisperX gives a character missing from the alignment model's alphabet (digits, $, %) one audio
        # frame, so "$500,000" gets 8 frames for "five hundred thousand dollars" and every later word in
        # the segment lands early. Align the spoken form, then give each original word its span.
        # shortcut: English number words only, and expand_digits skips 4-digit numbers and decimals;
        # upgrade when a non-English or year-heavy job needs numerals timed.
        spoken = [expand_digits(t) if language == "en" else t for t in tokens]
        aligned = _align_without_punkt(
            _whisperx,
            [{**segment, "text": " ".join(spoken)}], align_model, metadata, audio,
            device=device, return_char_alignments=False,
        ).get("word_segments", [])
        counts = [len(s.split()) for s in spoken]
        if not aligned:
            log.warning("whisper_backend: segment at %.2fs could not be aligned; its %d words are dropped", segment["start"], len(tokens))
            continue
        if len(aligned) != sum(counts):
            raise RuntimeError(
                f"whisper_backend: WhisperX returned {len(aligned)} aligned words for a segment of {sum(counts)} "
                f"at {segment['start']:.2f}s; its word splitting no longer matches transcribe_wav's regrouping."
            )
        at = 0
        for token, count in zip(tokens, counts):
            timed = [w for w in aligned[at:at + count] if w.get("start") is not None and w.get("end") is not None]
            at += count
            if timed:
                words.append({"word": token, "start": round(float(timed[0]["start"]), 3), "end": round(float(timed[-1]["end"]), 3)})
    return words
