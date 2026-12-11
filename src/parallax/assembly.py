"""Video assembly: scene alignment, Ken Burns stills, and clip-mode concat.

`align_scenes` assigns contiguous start/end times so the video timeline
covers the audio timeline 1:1 (including leading and trailing silence).
`ken_burns_assemble` builds a draft from stills + a voiceover. The
clip-mode pair (`assemble_clip_video` + `_make_clip_segment`) handles
projects whose scenes already have video clips. `_zoom_filter` and
`_make_kb_clip` are the per-scene primitives shared between paths.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path

from .ffmpeg_utils import _get_ffmpeg, _ffmpeg_has_drawtext, _get_drawtext_ffmpeg, parse_resolution, pipe_rawvideo_frames, run_ffmpeg
from .log import get_logger
from .shim import is_test_mode, output_dir
from .captions.styles import _FONTS_DIR
from .text_expand import expand_digits

log = get_logger(__name__)

_ASSEMBLY_FPS = 30


def _norm_word(w: str) -> str:
    """Strip punctuation and lowercase for TTS↔plan word comparison."""
    return re.sub(r'[^\w]', '', w).lower()


def _find_scene_end(
    words: list[dict],
    cursor: int,
    plan_words: list[str],
    window_cap: int | None = None,
    freq_map: dict[str, int] | None = None,
    min_start_idx: int | None = None,
) -> int | None:
    """Find the TTS word index where a scene ends by matching its last content word.

    Searches forward from *cursor* in a window proportional to the expected
    word count.  Falls back to second-to-last word if the last one isn't found
    (handles TTS mangling proper nouns like "Shilajit" → "Shiligid").

    When freq_map is supplied, anchor selection is uniqueness-weighted: the
    rarest content word appearing exactly once in the full transcript is tried
    first (unambiguous by construction). If no unique word exists, the last-
    word strategy is used with n-gram context verification (2 preceding words
    must also match) to reduce false positives on common vocabulary.

    window_cap: hard upper bound on the search window (prevents cross-scene
    word stealing when adjacent scenes share vocabulary).
    min_start_idx: when set, only accept matches at or after this index.
    Used by the fallback recovery path to skip past a known bad anchor.
    """
    content_words = [w for w in plan_words if _norm_word(w)]
    if not content_words:
        return None

    expected = len(content_words)
    window_end = min(cursor + expected * 2 + 5, len(words))
    if window_cap is not None:
        window_end = min(window_end, window_cap)

    lo = max(min_start_idx if min_start_idx is not None else 0, cursor)
    normed_content = [_norm_word(w) for w in content_words]

    if freq_map is not None:
        # Prefer the latest unique (freq=1) content word as the anchor — it
        # is unambiguous by construction and requires no context verification.
        unique_candidates = [
            (i, nw) for i, nw in enumerate(normed_content)
            if freq_map.get(nw, 0) == 1
        ]
        if unique_candidates:
            ci, target = max(unique_candidates, key=lambda x: x[0])
            is_last = ci == len(normed_content) - 1
            offset = len(normed_content) - 1 - ci
            for i in range(window_end - 1, max(lo - 1, -1), -1):
                if _norm_word(words[i]["word"]) == target:
                    return i if is_last else min(i + offset, len(words) - 1)
        else:
            # No unique word — fall back to last-word strategy but verify
            # up to 2 preceding words also match before accepting.
            for ci in range(len(normed_content) - 1, max(len(normed_content) - 4, -1), -1):
                target = normed_content[ci]
                is_last = ci == len(normed_content) - 1
                offset = len(normed_content) - 1 - ci
                for i in range(window_end - 1, max(lo - 1, -1), -1):
                    if _norm_word(words[i]["word"]) == target:
                        ctx_ok = True
                        for k in range(1, min(3, ci + 1)):
                            wi, pi = i - k, ci - k
                            if wi < lo or wi < 0 or pi < 0:
                                break
                            if _norm_word(words[wi]["word"]) != normed_content[pi]:
                                ctx_ok = False
                                break
                        if ctx_ok:
                            return i if is_last else min(i + offset, len(words) - 1)

    # Original strategy: last word then second-to-last (no context check).
    for target_word in reversed(content_words[-2:]):
        target = _norm_word(target_word)
        for i in range(window_end - 1, max(lo - 1, -1), -1):
            if _norm_word(words[i]["word"]) == target:
                if target_word is content_words[-1]:
                    return i
                return min(i + 1, len(words) - 1)
    return None


def _cross_check_transcript(scenes: list[dict], words: list[dict]) -> None:
    """Compare TTS words against plan vo_text; fix substitutions in place.

    Uses difflib to align plan words against TTS words per scene. For
    same-count replacements (1:1, 2:2, etc.) where the concatenated
    normalized forms differ, patches the TTS word text to match the plan
    so captions display the script text, not TTS hallucinations.
    Merges/splits (different word counts) are logged but left alone since
    the timing doesn't map.
    """
    from difflib import SequenceMatcher

    cursor = 0
    for scene in scenes:
        vo_text = scene.get("vo_text", "").strip()
        if not vo_text:
            continue
        plan_tokens = re.sub(r'\[[^\]]*\]', '', vo_text).split()
        plan_content = [(i, w) for i, w in enumerate(plan_tokens) if _norm_word(w)]
        plan_normed = [_norm_word(w) for _, w in plan_content]

        start_s = scene.get("start_s")
        end_s = scene.get("end_s")
        if start_s is None or end_s is None:
            continue

        scene_tts: list[dict] = []
        while cursor < len(words) and words[cursor]["end"] <= end_s + 0.01:
            scene_tts.append(words[cursor])
            cursor += 1

        tts_normed = [_norm_word(w["word"]) for w in scene_tts]

        sm = SequenceMatcher(None, plan_normed, tts_normed)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "replace":
                continue
            plan_chunk = "".join(plan_normed[i1:i2])
            tts_chunk = "".join(tts_normed[j1:j2])
            if plan_chunk == tts_chunk:
                continue

            plan_span = [plan_tokens[idx] for idx, _ in plan_content[i1:i2]]
            tts_raw = " ".join(w["word"] for w in scene_tts[j1:j2])
            t = scene_tts[j1]["start"] if j1 < len(scene_tts) else 0.0

            if (i2 - i1) == (j2 - j1):
                for k, tts_word in enumerate(scene_tts[j1:j2]):
                    tts_word["word"] = plan_span[k]
                log.info(
                    "Scene %s caption fix: %r → %r (at %.2fs)",
                    scene.get("index", "?"), tts_raw, " ".join(plan_span), t,
                )
            else:
                log.warning(
                    "Scene %s transcript mismatch: plan=%r tts=%r (at %.2fs) — fix: add `pronunciations: {%r: <phonetic>}` to plan",
                    scene.get("index", "?"), " ".join(plan_span), tts_raw, t, " ".join(plan_span),
                )


def align_scenes_obj(scenes: list[dict], words_payload: list[dict] | dict) -> list[dict]:
    """Assign start_s/end_s/duration_s so scenes form a contiguous cover of the audio.

    scenes: list of {index, vo_text, ...}
    words_payload: either [{word, start, end}, ...] or {"words": [...], "total_duration_s": float}.
                   When `total_duration_s` is supplied the final scene is
                   extended to that value so the assembled video matches the
                   audio length exactly — without it, trailing silence past
                   the last word plays on after the picture ends.

    Invariants enforced on output:
      - scenes[0].start_s == 0          (covers any leading silence)
      - scenes[i].start_s == scenes[i-1].end_s  for i > 0 (no gaps)
      - scenes[-1].end_s == total_duration_s    (covers trailing silence)
      - duration_s = end_s - start_s

    These guarantee the video timeline is 1:1 with the audio timeline, so
    scene cuts land on actual word boundaries and the final mux preserves
    the full voiceover end-to-end.

    Returns updated scenes list.
    """
    from collections import Counter

    payload = words_payload
    words: list[dict] = payload if isinstance(payload, list) else payload.get("words", [])

    # Corpus frequency map for uniqueness-weighted anchor selection.
    freq_map: dict[str, int] = Counter(
        nw for w in words if (nw := _norm_word(w["word"]))
    )

    # Pre-compute proportional word-count caps so _find_scene_end can't steal
    # words from an adjacent scene that shares vocabulary (Bug 2 fix).
    # Each scene gets a hard window_cap = proportional TTS word index + 2-word slack.
    scene_word_counts = []
    for scene in scenes:
        vo = scene.get("vo_text", "").strip()
        pw = re.sub(r'\[[^\]]*\]', '', expand_digits(vo)).split() if vo else []
        scene_word_counts.append(len([w for w in pw if _norm_word(w)]))
    total_plan_words = sum(scene_word_counts)
    window_caps: list[int] = []
    if total_plan_words > 0:
        accum = 0
        for count in scene_word_counts:
            accum += count
            cap = round(accum / total_plan_words * len(words)) + 2
            window_caps.append(min(cap, len(words)))
    else:
        window_caps = [len(words)] * len(scenes)

    # Approximate avg word duration for short-scene warning.
    avg_word_dur = (float(words[-1]["end"]) / len(words)) if words else 1.0

    # Every scene pinned: the cuts are declared, not found in the words, so a pin says nothing
    # about which words a scene owns and must not move the word search.
    declared = all(s.get("duration_s") is not None for s in scenes)

    cursor = 0
    for scene, window_cap in zip(scenes, window_caps):
        vo_text = scene.get("vo_text", "").strip()
        if not vo_text:
            continue
        plan_words = re.sub(r'\[[^\]]*\]', '', expand_digits(vo_text)).split()
        content_count = len([w for w in plan_words if _norm_word(w)])

        end_idx = _find_scene_end(words, cursor, plan_words, window_cap=window_cap, freq_map=freq_map)
        if end_idx is None:
            if cursor + content_count > len(words):
                remaining = len(words) - cursor
                if remaining == 0 and content_count > 0:
                    log.warning(
                        "Scene %s: TTS audio ended early (0 words remain in transcript for %d planned words) — "
                        "the TTS model likely abridged or truncated the script. Switch to `voice_model: tts-gemini` "
                        "(e.g. `voice: Kore` or `Aoede`) or regenerate voiceover.",
                        scene.get("index", "?"), content_count,
                    )
                else:
                    log.warning("Scene %s: no match and only %d words remain; extending to end",
                                scene.get("index", "?"), remaining)
                content_count = remaining
            if content_count == 0:
                continue
            end_idx = cursor + content_count - 1

        word_start_s = words[cursor]["start"]
        scene["start_s"] = round(word_start_s, 3)
        scene["end_s"] = round(words[end_idx]["end"], 3)

        # Short-scene sanity check: warn and attempt fallback anchor recovery.
        detected_dur = scene["end_s"] - scene["start_s"]
        expected_min_dur = content_count * avg_word_dur * 0.5
        if content_count > 1 and detected_dur < expected_min_dur:
            log.warning(
                "Scene %s: detected duration %.2fs may be too short for %d words "
                "(expected ~%.2fs+); attempting fallback anchor search",
                scene.get("index", "?"), detected_dur, content_count, expected_min_dur,
            )
            fallback_idx = _find_scene_end(
                words, cursor, plan_words,
                window_cap=window_cap,
                freq_map=freq_map,
                min_start_idx=end_idx + 1,
            )
            if fallback_idx is not None:
                fallback_end_s = round(words[fallback_idx]["end"], 3)
                fallback_dur = fallback_end_s - scene["start_s"]
                if fallback_dur >= expected_min_dur:
                    log.info(
                        "aligner fallback applied for scene %s: moved boundary from %.2fs to %.2fs",
                        scene.get("index", "?"), scene["end_s"], fallback_end_s,
                    )
                    end_idx = fallback_idx
                    scene["end_s"] = fallback_end_s

        # Word coverage check: warn when TTS silently skipped this scene's text.
        # Fires before assembly so the user can catch it and rewrite/regen audio.
        assigned_count = end_idx - cursor + 1
        if content_count - assigned_count > 2:
            log.warning(
                "[WARNING] scene %s: expected %d words, transcript matched %d — "
                "likely TTS skip. Review audio before proceeding.",
                scene.get("index", "?"), content_count, assigned_count,
            )

        # Bug 1 fix: when duration_s is pinned on this scene, advance the
        # cursor to the first word at/after the pinned end so the next scene's
        # word search starts at the correct audio position.
        pinned_dur = scene.get("duration_s")
        if pinned_dur is not None and not declared:
            pinned_end_s = word_start_s + float(pinned_dur)
            new_cursor = len(words)
            for j in range(end_idx + 1, len(words)):
                if words[j]["start"] >= pinned_end_s - 0.01:
                    new_cursor = j
                    break
            cursor = new_cursor
        else:
            cursor = end_idx + 1

    # Resolve total audio duration. Required to cover trailing silence on
    # the last scene; without it the mux would clip the voiceover tail.
    if isinstance(payload, dict) and payload.get("total_duration_s") is not None:
        total = float(payload["total_duration_s"])
    else:
        total = float(words[-1]["end"]) if words else 0.0

    # Make scenes contiguous at the incoming scene's first spoken word.  The
    # search above already assigned that start, but replacing it with the
    # previous scene's last-word end makes every new visual lead its narration
    # by the whole inter-scene pause.  Let the outgoing visual hold that pause.
    # If word alignments actually overlap, do not cut away the outgoing word;
    # place the cut at its end and log the unavoidable late incoming visual.
    # Scene 0 absorbs leading silence; the final scene absorbs trailing silence.
    if scenes:
        scenes[0]["start_s"] = 0.0
        for i in range(1, len(scenes)):
            outgoing = scenes[i - 1]
            incoming = scenes[i]
            outgoing_last_end = float(outgoing.get("end_s", outgoing["start_s"]))
            incoming_first_start = float(incoming.get("start_s", outgoing_last_end))
            boundary = max(outgoing_last_end, incoming_first_start)
            if incoming_first_start < outgoing_last_end:
                log.warning(
                    "Scene %s: first word %.3fs overlaps previous last word %.3fs; "
                    "cutting after the outgoing word",
                    incoming.get("index", i), incoming_first_start, outgoing_last_end,
                )
            outgoing["end_s"] = round(boundary, 3)
            incoming["start_s"] = outgoing["end_s"]
        scenes[-1]["end_s"] = round(total, 3)
        for s in scenes:
            s["duration_s"] = round(s["end_s"] - s["start_s"], 2)

    log.info("align_scenes: %d scenes aligned, total=%.2fs", len(scenes), total)
    from . import runlog
    for s in scenes:
        runlog.event(
            "align.scene",
            level="DEBUG",
            index=s.get("index"),
            start_s=s.get("start_s"),
            end_s=s.get("end_s"),
            duration_s=s.get("duration_s"),
        )
    _cross_check_transcript(scenes, words)
    return scenes


def align_scenes(scenes_json: str, words_json: str) -> str:
    """JSON-string wrapper around align_scenes_obj for callers that use serialized data.

    scenes_json: JSON list of {index, vo_text, ...}
    words_json: JSON of either [{word, start, end}, ...] or {"words": [...], "total_duration_s": float}.
    Returns updated scenes as a JSON string.
    """
    scenes: list[dict] = json.loads(scenes_json)
    payload = json.loads(words_json)
    result = align_scenes_obj(scenes, payload)
    return json.dumps(result)


_SUPPORTED_XFADE_TRANSITIONS = frozenset({
    "fade", "fadeblack", "fadewhite", "dissolve", "pixelize",
    "wipeleft", "wiperight", "wipeup", "wipedown",
    "hlslice", "hrslice", "vuslice", "vdslice",
})


def _xfade_filter_complex(
    clip_paths: list[str],
    transitions: list[str | None],
    durations: list[float],
    transition_duration_s: list[float],
) -> str:
    """Build an ffmpeg filter_complex xfade chain for N clips.

    clips: already-rendered scene clips (each normalized to same codec/fps/res).
    transitions[i]: xfade transition name for clip i's ENTRY (index 0 = no-op).
    durations[i]: duration in seconds of clip i.
    transition_duration_s[i]: xfade duration for the transition at clip i's entry.

    Returns a filter_complex string that produces [vout] containing the full
    xfade-chained video.
    """
    n = len(clip_paths)
    if n < 2:
        raise ValueError("xfade requires at least 2 clips")

    parts: list[str] = []
    # Cumulative offset tracker: accounts for each overlap already consumed.
    cumulative_dur = durations[0]
    prev_label = "[0:v]"

    for i in range(1, n):
        trans = transitions[i] or "fade"
        if trans not in _SUPPORTED_XFADE_TRANSITIONS:
            raise ValueError(
                f"Unknown xfade transition {trans!r}. "
                f"Supported: {sorted(_SUPPORTED_XFADE_TRANSITIONS)}"
            )
        tdur = transition_duration_s[i]
        # Clamp transition duration to half the shorter adjacent clip
        tdur = min(tdur, durations[i - 1] * 0.5, durations[i] * 0.5)
        offset = round(cumulative_dur - tdur, 6)
        out_label = f"[v{i:02d}]" if i < n - 1 else "[vout]"
        parts.append(
            f"{prev_label}[{i}:v]xfade=transition={trans}"
            f":duration={tdur}:offset={offset}{out_label}"
        )
        prev_label = out_label
        cumulative_dur += durations[i] - tdur

    return ";".join(parts)


def _resolve_auto_trim(scenes: list[dict]) -> list[dict]:
    """Resolve clip_trim_start_s="auto" to a concrete float.

    For each scene with "auto", the trim start = previous scene's
    clip_trim_start_s + previous scene's duration_s. Both scenes must
    share the same clip_path; raises RuntimeError otherwise.
    """
    result: list[dict] = []
    for i, scene in enumerate(scenes):
        scene = dict(scene)
        if scene.get("clip_trim_start_s") == "auto":
            if i == 0:
                raise RuntimeError(
                    f"Scene {scene.get('index', i)}: clip_trim_start_s='auto' "
                    "cannot be used on the first scene"
                )
            prev = result[i - 1]
            if prev.get("clip_path") != scene.get("clip_path"):
                raise RuntimeError(
                    f"Scene {scene.get('index', i)}: clip_trim_start_s='auto' "
                    f"requires same clip_path as previous scene "
                    f"(prev={prev.get('clip_path')!r}, this={scene.get('clip_path')!r})"
                )
            prev_start = float(prev.get("clip_trim_start_s") or 0.0)
            prev_dur = float(prev.get("duration_s") or 0.0)
            scene["clip_trim_start_s"] = round(prev_start + prev_dur, 6)
        result.append(scene)
    return result


def _wrap_text(text: str, max_chars: int = 45) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        if sum(len(x) + 1 for x in cur) + len(w) > max_chars:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines


def _apply_debug_overlay(
    clip_in: str,
    clip_out: str,
    scene_dict: dict,
    debug_level: int,
    tmp_dir: str,
    resolution: str = "1080x1920",
) -> None:
    """Burn scene-index/prompt/script/action overlay onto clip_in → clip_out."""
    if not _ffmpeg_has_drawtext():
        log.warning("debug overlay skipped — ffmpeg lacks drawtext (libfreetype)")
        shutil.copy2(clip_in, clip_out)
        return

    idx = scene_dict.get("index", "?")
    font_path = str(_FONTS_DIR / "Anton-Regular.ttf")

    # Scale layout proportionally to frame height.
    try:
        frame_h = int(resolution.split("x")[1])
    except (IndexError, ValueError):
        frame_h = 1920
    lh_px = max(18, frame_h // 55)   # ~19px at 1080h, ~34px at 1920h, ~18px at 720h
    pad = max(6, frame_h // 180)
    base_y = max(40, frame_h // 25)

    # Build (text, color) pairs — sections separated by labeled headers.
    entries: list[tuple[str, str]] = [(f"SCENE #{str(idx).zfill(2)}", "yellow")]

    if debug_level >= 2:
        entries.append(("PROMPT:", "0x00CFFF"))
        for line in _wrap_text(scene_dict.get("prompt", ""))[:6]:
            entries.append((line, "white"))

    if debug_level >= 3:
        vo = scene_dict.get("vo_text", "").strip()
        if vo:
            entries.append(("", "white"))  # blank spacer
            entries.append(("SCRIPT:", "0x00CFFF"))
            for line in _wrap_text(vo)[:6]:
                entries.append((line, "white"))

        action = scene_dict.get("motion_prompt", "").strip()
        if action:
            entries.append(("", "white"))  # blank spacer
            entries.append(("ACTION:", "0xFFAA00"))
            for line in _wrap_text(action)[:4]:
                entries.append((line, "0xFFDD88"))

    # fontsize uses ffmpeg `h` expression; drawbox uses `ih`.
    fs = "h/120"   # ~9px at 1080h, ~16px at 1920h, ~6px at 720h

    n = len(entries)
    box_h = n * lh_px + 2 * pad
    box_filter = (
        f"drawbox=x={pad}:y={base_y - pad}"
        f":w=iw*2/3:h={box_h}"
        f":color=black@0.6:t=fill"
    )
    filters = [box_filter]
    for i, (text, color) in enumerate(entries):
        if not text:
            continue  # skip blank spacers (they only contribute height)
        tf = str(Path(tmp_dir) / f"dbgtxt_{idx}_{i}.txt")
        Path(tf).write_text(text, encoding="utf-8")
        y = base_y + i * lh_px
        filters.append(
            f"drawtext=fontfile='{font_path}':textfile='{tf}'"
            f":fontcolor={color}:fontsize={fs}"
            f":x={pad + 2}:y={y}"
        )

    ffmpeg = _get_drawtext_ffmpeg()
    run_ffmpeg(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
         "-i", clip_in, "-vf", ",".join(filters),
         "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-an",
         clip_out],
        check=True,
    )


def _scene_frame_budgets(scenes: list[dict], fps: int = _ASSEMBLY_FPS) -> list[int]:
    """Give a contiguous hard-cut timeline one shared frame grid.

    Rounding each duration independently can accumulate whole-frame drift at
    later word onsets.  Quantize absolute scene boundaries once, then take
    differences.  Explicit start offsets may intentionally make a timeline
    noncontiguous; retain legacy duration-based allocation for that case.
    """
    contiguous = bool(scenes) and all(
        s.get("start_s") is not None and s.get("end_s") is not None for s in scenes
    )
    if contiguous:
        contiguous = abs(float(scenes[0]["start_s"])) < 0.001 and all(
            abs(float(a["end_s"]) - float(b["start_s"])) < 0.001
            for a, b in zip(scenes, scenes[1:])
        )

    if contiguous:
        edges = [round(float(s["start_s"]) * fps) for s in scenes]
        edges.append(round(float(scenes[-1]["end_s"]) * fps))
        budgets = [end - start for start, end in zip(edges, edges[1:])]
    else:
        budgets = [round(float(s.get("duration_s", 5.0)) * fps) for s in scenes]

    for scene, frames in zip(scenes, budgets):
        if frames < 1:
            vo_words = len((scene.get("vo_text") or "").split())
            tts_hint = (
                " (if TTS audio ended early and left trailing scenes with 0.00s, "
                "switch to `voice_model: tts-gemini` with `voice: Kore` or `Aoede` and regenerate voiceover)"
                if vo_words >= 2 else ""
            )
            raise ValueError(
                f"scene {scene.get('index', '?')}: duration rounds to zero frames "
                f"at {fps} fps; merge or lengthen this scene{tts_hint}"
            )
    return budgets


def ken_burns_assemble(
    scenes_json: str,
    audio_path: str | None,
    output_path: str | None = None,
    resolution: str = "1080x1920",
    transitions: list[str | None] | None = None,
    transition_duration_s: list[float] | None = None,
    debug_level: int = 0,
) -> str:
    """Assemble Ken Burns draft video from stills + aligned scene durations.

    scenes_json: JSON list of {still_path, duration_s, index?}
    audio_path: path to voiceover.mp3
    output_path: where to write the final .mp4 (default: output/ken_burns_draft.mp4)
    resolution: WxH e.g. "1080x1920" (vertical) or "1920x1080" (landscape)

    Returns the output video path.
    """
    scenes: list[dict] = json.loads(scenes_json)
    if not scenes:
        raise ValueError("No scenes provided")
    scenes = _resolve_auto_trim(scenes)
    frame_budgets = _scene_frame_budgets(scenes)

    out = Path(output_path or str(output_dir() / "ken_burns_draft.mp4"))
    out.parent.mkdir(parents=True, exist_ok=True)

    ffmpeg = _get_ffmpeg()
    w_i, h_i = parse_resolution(resolution)
    w, h = str(w_i), str(h_i)

    with tempfile.TemporaryDirectory() as tmp_dir:
        clip_paths: list[str] = []
        for i, (scene, target_frames) in enumerate(zip(scenes, frame_budgets)):
            dur = target_frames / _ASSEMBLY_FPS
            clip_out = str(Path(tmp_dir) / f"scene_{i:04d}.mp4")

            zoom_dir = scene.get("zoom_direction")
            zoom_amount = float(scene.get("zoom_amount", 1.25))

            pre_animated = scene.get("clip_path")
            if pre_animated and Path(pre_animated).exists():
                trim_start = float(scene.get("clip_trim_start_s") or 0.0)
                trim_end = scene.get("clip_trim_end_s")
                if trim_start > 0.0 or trim_end is not None:
                    trimmed_path = str(Path(tmp_dir) / f"trimmed_{i:04d}.mp4")
                    trim_cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                                "-ss", str(trim_start), "-i", pre_animated]
                    if trim_end is not None:
                        trim_cmd += ["-t", str(float(trim_end) - trim_start)]
                    trim_cmd += ["-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p", "-an", trimmed_path]
                    run_ffmpeg(trim_cmd, check=True)
                    pre_animated = trimmed_path
                punch = float(scene.get("punch_in") or 1.0)
                vf = _punch_filter(punch, w, h) if punch > 1.0 else _zoom_filter(zoom_dir, zoom_amount, dur, w, h)
                probe = run_ffmpeg(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=noprint_wrappers=1:nokey=1", pre_animated],
                    capture_output=True, text=True,
                )
                clip_dur = float(probe.stdout.strip() or "0")
                src = pre_animated
                loop_args = ["-stream_loop", "-1"]
                if scene.get("no_loop") and 0 < clip_dur < dur - 1.0 / _ASSEMBLY_FPS:
                    # music_video never loops or ping-pongs footage. Last resort: hold the
                    # final frame (parallax check reports this as an error beforehand).
                    log.warning("Scene %s: clip has %.2fs after its in-point but the scene is %.2fs; holding the last frame",
                                scene.get("index", i), clip_dur, dur)
                    print(f"  [WARNING] scene {scene.get('index', i)}: clip too short ({clip_dur:.2f}s < {dur:.2f}s); holding last frame", flush=True)
                    vf = f"{vf},tpad=stop_mode=clone:stop_duration={dur:.3f}"
                    loop_args = []
                elif scene.get("no_loop"):
                    loop_args = []
                    vf = f"{vf},tpad=stop_mode=clone:stop_duration=0.1"
                elif 0 < clip_dur < dur:
                    # Clip is shorter than scene — build ping-pong (fwd+rev) so the
                    # loop seam is a smooth reverse rather than a jump cut.
                    pp_path = str(Path(tmp_dir) / f"pingpong_{i:04d}.mp4")
                    run_ffmpeg(
                        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                         "-i", pre_animated,
                         "-filter_complex",
                         "[0:v]reverse[r];[0:v][r]concat=n=2:v=1:a=0[out]",
                         "-map", "[out]",
                         "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                         pp_path],
                        check=True,
                    )
                    src = pp_path
                run_ffmpeg(
                    [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                     *loop_args, "-i", src,
                     "-vf", vf,
                     "-frames:v", str(target_frames),
                     "-an", "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                     clip_out],
                    check=True,
                )
            else:
                still = scene.get("still_path") or scene.get("image_path")
                if not still or not Path(still).exists():
                    log.warning("Scene %d: still not found at %r, skipping", i, still)
                    continue
                _make_kb_clip(still, dur, clip_out, resolution=resolution, scene_index=i,
                              zoom_direction=zoom_dir, zoom_amount=zoom_amount,
                              base_zoom=float(scene.get("punch_in") or 1.0))

            if debug_level > 0:
                dbg_out = str(Path(tmp_dir) / f"dbg_{i:04d}.mp4")
                _apply_debug_overlay(clip_out, dbg_out, scene, debug_level, tmp_dir, resolution=resolution)
                clip_paths.append(dbg_out)
            else:
                clip_paths.append(clip_out)

        if not clip_paths:
            raise RuntimeError("No scenes with valid stills to assemble")

        # Resolve per-clip durations (needed for xfade offset math)
        clip_durations: list[float] = []
        for cp in clip_paths:
            probe = run_ffmpeg(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", cp],
                capture_output=True, text=True,
            )
            clip_durations.append(float(probe.stdout.strip() or "0"))

        no_audio = Path(tmp_dir) / "no_audio.mp4"
        use_xfade = (
            transitions is not None
            and len(clip_paths) >= 2
            and any(t is not None for t in transitions[1:])
        )

        if use_xfade:
            assert transitions is not None
            assert transition_duration_s is not None
            # Pad lists to clip count (scene 0 transition is always None/no-op)
            padded_transitions = list(transitions) + [None] * (len(clip_paths) - len(transitions))
            padded_durations = list(transition_duration_s) + [0.5] * (len(clip_paths) - len(transition_duration_s))
            # Clamp transition durations to half the clip
            clamped_dur = [
                min(d, clip_durations[i] * 0.5)
                for i, d in enumerate(padded_durations)
            ]
            filter_complex = _xfade_filter_complex(
                clip_paths, padded_transitions, clip_durations, clamped_dur,
            )
            cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
            for cp in clip_paths:
                cmd += ["-i", cp]
            cmd += [
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                "-an", str(no_audio),
            ]
            run_ffmpeg(cmd, check=True)
        else:
            # Hard-cut concat — stream copy is safe (all clips same codec/fps/res)
            list_file = Path(tmp_dir) / "clips.txt"
            list_file.write_text("\n".join(f"file '{p}'" for p in clip_paths))
            run_ffmpeg(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-f", "concat", "-safe", "0", "-i", str(list_file),
                 "-c:v", "copy", "-an",
                 str(no_audio)],
                check=True,
            )

        # Mux with voiceover (skip if no audio provided)
        if audio_path:
            run_ffmpeg(
                [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                 "-i", str(no_audio),
                 "-i", str(audio_path),
                 "-c:v", "copy", "-c:a", "aac",
                 str(out)],
                check=True,
            )
        else:
            import shutil as _shutil
            _shutil.copy2(no_audio, out)

    log.info("ken_burns_assemble: wrote %s", out)
    return str(out)


def _zoom_filter(
    direction: str | None,
    zoom_amount: float,
    duration: float,
    w: str,
    h: str,
    fps: int = 30,
) -> str:
    """Return an FFmpeg -vf filter string that zooms+pans a video clip.

    Uses scale+crop with the `n` frame-counter expression, which reliably
    accumulates across frames (unlike zoompan with d=1 which resets each frame).

    direction: up | down | left | right | in | None (no zoom — normalize only)
    zoom_amount: max zoom factor (e.g. 1.25 = 25% zoom in)
    """
    if not direction:
        return (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps}")

    wi, hi = int(w), int(h)
    dur = float(duration)
    zd = float(zoom_amount) - 1.0  # zoom delta (0 at t=0 → zoom_amount-1 at t=dur)

    # Progressive zoom: scale to output size, then scale up further per-frame using eval=frame,
    # then crop the output-size window from the correct anchor position.
    # This gives real zoom-in (not just pan) because the scale factor grows over time.
    # crop filter cannot vary w/h per frame, so we use a fixed-size crop from the growing frame.
    zexpr = f"1+{zd:.4f}*t/{dur}"  # zoom factor expression: 1.0 → zoom_amount over clip

    if direction == "up":
        cx, cy = f"(iw-{wi})/2", "0"
    elif direction == "down":
        cx, cy = f"(iw-{wi})/2", f"(ih-{hi})"
    elif direction == "left":
        cx, cy = "0", f"(ih-{hi})/2"
    elif direction == "right":
        cx, cy = f"(iw-{wi})", f"(ih-{hi})/2"
    else:  # "in" — centered
        cx, cy = f"(iw-{wi})/2", f"(ih-{hi})/2"

    # First scale: fit-to-fill (force_original_aspect_ratio=increase) + center-crop
    # so non-9:16 sources don't get stretched into the target frame. The
    # subsequent per-frame scale operates on a correctly-proportioned base.
    return (
        f"scale={wi}:{hi}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={wi}:{hi},"
        f"scale=w='{wi}*({zexpr})':h='{hi}*({zexpr})':eval=frame:flags=lanczos,"
        f"crop={wi}:{hi}:{cx}:{cy},"
        f"fps={fps}"
    )


def _punch_filter(zoom: float, w: str, h: str, fps: int = 30) -> str:
    """Static punch-in: fill the frame, scale up by `zoom`, crop slightly above center (faces)."""
    wi, hi = int(w), int(h)
    return (f"scale={wi}:{hi}:force_original_aspect_ratio=increase:flags=lanczos,crop={wi}:{hi},"
            f"scale={round(wi * zoom / 2) * 2}:{round(hi * zoom / 2) * 2}:flags=lanczos,"
            f"crop={wi}:{hi}:(iw-{wi})/2:(ih-{hi})*0.35,fps={fps}")


def _make_kb_clip(
    image_path: str,
    duration: float,
    output_path: str,
    resolution: str = "1080x1920",
    scene_index: int = 0,
    zoom_direction: str | None = None,
    zoom_amount: float | None = None,
    base_zoom: float = 1.0,
) -> None:
    """Pillow-based Ken Burns with float-precision crop (no zoompan jitter).

    base_zoom > 1 starts from a punched-in framing (the push-in still runs on top)."""
    from PIL import Image  # type: ignore[import]

    out_w, out_h = parse_resolution(resolution)
    fps = 30
    total_frames = max(1, round(duration * fps))

    if is_test_mode():
        # In test mode, resize directly to output size — no crop, no zoom.
        # Mock images are already 1080×1920; this avoids the center-crop that
        # cuts off text when a square image is scaled into a portrait frame.
        img = Image.open(image_path).convert("RGB")
        img = img.resize((out_w, out_h), Image.Resampling.LANCZOS)
        frame_bytes = img.tobytes()
        pipe_rawvideo_frames(
            output_path,
            width=out_w, height=out_h, fps=fps, total_frames=total_frames,
            frames=(frame_bytes for _ in range(total_frames)),
            source_label=image_path,
        )
        return

    # Motion presets: (start_zoom, end_zoom, pan_x, pan_y)
    motions = [
        (1.0, 1.15, 0.0, 0.0),
        (1.15, 1.0, 0.0, 0.0),
        (1.0, 1.12, 0.4, 0.0),
        (1.0, 1.12, -0.4, 0.0),
        (1.0, 1.12, 0.0, 0.4),
        (1.0, 1.12, 0.0, -0.4),
    ]
    if zoom_direction:
        end_z = zoom_amount if zoom_amount is not None else 1.25
        dir_map = {"up": (0.0, -1.0), "down": (0.0, 1.0),
                   "left": (-1.0, 0.0), "right": (1.0, 0.0), "in": (0.0, 0.0)}
        pan_x, pan_y = dir_map.get(zoom_direction, (0.0, 0.0))
        start_zoom, end_zoom = 1.0, end_z
    else:
        start_zoom, end_zoom, pan_x, pan_y = motions[scene_index % len(motions)]
    start_zoom, end_zoom = start_zoom * base_zoom, end_zoom * base_zoom

    src_w, src_h = round(out_w * 1.5), round(out_h * 1.5)
    img = Image.open(image_path).convert("RGB")
    scale = max(src_w / img.width, src_h / img.height)
    scaled = img.resize(
        (round(img.width * scale), round(img.height * scale)),
        Image.Resampling.LANCZOS,
    )
    x0 = (scaled.width - src_w) // 2
    y0 = (scaled.height - src_h) // 2
    img = scaled.crop((x0, y0, x0 + src_w, y0 + src_h))
    cx, cy = src_w / 2.0, src_h / 2.0

    def _frames():
        for n in range(total_frames):
            t = n / max(total_frames - 1, 1)
            zoom = start_zoom + (end_zoom - start_zoom) * t
            crop_w = src_w / zoom
            crop_h = src_h / zoom
            avail_x = (src_w - crop_w) / 2
            avail_y = (src_h - crop_h) / 2
            left = cx - crop_w / 2 + pan_x * avail_x * t
            top = cy - crop_h / 2 + pan_y * avail_y * t
            frame = img.transform(
                (out_w, out_h),
                Image.Transform.EXTENT,
                (left, top, left + crop_w, top + crop_h),
                Image.Resampling.BICUBIC,
            )
            yield frame.tobytes()

    pipe_rawvideo_frames(
        output_path,
        width=out_w, height=out_h, fps=fps, total_frames=total_frames,
        frames=_frames(),
        source_label=image_path,
    )


def assemble_clip_video(
    scenes_json: str,
    audio_path: str,
    output_path: str | None = None,
    resolution: str | None = None,
) -> str:
    """Assemble a video from pre-existing numbered clips + aligned scene durations.

    Use this instead of ken_burns_assemble when scan_project_folder returns mode='video_clips'.
    Each scene in scenes_json must have clip_paths (list of file paths) and duration_s.
    Clips are looped or trimmed to fill each scene's target duration.
    Returns the assembled video path.
    """
    scenes: list[dict] = json.loads(scenes_json)
    if not scenes:
        raise ValueError("No scenes provided")

    # Auto-detect resolution from first available video clip
    if resolution is None:
        for scene in scenes:
            for cp in scene.get("clip_paths", []):
                if Path(cp).exists() and Path(cp).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
                    probe = run_ffmpeg(
                        ["ffprobe", "-v", "error", "-select_streams", "v:0",
                         "-show_entries", "stream=width,height",
                         "-of", "csv=p=0", cp],
                        capture_output=True, text=True,
                    )
                    parts = probe.stdout.strip().split(",")
                    if len(parts) >= 2:
                        resolution = f"{parts[0]}x{parts[1]}"
                        break
            if resolution:
                break
        resolution = resolution or "720x1280"

    out_w, out_h = parse_resolution(resolution)
    out = Path(output_path or str(output_dir() / "clip_assembly.mp4"))
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_dir:
        segment_paths: list[str] = []
        for i, scene in enumerate(scenes):
            clip_paths = scene.get("clip_paths", [])
            duration_s = float(scene.get("duration_s", 5.0))
            if not clip_paths:
                log.warning("Scene %d: no clip_paths, skipping", i)
                continue
            segment_path = str(Path(tmp_dir) / f"seg_{i:04d}.mp4")
            _make_clip_segment(clip_paths, duration_s, segment_path, out_w, out_h, tmp_dir, i)
            segment_paths.append(segment_path)

        if not segment_paths:
            raise RuntimeError("No scenes with valid clip_paths to assemble")

        # Concat all segments — re-encode to avoid black-first-frame from stream copy
        list_file = Path(tmp_dir) / "segments.txt"
        list_file.write_text("\n".join(f"file '{p}'" for p in segment_paths))
        no_audio = Path(tmp_dir) / "no_audio.mp4"
        run_ffmpeg(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "concat", "-safe", "0", "-i", str(list_file),
             "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
             str(no_audio)],
            check=True,
        )

        # Mux with audio
        run_ffmpeg(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-i", str(no_audio),
             "-i", str(audio_path),
             "-c:v", "copy", "-c:a", "aac",
             str(out)],
            check=True,
        )

    log.info("assemble_clip_video: wrote %s (res=%s)", out, resolution)
    return str(out)


def _make_clip_segment(
    clip_paths: list[str],
    duration_s: float,
    output_path: str,
    out_w: int,
    out_h: int,
    tmp_dir: str,
    scene_idx: int,
) -> None:
    """Normalize clips for one scene, concat them, then loop/trim to duration_s."""
    image_exts = {".png", ".jpg", ".jpeg", ".webp"}
    scale_filter = (
        f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
        f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2"
    )
    normalized: list[str] = []

    for j, cp in enumerate(clip_paths):
        p = Path(cp)
        if not p.exists():
            log.warning("Clip not found: %s, skipping", cp)
            continue
        norm_path = str(Path(tmp_dir) / f"norm_{scene_idx:04d}_{j:04d}.mp4")

        if p.suffix.lower() in image_exts:
            # Apply Ken Burns so no still frames appear in the final video
            _make_kb_clip(str(p), duration_s, norm_path, f"{out_w}x{out_h}", scene_idx)
        else:
            run_ffmpeg(
                ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                 "-i", str(p),
                 "-vf", scale_filter,
                 "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                 "-r", "30", "-an", norm_path],
                check=True,
            )
        normalized.append(norm_path)

    if not normalized:
        raise RuntimeError(f"Scene {scene_idx}: no valid clips found in {clip_paths}")

    # Concat all clips within this scene
    if len(normalized) == 1:
        combined = normalized[0]
    else:
        concat_list = Path(tmp_dir) / f"inner_{scene_idx:04d}.txt"
        concat_list.write_text("\n".join(f"file '{p}'" for p in normalized))
        combined = str(Path(tmp_dir) / f"combined_{scene_idx:04d}.mp4")
        run_ffmpeg(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-f", "concat", "-safe", "0", "-i", str(concat_list),
             "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
             combined],
            check=True,
        )

    # Loop/trim to exact target duration
    run_ffmpeg(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-stream_loop", "-1", "-i", combined,
         "-t", str(duration_s),
         "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
         "-an", output_path],
        check=True,
    )


# --------------------------------------------------------------------------
# Object-oriented wrappers (avoid JSON-string roundtrips for internal callers)
# --------------------------------------------------------------------------

def ken_burns_assemble_obj(
    scenes: list[dict],
    audio_path: str | None,
    output_path: str | None = None,
    resolution: str = "1080x1920",
    transitions: list[str | None] | None = None,
    transition_duration_s: list[float] | None = None,
) -> str:
    """Object-level entry point for ken_burns_assemble (avoids JSON string serialization).

    Delegates to ken_burns_assemble with pre-serialized scenes.
    """
    return ken_burns_assemble(
        scenes_json=json.dumps(scenes),
        audio_path=audio_path,
        output_path=output_path,
        resolution=resolution,
        transitions=transitions,
        transition_duration_s=transition_duration_s,
    )


def assemble_clip_video_obj(
    scenes: list[dict],
    audio_path: str,
    output_path: str | None = None,
    resolution: str | None = None,
) -> str:
    """Object-level entry point for assemble_clip_video (avoids JSON string serialization).

    Delegates to assemble_clip_video with pre-serialized scenes.
    """
    return assemble_clip_video(
        scenes_json=json.dumps(scenes),
        audio_path=audio_path,
        output_path=output_path,
        resolution=resolution,
    )
