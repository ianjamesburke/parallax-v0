"""Small, offline project checks and external media import."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

MEDIA = {'.mp4', '.mov', '.webm', '.png', '.jpg', '.jpeg'}
CLEAN = re.compile(r'^Scene_(\d{2,})(?:_take\d{2,})?$', re.IGNORECASE)
INCOMING = re.compile(r'^Scene_(\d{2,})(?:_.*)?$', re.IGNORECASE)


def finding(id, severity, message, fix, blocked=False):
    return {"id": id, "severity": severity, "message": message, "fix": fix, "blocked": blocked}


def format_check(c):
    from .music_video import infer_format
    info = infer_format(c["root"]); c["format"] = info
    if info["explicit"]:
        return
    brief = c["root"] / "brief.yaml"
    yield finding("format_missing", "warning", f"brief.yaml does not set format; inferred {info['format']} ({info['reason']}).",
                  f"Set format: {info['format']} at the top of {brief} (formats: voiceover_ad, music_video; see `parallax guide`).")
    if info["format"] == "music_video" and brief.is_file():
        from .music_video import _load_brief_data
        if not _load_brief_data(c["root"]).get("song_path"):
            yield finding("format_unresolved", "error", "A song is supplied, but brief.yaml has neither format nor song_path, so it would be read as a voiceover ad.",
                          f"Add format: music_video and song_path: <song file> to {brief}, or run `parallax segment --folder {c['root']}`.")


def _is_music_video(c):
    brief = c.get("brief")
    return bool(brief) and brief.resolved_format == "music_video"


def structure(c):
    for name, is_dir in (("brief.yaml", False), ("references", True), ("storyboard-package", True)):
        p = c["root"] / name
        if not (p.is_dir() if is_dir else p.is_file()):
            yield finding("missing_structure", "error", f"Missing {name}.", f"Create {p}.")


def schema(c):
    from .brief import Brief
    from .validate import validate_brief
    p = c["root"] / "brief.yaml"
    if not p.is_file(): return
    result = validate_brief(p, c["root"])
    for e in result["errors"]:
        yield finding("brief_invalid", "error", e["message"], f"Edit {p}: {e.get('field', 'brief')}.")
    if not result["errors"]: c["brief"] = Brief.from_yaml(p)


def script_coverage(c):
    brief, p = c.get("brief"), c["root"] / "script.txt"
    if not brief or not p.is_file() or _is_music_video(c): return
    a = " ".join(p.read_text(encoding="utf-8").split())
    b = " ".join(" ".join(s.vo_text for s in brief.script.scenes).split())
    # Permit whitespace introduced only at a scene boundary.
    pieces = [" ".join(s.vo_text.split()) for s in brief.script.scenes]
    pattern = r"\s*".join(re.escape(piece).replace(r"\ ", r"\s+") for piece in pieces)
    if not re.fullmatch(pattern, a):
        pos = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        yield finding("script_mismatch", "error", f"Narration differs at normalized character {pos}: script {a[pos:pos+30]!r}; scenes {b[pos:pos+30]!r}.", "Edit brief.yaml scene vo_text to match script.txt in order.")


def media_names(c):
    root = c["root"]; dest = root / "parallax/assets"; manifest = dest / "import-manifest.json"
    records = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else []
    groups = {}; c["media"] = groups
    for directory in (root, dest):
        if not directory.is_dir(): continue
        for p in sorted(directory.iterdir()):
            if not p.is_file() or p.suffix.lower() not in MEDIA: continue
            m = CLEAN.fullmatch(p.stem)
            if not m:
                yield finding("invalid_media_name", "error", f"{p.relative_to(root)} has an invalid scene name.", f"Rename it to Scene_NN{p.suffix} or Scene_NN_take02{p.suffix}.")
            elif p.suffix.lower() in {".mp4", ".mov", ".webm"}:
                groups.setdefault(int(m.group(1)), []).append(p)
    brief = c.get("brief")
    if _is_music_video(c):
        return  # shots map source clips explicitly (clip_path + clip_in_s); Scene_NN files are sources, not shots
    if brief and (c["stage"] == "media" or groups):
        covered = {int(m.group(1)) for scene in brief.script.scenes if (m := re.fullmatch(r"Scene_(\d+)", scene.scene_id, re.IGNORECASE))}
        unused = sorted(set(groups) - covered)
        if unused:
            names = ", ".join(f"Scene_{n:02d}" for n in unused)
            yield finding("unused_clips", "warning", f"Unused clips (no brief scene): {names}. They stay in the folder.", "No action needed; keep extra takes and options in the folder unused.")
    for number, paths in groups.items():
        if brief and number not in covered:
            continue
        names = [p.name for p in paths]
        selected = [r for r in records if r.get("filename") in names and r.get("preferred") is True]
        if brief:
            selected += [t.filename for s in brief.script.scenes if s.scene_id == f"Scene_{number:02d}" for t in s.takes if t.preferred and t.filename in names]
        selected = {r if isinstance(r, str) else r["filename"] for r in selected}
        if len(paths) > 1 and len(selected) != 1:
            yield finding("ambiguous_take", "error", f"Scene_{number:02d} has unresolved takes: {', '.join(names)}.", "Choose one take and set preferred: true in import-manifest.json or brief.yaml; set the others to false.", True)


def references(c):
    from .reference_gates import EXTERNAL_METHODS, _referenced, open_gates
    brief = c.get("brief")
    if not brief: return
    paid = {s.index for s in brief.script.scenes if s.generation_method not in EXTERNAL_METHODS}
    for gate in open_gates(brief, c["root"], c["root"] / "brief.yaml"):
        if gate["id"] == "product-reference" or not paid.intersection(gate["scenes"]):
            continue
        kind = "style_ref"
        yield finding("reference_gate", "error", gate["question"], f"Add an image under references/ and list it as {kind} in assets.provided and the affected scenes' image_refs.", True)
    from .references import summary
    message = summary(brief)
    if message:
        yield finding("reference_missing", "warning", message, "Add the reference files when available.")
    for ref in brief.references:
        if ref.status == "supplied":
            for path in ref.paths:
                if not (c["root"] / path).is_file():
                    yield finding("reference_file", "error", f"Reference {ref.description} ({ref.id}) has a missing file: {path}.", "Correct the reference path.")
    if any("brand_ref" in s.model_fields_set for s in brief.script.scenes):
        yield finding("legacy_brand_ref", "info", "Legacy brand_ref is supported; migrate to the project references: list and scene refs.", "")
    if any(s.generation_method in EXTERNAL_METHODS and not _referenced(brief, s) for s in brief.script.scenes):
        yield finding("external_style_reference", "warning", "No style reference: the external generator will choose the look; add images under references/style/ to anchor it.", f"Add images under {c['root'] / 'references/style'} and list them in assets.provided and the affected scenes’ image_refs in {c['root'] / 'brief.yaml'}.")


def timing(c):
    import subprocess
    from .pacing import estimate_timeline
    brief = c.get("brief")
    if not brief: return
    if _is_music_video(c):
        yield from music_timing(c); return
    timeline, _ = estimate_timeline([s.model_dump() for s in brief.script.scenes], brief.timing.estimate_wps, brief.timing.speed)
    if brief.timed:
        c["timing"] = {"basis": "declared", "handle_s": brief.timing.handle_s}
        yield finding("timing_basis", "info", f"Cuts are declared by scene start_s/end_s (video ends at {timeline[-1]['end_s']:.2f}s); footage needs a {brief.timing.handle_s:g}s handle.", "Move a cut by editing the shared start_s/end_s boundary in brief.yaml.")
    else:
        c["timing"] = {"basis": "estimated", "estimate_wps": brief.timing.estimate_wps, "speed": brief.timing.speed, "handle_s": brief.timing.handle_s}
        yield finding("timing_basis", "info", f"Timing is estimated at {brief.timing.estimate_wps:g} words/s × {brief.timing.speed:g}; footage needs a {brief.timing.handle_s:g}s handle.", "Set timing.estimate_wps and timing.speed in brief.yaml to match measured audio when available.")
    if c["stage"] != "media": return
    probe = shutil.which("ffprobe")
    if not probe:
        yield finding("ffprobe_unavailable", "warning", "Clip durations could not be checked: ffprobe is unavailable.", "Install ffprobe and rerun parallax check --folder PROJECT --stage media.")
    for scene, interval in zip(brief.script.scenes, timeline):
        m = re.fullmatch(r"Scene_(\d+)", scene.scene_id)
        paths = c["media"].get(int(m.group(1)), []) if m else []
        if not paths:
            yield finding("missing_clip", "error", f"{scene.scene_id} has no clip.", "Import a clip with parallax assets import --folder PROJECT --from MEDIA_DIR.")
        elif probe:
            minimum = interval["end_s"] - interval["start_s"] + brief.timing.handle_s
            for path in paths:
                proc = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)], capture_output=True, text=True)
                try: duration = float(proc.stdout.strip()) if proc.returncode == 0 else 0
                except ValueError: duration = 0
                if duration <= 0:
                    yield finding("clip_unreadable", "error", f"Cannot read duration of {path.name}.", f"Replace {path} with a decodable clip.")
                elif duration + .001 < minimum:
                    yield finding("clip_short", "error", f"{path.name} is {duration:.2f}s; {scene.scene_id} needs {minimum:.2f}s.", f"Replace {path} with footage at least {minimum:.2f}s long.")


def _probe_duration(path):
    import subprocess
    probe = shutil.which("ffprobe")
    if not probe: return None
    proc = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)], capture_output=True, text=True)
    try: return float(proc.stdout.strip()) if proc.returncode == 0 else 0.0
    except ValueError: return 0.0


def _ids(scenes, limit=8):
    ids = [s.scene_id for s in scenes]
    return ", ".join(ids[:limit]) + (f" and {len(ids) - limit} more" if len(ids) > limit else "")


def music_timing(c):
    """music_video: song coverage, whole-video pacing, footage length per shot (no looping), media mapping."""
    from .pacing import review_full_pacing
    brief, root = c["brief"], c["root"]
    scenes = brief.script.scenes
    song = Path(brief.song).expanduser(); song = song if song.is_absolute() else root / song
    song_s = _probe_duration(song) if song.is_file() else None
    if song_s is None and song.is_file():
        yield finding("ffprobe_unavailable", "warning", "Song and clip durations could not be checked: ffprobe is unavailable.", "Install ffprobe and rerun parallax check.")
    end = float(scenes[-1].end_s) if scenes else 0.0
    if song_s and abs(song_s - end) > 0.5:
        yield finding("song_coverage", "error", f"Scenes end at {end:.2f}s but {song.name} is {song_s:.2f}s; video length must equal song length.", f"Re-run parallax segment --folder {root} or extend the last scene's end_s to {song_s:.2f}.")
    c["timing"] = {"basis": "song clock (music_video)", "song_s": song_s}
    report = review_full_pacing([{"index": s.index, "start_s": s.start_s, "end_s": s.end_s} for s in scenes], song_s or end)
    c["pacing"] = {k: v for k, v in report.items() if k != "warnings"}
    yield finding("pacing", "info", f"{report['scene_count']} scenes (suggested {report['suggested_scene_count']}), {report['cuts_per_min']:.1f} cuts/min, mean {report['mean_s']:.2f}s, median {report['median_s']:.2f}s.", "")
    for w in report["warnings"]:
        yield finding(w["code"], w["severity"], w["message"], f"Edit start_s/end_s in {root / 'brief.yaml'} or re-run parallax segment --folder {root}.")
    if not (root / "parallax/lyrics.json").is_file() and not brief.words_path:
        yield finding("lyrics_missing", "warning", "No lyric timings: captions will be skipped.", f"Run parallax lyrics --folder {root}.")
    unmapped = [s for s in scenes if not (s.clip_path or s.still_path or s.html_path or s.animate)]
    if unmapped:
        media = c["stage"] == "media"
        yield finding("missing_media", "error" if media else "warning", f"{len(unmapped)} scene(s) have no footage or still: {_ids(unmapped)}.",
                      "Set clip_path (+ clip_in_s) or still_path on each scene in brief.yaml.")
    no_prompt = [s for s in scenes if not s.prompt.strip()]
    if no_prompt:
        yield finding("prompt_missing", "warning", f"{len(no_prompt)} scene(s) have no visual description: {_ids(no_prompt)}.", "Write one concrete visual per scene in prompt (see parallax guide music_video).")
    durations = {}
    for s in scenes:
        if not s.clip_path: continue
        path = Path(s.clip_path).expanduser(); path = path if path.is_absolute() else root / path
        if not path.is_file(): continue  # reported by schema/validate
        if path not in durations: durations[path] = _probe_duration(path)
        dur = durations[path]
        if not dur: continue
        need, start = float(s.end_s) - float(s.start_s), float(s.clip_in_s or 0.0)
        if dur - start + 0.02 < need:
            yield finding("clip_short", "error", f"{s.scene_id}: {path.name} has {max(0.0, dur - start):.2f}s after clip_in_s {start:g} but the scene is {need:.2f}s. Music videos never loop or ping-pong footage; it would freeze on the last frame.",
                          f"Lower clip_in_s to at most {max(0.0, dur - need):.2f}, shorten the scene, or use another clip/still.")
    from .brief import source_key
    framings = brief.music_video_framings()
    invisible = [b for (a, fa), (b, fb) in zip(zip(scenes, framings), zip(scenes[1:], framings[1:]))
                 if source_key(a) and source_key(a) == source_key(b) and fa == fb]
    if invisible:
        yield finding("invisible_cut", "warning", f"{len(invisible)} cut(s) join two shots of the same source with the same framing, so the cut does not read: {_ids(invisible)}.",
                      "Use a different source, or remove the explicit framing so adjacent shots alternate wide/punch_in.")
    repeats = [b for a, b in zip(scenes, scenes[1:]) if source_key(a) and source_key(a) == source_key(b)]
    if repeats:
        yield finding("repeated_source", "info", f"{len(repeats)} scene(s) show the same source as the previous scene (framing alternates): {_ids(repeats)}.", "Prefer a different clip or still between them.")
    shots = {(s.clip_path, s.clip_in_s or 0.0) if s.clip_path else (s.still_path, None) for s in scenes if s.clip_path or s.still_path}
    if shots:
        yield finding("distinct_shots", "info", f"{len(shots)} distinct shots across {len(scenes)} scenes.", "")


CHECKS = (format_check, structure, schema, script_coverage, media_names, references, timing)


def check_folder(folder, stage="draft"):
    c = {"root": Path(folder).expanduser().resolve(), "stage": stage}
    findings = []
    for check in CHECKS: findings.extend(check(c))
    from .coverage import project_report
    # Not c["brief"]: schema drops the brief when a declared file is missing, which is exactly what coverage lists.
    try: coverage = project_report(c["root"] / "brief.yaml", c["root"])
    except ValueError: coverage = None  # no readable brief; structure/schema findings already say so
    errors = [f for f in findings if f["severity"] == "error"]
    code = 2 if any(not e["blocked"] for e in errors) else 4 if errors else 0
    return {"check_version": 1, "stage": stage, "status": "invalid" if code == 2 else "blocked" if code == 4 else "ok", "valid": not errors, "provider_calls": 0,
            "format": c.get("format"), **({"pacing": c["pacing"]} if c.get("pacing") else {}), "findings": findings, "timing": c.get("timing"),
            "coverage": coverage, "exit_code": code}

def import_media(folder: str, source: str) -> dict:
    root, src = Path(folder).expanduser().resolve(), Path(source).expanduser().resolve()
    if not src.is_dir():
        raise ValueError(f'Not a directory: {src}')
    dest = root / 'parallax' / 'assets'
    if not root.is_dir() or src == dest:
        raise ValueError("Project must exist and source must differ from the asset directory")
    incoming = [p for p in sorted(src.iterdir()) if p.is_file() and p.suffix.lower() in MEDIA]
    for path in incoming:
        if not INCOMING.fullmatch(path.stem):
            raise ValueError(f"Cannot identify scene in {path.name}")
    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / 'import-manifest.json'
    records = json.loads(manifest_path.read_text()) if manifest_path.exists() else []
    for path in incoming:
        match = INCOMING.fullmatch(path.stem)
        if not match:
            raise ValueError(f'Cannot identify scene in {path.name}')
        scene = f'Scene_{int(match.group(1)):02d}'
        n = 1
        while any(dest.glob(scene + (f'_take{n:02d}' if n > 1 else '') + '.*')):
            n += 1
        name = scene + (f'_take{n:02d}' if n > 1 else '') + path.suffix.lower()
        shutil.copy2(path, dest / name)
        records.append({'scene_id': scene, 'filename': name, 'source_filename': path.name, 'preferred': False})
    manifest_path.write_text(json.dumps(records, indent=2) + '\n')
    return {'imported': len(incoming), 'manifest': str(manifest_path), 'takes': records}
