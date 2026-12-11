"""plan.yaml — single load-time validator (mirrors `Brief`).

The plan is the engine-facing iteration artifact. It carries fully
resolved per-scene prompts, locked asset paths, model picks, and the
production-time knobs (caption style, headline, avatar, etc.). It is
authored either by hand or by `parallax plan` from a brief.

This module declares the strict (`extra="forbid"`) Pydantic v2 schema
for the YAML file. `produce.run_plan` calls `Plan.from_yaml(path)`
exactly once, then `.to_dict()` to hand a plain dict to the rest of
the pipeline — so the runtime stays dict-shaped (call sites unchanged)
while load-time validation catches typos, renamed fields, and unknown
keys with a clear error.

Field-rename guard: the v3 cleanup pass renamed:
  - `model:`         -> `image_model:`
  - `animate_model:` -> `video_model:`
and added a new `voice_model:` (default `tts-gemini` / `Charon`). A YAML using the
old names is rejected at load with a "rename to <new>" message; old
names do NOT silently work.
"""

from __future__ import annotations

import contextvars
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .brief import GenerationMethod
from .voice_defaults import DEFAULT_VOICE, DEFAULT_VOICE_MODEL, resolve_voice_defaults

_stills_only_ctx: contextvars.ContextVar[bool] = contextvars.ContextVar("_stills_only_ctx", default=False)


_ALLOWED_ASPECTS = ("9:16", "16:9", "1:1", "4:3", "3:4")


# Mapping of removed/renamed field names to their replacement. Used by both
# the top-level model and per-scene model so the same migration message can
# be emitted from either layer.
_RENAMED_PLAN_FIELDS: dict[str, str] = {
    "model": "image_model",
    "animate_model": "video_model",
    "speed": "voice_speed",
}


def _check_renamed(values: dict[str, Any], scope: str) -> None:
    """Raise ValueError for any old field name still present in `values`.

    `scope` is "plan" or "scene" — only used to make the error read well.
    Keys are removed from `values` before raising so the caller can see
    them all at once if multiple were used.
    """
    offenders = [k for k in _RENAMED_PLAN_FIELDS if k in values]
    if offenders:
        msg_parts = [
            f"  - rename `{old}:` to `{_RENAMED_PLAN_FIELDS[old]}:`"
            for old in offenders
        ]
        raise ValueError(
            f"{scope} uses removed field name(s):\n" + "\n".join(msg_parts)
        )


class Avatar(BaseModel):
    """Avatar overlay block — optional. Mirrors the keys read in
    `stages.stage_avatar`. Avatar generation was removed in Phase 1.2;
    `avatar_track` (a pre-recorded clip) is required when an avatar block
    is present at all.
    """
    model_config = ConfigDict(extra="forbid")

    avatar_track: str
    avatar_track_keyed: str | None = None
    track_start_s: float = 0.0
    position: str = "bottom_left"
    size: float = 0.40
    chroma_key: str | None = None
    chroma_similarity: float = 0.30
    chroma_blend: float = 0.03
    y_offset_pct: float | None = None
    crop_px: int = 0


class VoicePostprocess(BaseModel):
    """Auto-chain cap-pauses + speed after VO generation, then lock audio_path."""
    model_config = ConfigDict(extra="forbid")

    cap_pauses: bool = False  # Post-process the generated voiceover audio: surgically remove inter-word gaps > max_gap_s using word timestamps. Runs after voiceover generation, before audio_path is locked.
    max_gap_s: float = 0.5
    speed: float = 1.0


class PlanScene(BaseModel):
    """One scene as authored in the plan. Per-scene `image_model`,
    `video_model`, and `voice_model` overrides win over the plan-level
    defaults.
    """
    model_config = ConfigDict(extra="forbid")

    index: int
    shot_type: Literal["character", "broll", "screen"] = "broll"
    scene_type: Literal["still", "animation", "motion_graphic"] | None = None
    # direct_clip, external and provided: the clip is made outside Parallax and supplied as clip_path.
    generation_method: GenerationMethod | None = None
    vo_text: str = ""
    prompt: str = ""

    # Asset locks
    still_path: str | None = None
    clip_path: str | None = None
    motion_style: str | None = None
    html_path: str | None = None
    end_frame_path: str | None = None
    reference: bool | None = None
    reference_images: list[str] | None = None
    video_references: list[str] | None = None

    # Animate
    animate: bool = False
    motion_prompt: str | None = None
    animate_resolution: str | None = None

    # Per-scene aspect override
    aspect: str | None = None

    # Per-scene model overrides
    image_model: str | None = None
    video_model: str | None = None
    voice_model: str | None = None
    # Per-scene speed override; must agree across all overriding scenes.
    voice_speed: float | None = None

    # Timing overrides
    duration_s: float | None = None
    start_offset_s: float | None = None
    fade_in_s: float | None = None
    fade_out_s: float | None = None

    # Clip trim — seek into and/or limit the source clip window
    clip_trim_start_s: float | Literal["auto"] | None = None
    clip_trim_end_s: float | None = None

    # Static punch-in crop factor (music_video framing alternation); None = full frame.
    punch_in: float | None = Field(default=None, ge=1.0, le=2.0)

    # Ken Burns / zoom
    zoom_direction: str | None = None
    zoom_amount: float | None = None

    # Transition into this scene from the previous one (xfade). None = hard cut.
    # Applies to this scene's ENTRY transition; scene 0 transition is a no-op.
    transition: str | None = None
    transition_duration_s: float | None = None

    # Explicit re-generation signal — cleared and removed by produce on the next run.
    regenerate: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_renamed_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            _check_renamed(data, scope=f"scene {data.get('index', '?')}")
            # Remap clip_offset_s → clip_trim_start_s (transparent alias)
            if "clip_offset_s" in data:
                if "clip_trim_start_s" in data:
                    raise ValueError(
                        f"scene {data.get('index', '?')}: specify either clip_offset_s or "
                        "clip_trim_start_s, not both"
                    )
                data["clip_trim_start_s"] = data.pop("clip_offset_s")
        return data

    @model_validator(mode="before")
    @classmethod
    def _scene_type_animation(cls, data: Any) -> Any:
        from .scene_types import normalize_scene_type
        data = normalize_scene_type(data)
        if (
            isinstance(data, dict)
            and data.get("scene_type") == "motion_graphic"
            and not data.get("clip_path")
            and not data.get("motion_style")
            and not data.get("html_path")
            and not _stills_only_ctx.get()
        ):
            raise ValueError(f"scene {data.get('index', '?')}: motion_graphic requires a locally rendered clip_path; AI generation is not supported")
        return data

    @field_validator("motion_style")
    @classmethod
    def _check_motion_style(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from .html_motion import load_style_preset
        load_style_preset(v)
        return v

    @field_validator("aspect")
    @classmethod
    def _check_aspect(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in _ALLOWED_ASPECTS:
            raise ValueError(
                f"scene aspect must be one of {_ALLOWED_ASPECTS}, got {v!r}"
            )
        return v


class Plan(BaseModel):
    """Top-level plan.yaml schema."""
    model_config = ConfigDict(extra="forbid")

    # voiceover_ad (None) or music_video: a supplied song drives scene timing, played at 1.0x.
    format: Literal["voiceover_ad", "music_video"] | None = None

    # Aspect / resolution
    aspect: Literal["9:16", "16:9", "1:1", "4:3", "3:4"] = "9:16"
    resolution: str | None = None

    # Voice
    voice: str = DEFAULT_VOICE
    voice_speed: float = 1.0
    voice_model: str = DEFAULT_VOICE_MODEL
    voice_prompt: str | None = None
    brand: dict[str, Any] | None = None
    # Shared art direction, appended to every generated still and clip prompt.
    visual_style: str | None = None
    style: str | None = None
    style_hint: str | None = None
    pronunciations: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _resolve_voice_defaults(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            model, voice = resolve_voice_defaults(data.get("voice_model"), data.get("voice"))
            data["voice_model"] = model
            data["voice"] = voice
        return data

    # Models
    image_model: str = "mid"
    video_model: str = "draft"

    # Captions
    caption_style: str | dict[str, Any] = "bangers"
    fontsize: int = 55
    words_per_chunk: int | str = "smart"
    captions: str | None = None  # "skip" disables; anything else enables
    caption_animation: Any | None = None
    caption_shift_s: float = 0.0

    # Headline
    headline: str | None = None
    headline_fontsize: int | None = None
    headline_y_position: str | None = None  # ffmpeg expression for top of text block
    headline_font: Literal["bangers", "impact", "bebas", "anton", "clean"] | None = None
    headline_bg: str | None = None
    headline_color: str | None = None
    # Opening overlays are opaque from frame 0 unless explicitly opted into a fade.
    headline_fade_in_s: float = Field(default=0.0, ge=0.0)

    # Video generation resolution (plan-level default; per-scene overrides allowed)
    animate_resolution: str | None = None

    # Brief this plan was materialized from (path relative to the project folder when inside it).
    # produce re-checks that brief's reference gates, so a plan cannot bypass them.
    source_brief: str | None = None

    # Character / avatar / product
    character_image: str | None = None
    product_image: str | None = None
    avatar: Avatar | None = None

    # Voiceover audio locks
    audio_path: str | None = None
    audio_supplied: bool = False  # Raw supplied audio; apply voice_speed once to a cached copy.
    words_path: str | None = None
    # Hashes of each scene's vo_text at the time audio_path was first locked.
    # Written by produce on first lock; compared on subsequent runs to detect drift.
    vo_text_hashes: dict[str, str] | None = None

    # Pipeline behavior
    stills_only: bool = False
    # produce writes an editor XML package to <run>/editor/ after the render; false skips it.
    editor_export: bool = True
    trim_pauses: bool | float = True  # Safely cap long inter-word gaps with bilateral lead-in and crossfade. True caps at 0.75s; a float >=0.4 sets the cap; False preserves provider audio. Does NOT touch scene boundaries.
    voice_postprocess: VoicePostprocess | None = None
    titles: list[dict[str, Any]] | None = None
    animate_opening_s: float = 15.0
    allow_fallback: bool = False

    # Transitions
    default_transition: str | None = None
    default_transition_duration_s: float = 0.5

    # Scenes
    scenes: list[PlanScene]

    @model_validator(mode="wrap")
    @classmethod
    def _validate_with_stills_only_context(cls, data: Any, handler: Any) -> "Plan":
        stills_only = bool(data.get("stills_only")) if isinstance(data, dict) else False
        token = _stills_only_ctx.set(stills_only)
        try:
            return handler(data)
        finally:
            _stills_only_ctx.reset(token)

    @model_validator(mode="before")
    @classmethod
    def _reject_renamed_top_level(cls, data: Any) -> Any:
        if isinstance(data, dict):
            _check_renamed(data, scope="plan")
        return data

    @model_validator(mode="after")
    def _require_motion_graphic_clip(self) -> "Plan":
        if not self.stills_only:
            for scene in self.scenes:
                if (
                    scene.scene_type == "motion_graphic"
                    and not scene.clip_path
                    and not scene.motion_style
                    and not scene.html_path
                ):
                    raise ValueError(
                        f"scene {scene.index}: motion_graphic requires a locally rendered clip_path; AI generation is not supported"
                    )
        return self

    @field_validator("trim_pauses")
    @classmethod
    def _validate_trim_pauses(cls, value: bool | float) -> bool | float:
        if isinstance(value, float) and value < 0.4:
            raise ValueError("trim_pauses gap cap must be at least 0.4s to retain word lead-in")
        return value

    # ---------------------------------------------------------------- I/O

    @classmethod
    def from_yaml(cls, path: str | Path) -> "Plan":
        """Load and validate a plan.yaml file. Raises on schema errors."""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"plan not found: {p}")
        with p.open("r", encoding="utf-8") as fp:
            data = yaml.safe_load(fp) or {}
        if not isinstance(data, dict):
            raise ValueError(
                f"plan.yaml must be a mapping at the top level, got {type(data).__name__}"
            )
        return cls.model_validate(data)

    def to_dict(self) -> dict:
        """Round-trippable dict — what the rest of the pipeline consumes.

        `model_dump(exclude_none=True)` keeps the dict shape close to the
        original plan dict so downstream `plan.get(...)` calls behave the
        same as before validation was added.
        """
        return self.model_dump(mode="python", exclude_none=True)
