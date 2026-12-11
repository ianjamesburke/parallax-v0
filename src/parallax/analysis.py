"""parallax.analysis — what a finished video is made of, as observable facts.

`analyze(video)` writes one typed file: where the cuts are, what is said and
when, and (with `visual=True`, paid) what is visible in each shot. No
interpretation: later tools compare these files and match cut times.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import tempfile
import time
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import usage
from .audio import NoWordsError, transcribe_words
from .context import current_session_id
from .ffmpeg_utils import detect_cuts, run_ffmpeg
from .log import get_logger
from .shim import is_test_mode

log = get_logger("analysis")

# Tuned on a 554 s, 200-shot reference ad: sampled detections scoring above 0.25 were all real
# cuts; between 0.15 and 0.25 about half were fast motion inside one shot.
CUT_THRESHOLD = 0.25
# A flash transition scores on 2-3 frames up to 0.1 s apart; the shortest real shots seen were 0.17 s.
CUT_MERGE_WITHIN_S = 0.15
# Rounded up from a live run on 2026-12-10: $0.0063 billed for 9 shots of a 360x640 video
# ($0.00076 with two frames, $0.00047 with one).
SHOT_DESCRIBE_ESTIMATE_USD = 0.001
# Longest frame side sent to the vision model; bounds image tokens on large sources.
_FRAME_MAX_PX = 768

_DESCRIBE_PROMPT = (
    "These frames are from one shot of a video, in time order. "
    "Report only what is visible in them, following the schema field descriptions."
)


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    duration_s: float
    width: int
    height: int
    fps: float


class Word(BaseModel):
    model_config = ConfigDict(extra="forbid")

    word: str
    start: float
    end: float


class ShotVisual(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(description="One sentence: who does what, where.")
    shot_size: Literal["extreme_close", "close", "medium", "wide", "screen_or_graphic"] = Field(
        description=(
            "How much of the main subject the frame holds: extreme_close (a detail such as eyes, a hand, "
            "part of a product), close (head and shoulders, or one object filling the frame), medium (waist up), "
            "wide (full body or the whole setting), screen_or_graphic (screen recording, UI, title card, chart "
            "or other graphic with no camera framing)."
        )
    )
    # Not named `medium`: that name pulled shot_size to "medium" on a wide shot in 4 of 4 live calls (2026-12-10).
    imagery: Literal["live_action", "3d_animation", "2d_illustration", "motion_graphics", "screen_recording"] = Field(
        description=(
            "What kind of imagery the shot is, the dominant one: live_action (filmed people, places or objects), "
            "3d_animation (rendered 3D characters or scenes), 2d_illustration (drawn or painted flat artwork), "
            "motion_graphics (kinetic type, diagrams, UI-style animation), screen_recording (a captured device or app screen)."
        )
    )
    on_screen_text: str = Field(
        description="All text visible in the frames, verbatim, in reading order, each distinct text once; empty string if none."
    )
    has_person: bool = Field(description="A person or human-like character is visible.")
    has_brand: bool = Field(description="A logo or a product is visible.")


class Shot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(description="1-based position in the video.")
    start_s: float
    end_s: float
    text: str = Field(description="Words spoken inside the shot (by word midpoint), space-joined.")
    visual: ShotVisual | None = Field(default=None, description="Present only when analyzed with --visual.")


class Analysis(BaseModel):
    """Observable facts about one video, written by `parallax analyze`."""

    model_config = ConfigDict(extra="forbid")

    source: Source
    words: list[Word]
    shots: list[Shot]


def probe_source(video: Path) -> tuple[Source, bool]:
    """Return the video's measured facts and whether it has an audio stream."""
    try:
        proc = run_ffmpeg(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,avg_frame_rate:format=duration",
             "-of", "json", str(video)],
            capture_output=True, text=True,
        )
    except FileNotFoundError as exc:
        raise ValueError("ffprobe is required for analyze; install ffmpeg.") from exc
    if proc.returncode:
        raise ValueError(f"ffprobe could not read {video}: {proc.stderr.strip()}")
    info = json.loads(proc.stdout)
    streams = info.get("streams", [])
    picture = next((s for s in streams if s.get("codec_type") == "video"), None)
    if picture is None:
        raise ValueError(f"{video} has no video stream; analyze needs a video file.")
    try:
        fps = float(Fraction(picture["avg_frame_rate"]))
        duration = float(info["format"]["duration"])
    except (KeyError, ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"ffprobe reported no frame rate or duration for {video}: {proc.stdout.strip()}") from exc
    with video.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    source = Source(path=str(video), sha256=digest, duration_s=round(duration, 3),
                    width=picture["width"], height=picture["height"], fps=round(fps, 3))
    return source, any(s.get("codec_type") == "audio" for s in streams)


def shot_cuts(video: Path, duration_s: float) -> list[float]:
    """Cut times strictly inside the video, flash and dissolve runs merged to one cut."""
    cuts = detect_cuts(video, CUT_THRESHOLD, merge_within_s=CUT_MERGE_WITHIN_S)
    return [t for t in cuts if 0.0 < t < duration_s]


def build_shots(duration_s: float, cuts: list[float], words: list[dict]) -> list[Shot]:
    """Split [0, duration] at `cuts`; each word goes to the shot holding its midpoint."""
    bounds = [0.0, *cuts, duration_s]
    spoken: list[list[str]] = [[] for _ in bounds[1:]]
    for w in words:
        spoken[bisect_right(cuts, (w["start"] + w["end"]) / 2)].append(w["word"])
    return [
        Shot(index=i, start_s=round(start, 3), end_s=round(end, 3), text=" ".join(text))
        for i, (start, end, text) in enumerate(zip(bounds, bounds[1:], spoken), 1)
    ]


def _frame_times(shot: Shot) -> list[float]:
    length = shot.end_s - shot.start_s
    if length < 1.0:
        return [shot.start_s + length / 2]
    return [shot.start_s + length / 4, shot.start_s + 3 * length / 4]


def _extract_frames(video: Path, shot: Shot, tmp: Path) -> list[Path]:
    frames = []
    for n, at in enumerate(_frame_times(shot)):
        frame = tmp / f"shot-{shot.index:04d}-{n}.jpg"
        proc = run_ffmpeg(
            ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{at:.3f}", "-i", str(video),
             "-frames:v", "1", "-vf",
             f"scale='min({_FRAME_MAX_PX},iw)':'min({_FRAME_MAX_PX},ih)':force_original_aspect_ratio=decrease",
             "-q:v", "3", str(frame)],
            capture_output=True, text=True,
        )
        if proc.returncode or not frame.is_file():
            raise RuntimeError(f"could not extract a frame at {at:.3f}s for shot {shot.index} of {video}: {proc.stderr.strip()}")
        frames.append(frame)
    return frames


def _describe_shot(shot: Shot, frames: list[Path], model: str) -> ShotVisual:
    from .openrouter import describe_frames
    from .openrouter.retry import _is_transient_network_error

    attempt = 0
    while True:
        try:
            raw = describe_frames(frames, _DESCRIBE_PROMPT, ShotVisual.model_json_schema(), model=model)
        except Exception as exc:
            attempt += 1
            if attempt == 3 or not _is_transient_network_error(exc):
                raise RuntimeError(
                    f"vision call failed for shot {shot.index} with model {model} ({type(exc).__name__}: {exc}). "
                    "If the model was retired, update _SHOT_DESCRIBE_MODEL in src/parallax/openrouter/image.py."
                ) from exc
            time.sleep(2 ** (attempt - 1))
            continue
        try:
            return ShotVisual.model_validate_json(raw)
        except ValueError as exc:
            raise RuntimeError(f"model {model} returned JSON that does not match the shot schema for shot {shot.index}: {raw[:300]}") from exc


def describe_shots(video: Path, shots: list[Shot], *, parallel: int = 4) -> None:
    """Fill `shot.visual` for every shot with one vision call per shot (one or two frames each).

    Paid. Callers print the estimate first. Records one usage row per video, also when a call fails
    partway, so billed spend is never lost.
    """
    from .openrouter import capture_cost
    from .openrouter.image import _SHOT_DESCRIBE_MODEL as model

    test = is_test_mode()
    started = time.monotonic()
    with capture_cost() as cost:
        try:
            if test:
                for shot in shots:
                    shot.visual = ShotVisual(description="test-mode stub: no vision call was made", shot_size="medium",
                                             imagery="live_action", on_screen_text="", has_person=False, has_brand=False)
            else:
                with tempfile.TemporaryDirectory(prefix="parallax-analyze-") as tmp, \
                        ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
                    # Every frame first: a local failure must surface before any paid call.
                    frames = list(pool.map(lambda shot: _extract_frames(video, shot, Path(tmp)), shots))
                    # copy_context: worker threads must append billed cost to this scope.
                    futures = [pool.submit(contextvars.copy_context().run, _describe_shot, shot, shot_frames, model)
                               for shot, shot_frames in zip(shots, frames)]
                    for shot, future in zip(shots, futures):
                        shot.visual = future.result()
        finally:
            usage.record(
                session_id=current_session_id.get(), backend="shim" if test else "openrouter",
                alias="shot-describe", fal_id=model, tier="vision",
                prompt=f"{len(shots)} shots of {video.name}", output_path="",
                duration_ms=int((time.monotonic() - started) * 1000), cost_usd=sum(cost.billed),
                cost_source="test" if test else "billed" if cost.billed else "unknown",
                generation_ids=cost.generation_ids, test_mode=test,
            )


def require_vision_key() -> None:
    """Fail before any slow local work when a paid run has no key."""
    from .openrouter import _check_key

    if not is_test_mode():
        _check_key()


def print_visual_estimate(command: str, shot_count: int) -> None:
    from .preflight import print_estimate

    if not is_test_mode():
        print_estimate(f"{command}: {shot_count} shots", shot_count * SHOT_DESCRIBE_ESTIMATE_USD)


def analyze(video: str | Path, *, out_path: str | Path | None = None, visual: bool = False) -> tuple[Analysis, Path]:
    """Analyze one video and write `<stem>.analysis.json` next to it (or `out_path`)."""
    video_path = Path(video).expanduser().resolve()
    if not video_path.is_file():
        raise FileNotFoundError(f"analyze: video not found: {video_path}")
    if visual:
        require_vision_key()
    source, has_audio = probe_source(video_path)
    cuts = shot_cuts(video_path, source.duration_s)
    words: list[dict] = []
    if has_audio:
        with tempfile.TemporaryDirectory(prefix="parallax-analyze-") as tmp:
            try:
                words = transcribe_words(str(video_path), str(Path(tmp) / "words.json"))
            except NoWordsError:
                log.info("analyze: no spoken words in %s", video_path)
    shots = build_shots(source.duration_s, cuts, words)
    if visual:
        print_visual_estimate("analyze --visual", len(shots))
        describe_shots(video_path, shots)
    result = Analysis(source=source, words=[Word(**w) for w in words], shots=shots)
    target = Path(out_path).expanduser().resolve() if out_path else video_path.with_name(f"{video_path.stem}.analysis.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(result.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
    return result, target
