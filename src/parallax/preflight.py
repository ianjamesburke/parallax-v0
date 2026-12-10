"""Pre-flight cost estimation for `parallax produce`.

Computes a per-scene cost table before any generation runs. Nothing here blocks a run;
the CLI prints the estimate and proceeds.

Public API:
  compute_preflight(plan, balance_usd=None) -> PreflightResult
  format_preflight(result) -> str
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .log import get_logger
from .models import DEFAULT_CLIP_DURATION_S, TTS_MODELS, resolve
from .shim import is_mock_asset
from .voice_defaults import DEFAULT_VOICE_MODEL, resolve_voice_defaults

log = get_logger("preflight")


@dataclass
class PreflightScene:
    index: int
    kind: str           # "still" or "clip"
    model_alias: str
    duration_s: float   # 0.0 for stills
    locked: bool
    cost_usd: float
    will_overwrite: bool = False
    # Set when the model generates at a lower resolution than the output (e.g.
    # Seedance generates at 480p and is upscaled to the output resolution).
    native_resolution: str | None = None
    output_resolution: str | None = None


def _hash_vo_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass
class PreflightResult:
    scenes: list[PreflightScene] = field(default_factory=list)
    voiceover_model: str = DEFAULT_VOICE_MODEL
    voiceover_locked: bool = False
    voiceover_cost_usd: float = 0.0
    supplied_audio_speed: float | None = None
    estimated_total_usd: float = 0.0
    balance_usd: float | None = None
    has_overwrites: bool = False
    warnings: list[str] = field(default_factory=list)


def compute_preflight(
    plan: dict[str, Any],
    balance_usd: float | None = None,
    folder: Path | None = None,
    output_resolution: str | None = None,
) -> PreflightResult:
    """Compute per-scene cost estimates from a plan dict.

    Does not make any network calls — cost comes from the model catalog.
    Locked assets (still_path / clip_path / audio_path set) contribute $0.

    When `folder` is provided, unlocked scenes are checked against
    ``folder/parallax/assets/`` for existing files that would be silently
    overwritten. Scenes with existing files get ``will_overwrite=True`` and
    the result carries ``has_overwrites=True``.

    ``output_resolution`` is the resolved final output resolution (e.g.
    "1080x1920"). Pass it from Settings.resolution so the preflight can
    show native-resolution upscale disclosures (e.g. "seedance 480p → 1080p").
    Falls back to plan.get("resolution") if not provided.
    """
    image_model = plan.get("image_model", "mid")
    video_model = plan.get("video_model", "mid")
    voice_model, _voice = resolve_voice_defaults(plan.get("voice_model"), plan.get("voice"))
    stills_only = bool(plan.get("stills_only", False))
    output_resolution = output_resolution or plan.get("resolution") or None

    assets_dir = (Path(folder) / "parallax" / "assets") if folder is not None else None

    scenes: list[PreflightScene] = []

    for s in plan.get("scenes", []):
        idx = s["index"]

        if s.get("scene_type") == "motion_graphic":
            has_motion_source = bool(s.get("motion_style") or s.get("html_path"))
            if not stills_only and not has_motion_source:
                if not s.get("clip_path"):
                    raise ValueError(f"scene {idx}: motion_graphic requires a locally rendered clip_path")
                if folder is not None:
                    clip = Path(s["clip_path"]).expanduser()
                    clip = clip if clip.is_absolute() else Path(folder) / clip
                    if not clip.is_file():
                        raise ValueError(f"scene {idx}: motion_graphic clip_path is missing: {clip}. Render the local graphic before producing.")
            elif not stills_only and s.get("clip_path") and folder is not None:
                clip = Path(s["clip_path"]).expanduser()
                clip = clip if clip.is_absolute() else Path(folder) / clip
                if not clip.is_file() and not has_motion_source:
                    raise ValueError(f"scene {idx}: motion_graphic clip_path is missing: {clip}. Render the local graphic before producing.")
            scenes.append(PreflightScene(
                index=idx, kind="clip", model_alias="local",
                duration_s=float(s.get("duration_s") or 0), locked=True, cost_usd=0.0,
            ))
            continue

        if s.get("clip_path"):
            scenes.append(PreflightScene(index=idx, kind="clip", model_alias="local", duration_s=0.0, locked=True, cost_usd=0.0))
            continue

        # --- Still ---
        still_alias = s.get("image_model") or image_model
        still_locked = bool(s.get("still_path"))
        if still_locked:
            still_cost = 0.0
        else:
            has_refs = bool(s.get("reference_images") or s.get("image_refs"))
            still_cost = resolve(still_alias, kind="image").cost_usd + (0.01 if has_refs else 0.0)

        still_file = (assets_dir / f"scene_{idx:02d}_still.png") if assets_dir is not None else None
        still_overwrite = (
            not still_locked
            and still_file is not None
            and still_file.exists()
            and not is_mock_asset(still_file)
        )

        scenes.append(PreflightScene(
            index=idx,
            kind="still",
            model_alias=still_alias,
            duration_s=0.0,
            locked=still_locked,
            cost_usd=still_cost,
            will_overwrite=still_overwrite,
        ))
        log.info("preflight scene %d: still (%s) locked=%s overwrite=%s ~$%.3f",
                 idx, still_alias, still_locked, still_overwrite, still_cost)

        # --- Clip (only if animate=True and not stills_only) ---
        if s.get("animate", False) and not stills_only:
            clip_alias = s.get("video_model") or video_model
            clip_locked = bool(s.get("clip_path"))
            duration = float(s.get("duration_s") or DEFAULT_CLIP_DURATION_S)
            if clip_locked:
                clip_cost = 0.0
                clip_native_res = None
            else:
                clip_spec = resolve(clip_alias, kind="video")
                # Estimate the billed length (the model's request_duration), not the scene length.
                duration = float(clip_spec.request_duration(duration))
                clip_cost = clip_spec.estimate_video_usd(
                    # stage_animate always supplies the approved still as the
                    # first frame, so every generated plan clip is image-conditioned.
                    duration, image_conditioned=True
                )
                clip_native_res = clip_spec.native_resolution

            clip_file = (assets_dir / f"scene_{idx:02d}_animated.mp4") if assets_dir is not None else None
            clip_overwrite = (
                not clip_locked
                and clip_file is not None
                and clip_file.exists()
                and not is_mock_asset(clip_file)
            )

            scenes.append(PreflightScene(
                index=idx,
                kind="clip",
                model_alias=clip_alias,
                duration_s=duration,
                locked=clip_locked,
                cost_usd=clip_cost,
                will_overwrite=clip_overwrite,
                native_resolution=clip_native_res,
                output_resolution=output_resolution,
            ))
            log.info("preflight scene %d: clip (%s, %.0fs) locked=%s overwrite=%s ~$%.3f",
                     idx, clip_alias, duration, clip_locked, clip_overwrite, clip_cost)

    # --- Voiceover ---
    audio_path_locked = bool(plan.get("audio_path"))
    vo_locked = audio_path_locked or stills_only
    vo_cost = 0.0
    vo_warnings: list[str] = []
    if not vo_locked:
        if voice_model in TTS_MODELS:
            chars = sum(len(sc.get("vo_text", "")) for sc in plan.get("scenes", []))
            # No script means no TTS call (stage_voiceover skips it), so no fixed cost either.
            vo_cost = TTS_MODELS[voice_model].estimate_tts_usd(chars) if chars else 0.0
        else:
            vo_warnings.append(f"voiceover cost not estimated: {voice_model!r} is not in the TTS catalog")

    # --- Locked-audio warnings ---
    locked_audio_warnings: list[str] = []
    if audio_path_locked:
        if not plan.get("audio_supplied") and float(plan.get("voice_speed", 1.0)) != 1.0:
            locked_audio_warnings.append("voice_speed ignored — audio is locked")
        trim_pauses = plan.get("trim_pauses", True)
        if trim_pauses is not False and plan.get("format") != "music_video":
            audio_path_val = plan.get("audio_path", "")
            locked_audio_warnings.append(
                f"trim_pauses ignored — audio is locked. "
                f"Run: parallax audio cap-pauses {audio_path_val} to apply manually."
            )

        vp = plan.get("voice_postprocess")
        if vp:
            vp_cap = bool(vp.get("cap_pauses", False))
            vp_speed = float(vp.get("speed", 1.0))
            if vp_cap or abs(vp_speed - 1.0) > 1e-3:
                locked_audio_warnings.append("voice_postprocess ignored — audio is locked")

        stored_hashes: dict = plan.get("vo_text_hashes") or {}
        if stored_hashes:
            for scene in plan.get("scenes", []):
                idx = str(scene.get("index", ""))
                if idx in stored_hashes:
                    current_hash = _hash_vo_text(scene.get("vo_text", ""))
                    if stored_hashes[idx] != current_hash:
                        locked_audio_warnings.append(
                            f"vo_text for scene {idx} has changed but audio_path is locked — "
                            f"alignment may be incorrect. Clear audio_path to regenerate."
                        )

    vp = plan.get("voice_postprocess")
    if vp:
        vp_speed = float(vp.get("speed", 1.0))
        plan_speed = float(plan.get("voice_speed", 1.0))
        if abs(vp_speed - 1.0) > 1e-3 and abs(plan_speed - 1.0) > 1e-3 and abs(vp_speed - plan_speed) > 1e-3:
            locked_audio_warnings.append(
                f"voice_postprocess.speed ({vp_speed}) and voice_speed ({plan_speed}) "
                "both set with different values — voice_postprocess.speed takes precedence; "
                "remove voice_speed to silence this warning"
            )

    estimated_total = sum(sc.cost_usd for sc in scenes) + vo_cost
    balance_str = f"${balance_usd:.2f}" if balance_usd is not None else "unknown"
    has_overwrites = any(sc.will_overwrite for sc in scenes)
    log.info("preflight: estimated_total=$%.3f balance=%s has_overwrites=%s",
             estimated_total, balance_str, has_overwrites)

    return PreflightResult(
        scenes=scenes,
        voiceover_model=voice_model,
        voiceover_locked=vo_locked,
        voiceover_cost_usd=vo_cost,
        supplied_audio_speed=float(plan.get("voice_speed", 1.0)) if audio_path_locked and plan.get("audio_supplied") else None,
        estimated_total_usd=estimated_total,
        balance_usd=balance_usd,
        has_overwrites=has_overwrites,
        warnings=locked_audio_warnings + vo_warnings,
    )


def print_estimate(command: str, usd: float | None) -> None:
    """Print one paid command's estimated cost to stderr before its provider call."""
    price = "no catalog price, cost unknown" if usd is None else f"~${usd:.4f}"
    print(f"Estimated cost: {price} ({command})", file=sys.stderr, flush=True)


def _short_res(res: str) -> str:
    """Convert internal resolution string (e.g. "1080x1920") to short label (e.g. "1080p").

    Uses the width (first component) which matches how Seedance and OpenRouter
    label their resolution tiers for portrait (9:16) video.
    """
    return f"{res.split('x')[0]}p"


def format_preflight(result: PreflightResult) -> str:
    """Return the formatted pre-flight cost table as a multi-line string.

    Includes the header line, per-scene rows, separator, total, and balance.
        """
    lines: list[str] = ["==> pre-flight cost estimate"]

    if result.has_overwrites:
        lines.append("    ⚠ WARNING: existing files will be overwritten (use regenerate: true to be explicit)")

    for w in result.warnings:
        lines.append(f"    ⚠ WARNING: {w}")

    for s in result.scenes:
        if s.locked:
            status = "[locked — skipping]"
        elif s.will_overwrite:
            status = "[will overwrite existing file!]"
        else:
            status = "[will regenerate]"
        if s.kind == "still":
            row = (
                f"    scene {s.index} — still ({s.model_alias})"
                f"       ~${s.cost_usd:.4f}   {status}"
            )
        else:
            res_note = ""
            if (
                s.native_resolution
                and s.output_resolution
                and s.native_resolution != _short_res(s.output_resolution)
            ):
                res_note = f" {s.native_resolution} → {_short_res(s.output_resolution)}"
            row = (
                f"    scene {s.index} — clip ({s.model_alias}{res_note}, {s.duration_s:.0f}s)"
                f"  ~${s.cost_usd:.4f}   {status}"
            )
        lines.append(row)

    # Voiceover row
    if result.supplied_audio_speed is not None:
        rate = result.supplied_audio_speed
        vo_status = f"[supplied — {rate:g}x, cached]" if rate != 1.0 else "[supplied — reused]"
    else:
        vo_status = "[locked — skipping]" if result.voiceover_locked else "[will regenerate]"
    lines.append(
        f"    voiceover ({result.voiceover_model})"
        f"      ~${result.voiceover_cost_usd:.4f}   {vo_status}"
    )

    lines.append("    ─────────────────────────────────────")
    lines.append(f"    estimated total:             ~${result.estimated_total_usd:.4f}")

    if result.balance_usd is not None:
        lines.append(f"    current balance:             ${result.balance_usd:.2f}")

    return "\n".join(lines)
