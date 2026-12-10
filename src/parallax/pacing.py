"""Advisory opening pacing checks for social videos; no creative quality score."""
from __future__ import annotations

import re
from typing import Any


VISUAL_REVIEW_PROMPTS = [
    "Do the opening shots change framing, subject scale, or viewpoint?",
    "Does each opening shot show a clear action or visual change rather than repeat a static composition?",
    "Do those changes support the narration and remain readable? Review the images and motion; timing alone cannot establish visual quality.",
]


REMEDIES = {
    "opening_long_hold": ("split_or_vary_action", "Split the scene at a word boundary into shots of at most 3s, distributing vo_text verbatim; or keep it and show a clear change of action inside the shot."),
    "opening_few_cuts": ("add_cuts_or_accept", "Add scene boundaries inside the first 6s by distributing vo_text across more scenes at word boundaries; or accept it when the opening is one deliberate continuous action."),
    "opening_delayed_first_word": ("trim_leading_quiet", "After narration exists, remove verified leading quiet with `parallax audio trim-leading-quiet --first-word-by 0.1`."),
}


def estimate_timeline(scenes: list[dict[str, Any]], estimate_wps: float = 3.0, speed: float = 1.0) -> tuple[list[dict[str, Any]], str]:
    """Project explicit durations or reading estimates, never production timing."""
    timeline = []
    cursor = 0.0
    estimated = False
    for position, scene in enumerate(scenes):
        duration = scene.get("duration_s")
        if duration is None and scene.get("start_s") is not None and scene.get("end_s") is not None:
            duration = float(scene["end_s"]) - float(scene["start_s"])  # music_video: declared song-clock timing
        if duration is None:
            estimated = True
            text = re.sub(r"\[[^\]]*\]", "", scene.get("vo_text", ""))
            duration = len(text.split()) / (estimate_wps * speed) + scene.get("pause_after_s", 0.0)
        duration = max(0.0, float(duration))
        timeline.append({"index": scene.get("index", position), "start_s": cursor, "end_s": cursor + duration})
        cursor += duration
    basis = f"estimated ({estimate_wps:g} words/s at {speed:g}x; effective {estimate_wps * speed:g} words/s, with explicit durations where supplied)" if estimated else "declared scene durations"
    return timeline, basis


def review_opening_pacing(scenes: list[dict[str, Any]], timing_basis: str, first_word_start_s: float | None = None) -> dict[str, Any]:
    """Flag long early holds and fewer than three cuts in the first six seconds.

    This is a social-opening heuristic, not a universal requirement or an
    automated judgment of excitement. Scene cuts are a proxy for visual changes;
    action inside a shot and actual framing still require human review.
    """
    warnings = []
    if first_word_start_s is not None and first_word_start_s > 0.1 + 1e-6:
        warnings.append({
            "code": "opening_delayed_first_word", "field": "words[0].start",
            "first_word_start_s": first_word_start_s, "timing_basis": timing_basis,
            "message": f"First aligned word starts at {first_word_start_s:.3f}s (target by 0.100s). This is a word timestamp, not an acoustic onset measurement. Review `audio trim-leading-quiet --first-word-by 0.1` to remove only verified leading quiet; locked audio is unchanged.",
        })
    for position, scene in enumerate(scenes):
        start, end = float(scene["start_s"]), float(scene["end_s"])
        duration = end - start
        if 0 <= start < 12 and duration > 3.0 + 1e-6:
            warnings.append({
                "code": "opening_long_hold", "field": f"scenes[{scene.get('index', position)}]",
                "scene_index": scene.get("index", position), "start_s": round(start, 3),
                "duration_s": round(duration, 3), "timing_basis": timing_basis,
                "message": f"Scene {scene.get('index', position)} holds for {duration:.2f}s starting at {start:.2f}s in the first 12s. Review a split or meaningful action (social-opening advisory).",
            })
    cuts = sum(0 < float(scene["start_s"]) < 6 for scene in scenes[1:])
    duration = max((float(s["end_s"]) for s in scenes), default=0.0)
    if duration >= 6 and cuts < 3:
        warnings.append({
            "code": "opening_few_cuts", "field": "scenes", "cuts_before_6s": cuts,
            "timing_basis": timing_basis,
            "message": f"Only {cuts} scene cut(s) before 6s. For a social opening, review roughly 3–4 visual changes (at least 3 cuts / 4 shots); action within a shot may satisfy the creative intent.",
        })
    warnings = [{**w, "remedies": [dict(zip(("id", "how"), REMEDIES[w["code"]]))]} for w in warnings]
    return {"timing_basis": timing_basis, "cuts_before_6s": cuts,
            "warnings": warnings, "visual_review_prompts": list(VISUAL_REVIEW_PROMPTS)}


# music_video targets, measured from the client's reference videos (17-21 cuts/min,
# median shot 2.3-2.6s): aim for ~2.5s shots, allow 1.2-4.5s.
MUSIC_TARGET_S = 2.5
MUSIC_MIN_S = 1.2
MUSIC_MAX_S = 4.5
MUSIC_MAX_MEAN_S = 4.0
MUSIC_MIN_COUNT_RATIO = 0.6


def suggested_scene_count(song_s: float, target_s: float = MUSIC_TARGET_S) -> int:
    return max(1, round(song_s / target_s))


def review_full_pacing(scenes: list[dict[str, Any]], song_s: float | None = None, target_s: float = MUSIC_TARGET_S) -> dict[str, Any]:
    """Whole-video pacing for music videos: cuts/min, mean/median shot, long holds.

    Warnings carry a severity: `warning` for a single scene over MUSIC_MAX_S, `error`
    when the cut as a whole is too slow (mean over MUSIC_MAX_MEAN_S, or fewer than
    MUSIC_MIN_COUNT_RATIO x the suggested scene count).
    """
    durations = [float(s["end_s"]) - float(s["start_s"]) for s in scenes]
    total = song_s if song_s else (float(scenes[-1]["end_s"]) if scenes else 0.0)
    count = len(durations)
    ordered = sorted(durations)
    median = (ordered[count // 2] if count % 2 else (ordered[count // 2 - 1] + ordered[count // 2]) / 2) if count else 0.0
    mean = sum(durations) / count if count else 0.0
    cuts_per_min = (count - 1) / (total / 60) if total > 0 and count else 0.0
    suggested = suggested_scene_count(total, target_s) if total > 0 else 0
    warnings: list[dict[str, Any]] = []
    for position, (scene, duration) in enumerate(zip(scenes, durations)):
        if duration > MUSIC_MAX_S + 1e-6:
            warnings.append({"code": "scene_too_long", "severity": "warning", "scene_index": scene.get("index", position),
                             "duration_s": round(duration, 3),
                             "message": f"Scene {scene.get('index', position)} holds {duration:.2f}s (max {MUSIC_MAX_S:g}s for this format). Split it at a word or beat."})
    if mean > MUSIC_MAX_MEAN_S + 1e-6:
        warnings.append({"code": "pacing_too_slow", "severity": "error",
                         "message": f"Average shot is {mean:.2f}s (max {MUSIC_MAX_MEAN_S:g}s; target ~{target_s:g}s). Re-run `parallax segment` or split scenes."})
    if suggested and count < MUSIC_MIN_COUNT_RATIO * suggested:
        warnings.append({"code": "too_few_scenes", "severity": "error",
                         "message": f"{count} scenes for a {total:.1f}s song; suggested {suggested} ({total:.1f}s / {target_s:g}s), minimum {int(MUSIC_MIN_COUNT_RATIO * suggested + 0.999)}."})
    return {"scene_count": count, "suggested_scene_count": suggested, "duration_s": round(total, 3),
            "cuts_per_min": round(cuts_per_min, 2), "mean_s": round(mean, 3), "median_s": round(median, 3),
            "min_s": round(ordered[0], 3) if ordered else 0.0, "max_s": round(ordered[-1], 3) if ordered else 0.0,
            "warnings": warnings}
