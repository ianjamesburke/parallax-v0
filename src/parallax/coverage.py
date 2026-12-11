"""Pre-spend coverage: every asset the brief declares, probed on disk before paid generation.

Local and deterministic: no network, no model calls. `report` is shown by `parallax check`;
`produce` and standalone paid generation refuse to call a provider while its status is `blocked`.
A reference still marked missing blocks only paid video for a scene that uses it; review stills still generate.
A scene whose generation_method says its media comes from outside blocks any run that would pay to generate it.
"""
from __future__ import annotations

import shutil
import sys
from collections.abc import Collection
from pathlib import Path

from .brief import Brief

_IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_TIMED = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".mp4", ".mov", ".webm", ".m4v", ".mkv"}
_BRAND_KINDS = {"brand", "logo", "packaging", "app_ui", "product", "product_ref"}


def _probe(path: Path) -> str:
    """Return 'ok', 'missing', or 'unreadable: <why>'."""
    if not path.is_file():
        return "missing"
    suffix = path.suffix.lower()
    try:
        if suffix in _IMAGE:
            from PIL import Image
            with Image.open(path) as image:
                image.verify()
        elif suffix in _TIMED:
            from .ffmpeg_utils import probe_duration
            if shutil.which("ffprobe") is None:
                return "unreadable: ffprobe is not on PATH (install ffmpeg)"
            if not (probe_duration(path) or 0) > 0:
                return "unreadable: ffprobe finds no positive duration"
        else:
            with path.open("rb") as fp:
                if not fp.read(1):
                    return "unreadable: empty file"
    except Exception as exc:
        return f"unreadable: {type(exc).__name__}: {exc}"
    return "ok"


def _file(id: str, kind: str, path: str, root: Path, scenes: list[int] | None, remedy: str) -> dict:
    full = Path(path).expanduser()
    probe = _probe(full if full.is_absolute() else root / full)
    return {"id": id, "kind": kind, "required": True, "scenes": scenes, "path": path, "probe": probe,
            "severity": "ok" if probe == "ok" else "error", "remedy": "" if probe == "ok" else remedy}


def report(brief: Brief, folder: str | Path, paid_video: Collection[int] = (), paid_stills: Collection[int] = ()) -> dict:
    """List each declared asset with its probe result, severity and remedy. `scenes: null` means project-wide.

    `paid_video` / `paid_stills`: scene indexes this invocation will pay to animate / to draw.
    A reference not yet supplied is an error only when a paid_video scene uses it; a scene
    marked as externally made is an error when it is in either.
    """
    root = Path(folder).expanduser().resolve()
    rows: list[dict] = []
    audio = brief.song or brief.audio_path
    if audio:
        kind = "song" if brief.resolved_format == "music_video" else "narration"
        rows.append(_file(kind, kind, audio, root, None,
                          f"Put a playable audio file at {audio} (relative to {root}) or correct the path in brief.yaml."))
    for asset in brief.assets.provided:
        rows.append(_file(asset.path, asset.kind, asset.path, root, asset.scene_scope,
                          f"Restore a readable file at {asset.path}, or remove the entry from assets.provided and the scenes' image_refs; "
                          "scenes left without a reference then need `parallax reference resolve --choice no_reference --reason`."))
    for ref in brief.references:
        scenes = [s.index for s in brief.script.scenes if ref.id in s.refs]
        fix = f"Supply the file and set status: supplied with paths on reference {ref.id} in brief.yaml, or set status: waived with a waiver_reason."
        if ref.status == "waived":
            rows.append({"id": ref.id, "kind": ref.kind, "required": False, "scenes": scenes, "path": None,
                         "probe": f"waived: {ref.waiver_reason}", "severity": "info", "remedy": ""})
        elif ref.status == "missing" or not ref.paths:
            paying = sorted(set(scenes).intersection(paid_video))
            probe = (f"not supplied: blocks paid video for scenes {_indexes(paying)}" if paying
                     else f"not supplied: blocks paid video for scenes {_indexes(scenes)}; review stills still generate" if scenes
                     else "not supplied: no scene uses it")
            rows.append({"id": ref.id, "kind": ref.kind, "required": bool(paying), "scenes": scenes, "path": None,
                         "probe": probe, "severity": "error" if paying else "warning", "remedy": fix})
        else:
            rows.extend(_file(ref.id, ref.kind, path, root, scenes, fix) for path in ref.paths)
    from .reference_gates import EXTERNAL_METHODS, _PRODUCT_TERMS
    for scene in brief.script.scenes:
        if scene.generation_method in EXTERNAL_METHODS and scene.index in {*paid_video, *paid_stills}:
            rows.append({"id": scene.scene_id, "kind": "scene_media", "required": True, "scenes": [scene.index], "path": None,
                         "probe": f"not supplied: generation_method is {scene.generation_method}, so Parallax will not pay to generate it",
                         "severity": "error",
                         "remedy": f"Supply the media: `parallax assets import --folder {root} --from MEDIA_DIR` wires a clip named {scene.scene_id}, "
                                   "or set the scene's clip_path or still_path in brief.yaml. If Parallax should generate this scene, "
                                   "set its generation_method to still or image_to_video."})
    brand = brief.brand or {}
    screens = brand.get("app_screens")
    declared = [("logo", brand.get("logo")), ("logo_on_dark", brand.get("logo_on_dark")),
                *((f"app_screens[{i}]", p) for i, p in enumerate(screens if isinstance(screens, list) else []))]
    for key, value in declared:
        # Inline logos (data: URI, <svg> markup) are not files.
        if isinstance(value, str) and value.strip() and not value.strip().startswith(("data:", "<svg")):
            rows.append(_file(f"brand.{key}", "brand", value.strip(), root, None,
                              f"Put a readable file at {value.strip()} (relative to {root}) or remove brand.{key} from brief.yaml."))
    text = " ".join([brief.goal, *(f"{s.prompt} {s.on_screen_text or ''}" for s in brief.script.scenes)])
    if _PRODUCT_TERMS.search(text) and not any(r["kind"] in _BRAND_KINDS for r in rows):
        rows.append({"id": "brand", "kind": "logo", "required": False, "scenes": None, "path": None, "probe": "not declared", "severity": "warning",
                     "remedy": "The brief mentions an app, product, logo or brand but declares no brand asset. If the video must show it, "
                               "add a brand block (`parallax guide brand`) or a references entry; nothing checks an asset that is not declared."})
    return {"status": "blocked" if any(r["severity"] == "error" for r in rows) else "ok", "requirements": rows}


def _indexes(scenes: list[int]) -> str:
    return ", ".join(map(str, scenes))


def format_report(result: dict) -> str:
    warnings = sum(r["severity"] == "warning" for r in result["requirements"])
    lines = ["coverage: blocked. Paid generation is refused until every ERROR is fixed." if result["status"] == "blocked"
             else f"coverage: ok ({len(result['requirements'])} declared asset(s) checked, {warnings} warning(s))"]
    for r in result["requirements"]:
        scenes = "" if r["scenes"] is None else f" (scenes {_indexes(r['scenes']) or 'none'})"
        path = "" if r["path"] in (None, r["id"]) else f" {r['path']}:"
        lines.append(f"  {r['severity'].upper()} {r['kind']} {r['id']}{scenes}:{path} {r['probe']}")
        if r["remedy"]:
            lines.append(f"    Fix: {r['remedy']}")
    return "\n".join(lines)


def _load(brief_path: str | Path) -> Brief:
    try:
        return Brief.from_yaml(brief_path)
    except Exception as exc:
        raise ValueError(f"coverage cannot be checked: brief {brief_path} is missing or invalid ({exc}). Fix or restore it.") from exc


def project_report(brief_path: str | Path, folder: str | Path, paid_video: Collection[int] = (), paid_stills: Collection[int] = ()) -> dict:
    """`report` for a brief on disk. Raises ValueError naming the brief when it cannot be read."""
    return report(_load(brief_path), folder, paid_video, paid_stills)


def standalone_refusal(dest: Path, *, video: bool) -> str | None:
    """Gate for a paid standalone command writing into `dest`: the refusal text, or None to proceed.

    The project is the nearest folder at or above `dest` holding brief.yaml. Outside any
    project nothing is declared, so stderr says coverage was not checked. `video`: the
    command pays for video; it names no scene, so every scene counts as the one animated.
    """
    dest = dest.expanduser().resolve()
    root = next((d for d in (dest, *dest.parents) if (d / "brief.yaml").is_file()), None)
    if root is None:
        print(f"Project coverage not checked: no brief.yaml at or above {dest}.", file=sys.stderr, flush=True)
        return None
    try:
        brief = _load(root / "brief.yaml")
    except ValueError as exc:
        return f"Error: {exc}"
    result = report(brief, root, [s.index for s in brief.script.scenes] if video else ())
    if result["status"] == "blocked":
        unsupplied = any(r["severity"] == "error" and r["path"] is None for r in result["requirements"])
        return (f"Error: project {root} declares an asset that is missing or unreadable; no provider was called.\n{format_report(result)}"
                + ("\nThis command does not know which scene it animates, so a reference any scene uses must be supplied, "
                   "or waived with status: waived and a waiver_reason, before it pays for video." if unsupplied else ""))
    print(format_report(result), file=sys.stderr, flush=True)
    return None
