"""brief.yaml — first-class CLI primitive for video specs.

A brief describes WHAT to make ("goal", "aspect", "voice") and what raw
assets are required to make it, without committing to per-scene prompts
or model picks. `parallax plan --folder ...` consumes a brief and emits
a fully-resolved `plan.yaml` with prompts, locked references, and
generation steps. `parallax produce --brief ...` is a shortcut that
plans + produces in one shot.

The Brief is the iteration artifact for the human + agent. Plan.yaml
remains the iteration artifact for the engine. Both are YAML.

Schema (informal):

    goal: "Promote the new Lion energy drink"
    aspect: 9:16          # 9:16 | 16:9 | 1:1 | 4:3 | 3:4
    voice: Charon          # TTS voice name (Gemini default; choose nova with tts-mini)
    voice_speed: 1.15
    success_criteria:
      - "Hook lands in <2s"
      - "Product visible in scene 1"

    assets:
      provided:
        - path: brand/logo.png
          kind: product_ref
          description: "Lion can"
        - path: brand/founder.png
          kind: character_ref
      generated:                # optional inventory; the planner uses
        - kind: still            # this to decide what to call models for
          scene_index: 0
        - kind: video_clip
          scene_index: 1

    script:
      scenes:
        - index: 0
          shot_type: character
          vo_text: "Lions don't apologize."
          prompt: "Founder holding the can in golden hour..."
        - index: 1
          shot_type: broll
          animate: true
          vo_text: "..."
          prompt: "..."
          motion_prompt: "Slow zoom on..."

Provided assets must exist on disk relative to the project folder;
`Brief.validate_assets(folder)` enforces that before planning starts.
Generated assets are an inventory hint to the planner — they're allowed
to be missing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import warnings
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


_ALLOWED_ASPECTS = ("9:16", "16:9", "1:1", "4:3", "3:4")
PUNCH_IN_ZOOM = 1.25  # music_video punch-in crop between adjacent shots from one source


def source_key(scene: Any) -> str | None:
    """Footage identity for cut readability: file stem, so a clip and its first-frame still match."""
    path = scene.clip_path or scene.still_path
    return Path(path).stem.lower() if path else None


class ProvidedAsset(BaseModel):
    """A file the user supplies. Must exist on disk before planning runs."""
    model_config = ConfigDict(extra="forbid")

    path: str
    kind: Literal["style_ref", "product_ref", "character_ref"]
    description: str | None = None
    source_url: str | None = None
    # None: global wiring (planner uses it for every matching scene). A list: used only for these scenes, via image_refs.
    scene_scope: list[int] | None = None
    origin: Literal["supplied", "generated", "official"] = "supplied"
    review_status: Literal["pending", "approved"] = "pending"

    @field_validator("source_url")
    @classmethod
    def _check_source_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("source_url must be an http(s) URL with a hostname")
        return value



class ReferenceDecision(BaseModel):
    """Audit record of how a storyboard reference gate was resolved.

    Written by `parallax reference resolve`. A `no_reference` decision is what
    closes a gate for scenes that intentionally have no image reference.
    """
    model_config = ConfigDict(extra="forbid")

    gate: Literal["editorial-reference", "product-reference"]
    choice: Literal["supplied", "official", "generated_anchor", "no_reference"]
    scenes: list[int]
    note: str  # no_reference: reason; generated_anchor: who authorized the spend; else provenance
    asset: str | None = None  # generated_anchor only: None means authorized but not yet generated


class GeneratedAsset(BaseModel):
    """An asset the pipeline will produce. Optional inventory hint."""
    model_config = ConfigDict(extra="forbid")

    kind: Literal["still", "video_clip", "voiceover"]
    scene_index: int | None = None


class Assets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provided: list[ProvidedAsset] = Field(default_factory=list)
    generated: list[GeneratedAsset] = Field(default_factory=list)


class BrandRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["supplied", "missing", "not_needed"] = "not_needed"
    paths: list[str] = Field(default_factory=list)
    note: str | None = None

class Reference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9]+(?:[_-][a-z0-9]+)*$")
    kind: Literal["logo", "packaging", "app_ui", "product", "other"]
    description: str
    status: Literal["supplied", "missing", "waived"] = "missing"
    paths: list[str] = Field(default_factory=list)
    waiver_reason: str | None = Field(default=None, description="Required with status: waived: why the video ships without this asset. A reference left at status: missing blocks paid video for the scenes that use it (review stills still generate) until it is supplied or waived.")

    @model_validator(mode="after")
    def _waiver_needs_reason(self):
        if self.status == "waived" and not (self.waiver_reason or "").strip():
            raise ValueError(f"reference '{self.id}' has status: waived but no waiver_reason; state why the video can ship without it")
        return self

class Take(BaseModel):
    model_config = ConfigDict(extra="forbid")
    take_id: str
    filename: str
    source_filename: str | None = None
    preferred: bool = False
    required: bool = False

class Timing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    estimate_wps: float = Field(default=3.0, gt=0, allow_inf_nan=False)
    speed: float = Field(default=1.0, gt=0, allow_inf_nan=False)
    handle_s: float = Field(default=1.0, ge=0, allow_inf_nan=False)

class BriefScene(BaseModel):
    """One scene as authored in the brief. The planner expands these into
    full plan-scene records (model alias, locked still paths, etc.)."""
    model_config = ConfigDict(extra="forbid")

    index: int
    scene_id: str | None = None
    purpose: Literal["establish", "action", "reaction", "product_ui", "proof", "transition", "cta"] | None = None
    generation_method: Literal["still", "image_to_video", "direct_clip", "external", "local_graphic", "provided"] | None = None
    brand_ref: BrandRef = Field(default_factory=BrandRef)
    refs: list[str] = Field(default_factory=list)
    takes: list[Take] = Field(default_factory=list)
    pause_after_s: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    shot_type: Literal["character", "broll", "screen"] = "broll"
    scene_type: Literal["still", "animation", "motion_graphic"] | None = None
    vo_text: str
    prompt: str
    animate: bool = False
    motion_prompt: str | None = None
    aspect: str | None = None  # per-scene override; defaults to brief.aspect
    image_refs: list[str] = Field(default_factory=list)
    still_path: str | None = None  # approved still from a prior version — skips generation
    clip_path: str | None = None  # reusable locally rendered or previously generated clip
    motion_style: str | None = None  # HTML/SVG + GSAP motion style preset name (for motion_graphic scenes)
    html_path: str | None = None  # generated or authored HTML motion scene path
    on_screen_text: str | None = None  # storyboard copy; not automatically burned into video
    # Declared cut times. music_video: required, on the song clock. voiceover_ad: optional, on every
    # scene or none; the picture cuts at these times and the narration plays through unmoved.
    start_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    end_s: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    lyric: str | None = None  # lyric sung during this scene (storyboard + review only; captions come from lyrics.json)
    # Source in-point into clip_path: reuse one generated clip for several shots at different in-points.
    clip_in_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # music_video: wide (full frame) or punch_in (~1.25x crop). Unset: adjacent shots from the
    # same source alternate automatically so the cut reads.
    framing: Literal["wide", "punch_in"] | None = None
    regenerate: bool = False  # when true, clears locks on produce and archives the previous version to parallax/assets/versions/
    # Presentation-only fields used by an imported finished-cut storyboard.  They
    # deliberately do not participate in planning or production.
    storyboard_id: str | None = None
    storyboard_title: str | None = None
    storyboard_kicker: str | None = None
    storyboard_treatment: str | None = None

    @model_validator(mode="after")
    def _identity(self):
        if self.scene_id is None:
            object.__setattr__(self, "scene_id", f"Scene_{self.index + 1:02d}")
        if self.storyboard_id is None:
            object.__setattr__(self, "storyboard_id", self.scene_id)
        return self

    @model_validator(mode="before")
    @classmethod
    def _scene_type_animation(cls, data: Any) -> Any:
        from .scene_types import normalize_scene_type
        return normalize_scene_type(data)

    @property
    def resolved_scene_type(self) -> str:
        return self.scene_type or ("animation" if self.animate else "still")

    @model_validator(mode="before")
    @classmethod
    def _migrate_image_ref(cls, data: Any) -> Any:
        if isinstance(data, dict) and "image_ref" in data:
            warnings.warn(
                "BriefScene.image_ref is deprecated — use image_refs: list[str] instead",
                DeprecationWarning,
                stacklevel=2,
            )
            val = data.pop("image_ref")
            if val is not None:
                existing = data.get("image_refs", [])
                data["image_refs"] = list(existing) + [val]
        return data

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

    @field_validator("motion_style")
    @classmethod
    def _check_motion_style(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from .html_motion import load_style_preset
        load_style_preset(v)
        return v


class Script(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenes: list[BriefScene]


class Brief(BaseModel):
    """Top-level brief.yaml schema."""
    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{
        "goal": "Describe the story",
        "references": [{"id": "wellybox_ui", "kind": "app_ui", "description": "WellyBox app UI", "status": "missing", "paths": []}],
        "script": {"scenes": [{"index": 0, "vo_text": "Exact narration.", "prompt": "The WellyBox app receipt screen.", "refs": ["wellybox_ui"]}]},
    }]})

    goal: str
    # voiceover_ad: narration drives scenes (default when absent and no song is supplied).
    # music_video: a supplied song drives time-based scenes; inferred when song_path is set.
    format: Literal["voiceover_ad", "music_video"] | None = None
    song_path: str | None = None  # music_video: the song, played untouched at 1.0x
    captions: bool | None = None  # music_video: lyric captions default on; false turns them off
    visual_style: str | None = None
    concept_name: str | None = None
    name: str | None = None
    title: str | None = None
    concept_id: str | None = None
    headline: str | None = None  # opening overlay, never included in voiceover
    aspect: Literal["9:16", "16:9", "1:1", "4:3", "3:4"] = "9:16"
    voice: str = "Charon"
    voice_prompt: str | None = None
    brand: dict[str, Any] | None = None
    references: list[Reference] = Field(default_factory=list, description="Only the advertised product’s own logo, packaging, app UI or product photo counts. The character’s own phone, inbox, laptop and other apps are generic; VO mentioning the brand does not put it on screen. Jim scrolling his own email inbox is generic; the WellyBox app receipt screen cites wellybox_ui (app_ui). Keep one entry per real asset and reuse its id in scene refs.")
    voice_speed: float = 1.0
    audio_path: str | None = None
    words_path: str | None = None
    timing: Timing = Field(default_factory=Timing)
    # Video-gen resolution — upscaled to the output resolution during assembly.
    # Lower is cheaper. Seedance 2.0 Fast: 480p=$0.054/s, 720p=$0.121/s, 1080p=$0.272/s.
    # Defaults are aspect-aware (9:16→480x854, 16:9→854x480, 1:1→480x480).
    animate_resolution: str | None = None  # None = use aspect-derived default
    animate_opening_s: float = 15.0  # social default: opening beats must move
    # When true, the planner auto-sets `reference: true` on every character scene
    # so the engine uses `character_image` as the reference for still generation.
    character_reference: bool = False
    # True when the narration text is final: pacing advisories are flagged locked_by_narration. They still stand.
    narration_locked: bool = False
    pronunciations: dict[str, str] = Field(default_factory=dict)
    success_criteria: list[str] = Field(default_factory=list)
    assets: Assets = Field(default_factory=Assets)
    reference_decisions: list[ReferenceDecision] = Field(default_factory=list)
    script: Script

    # ---------------------------------------------------------------- Format

    @property
    def resolved_format(self) -> str:
        """Explicit `format`, else music_video when a song is supplied, else voiceover_ad."""
        return self.format or ("music_video" if self.song_path else "voiceover_ad")

    @property
    def timed(self) -> bool:
        """Scenes declare start_s/end_s: always for music_video, all-or-none for voiceover_ad."""
        return bool(self.script.scenes) and self.script.scenes[0].start_s is not None

    @property
    def song(self) -> str | None:
        return self.song_path or (self.audio_path if self.resolved_format == "music_video" else None)

    @model_validator(mode="before")
    @classmethod
    def _music_video_defaults(cls, data: Any) -> Any:
        # music_video scenes carry lyric + timing, not narration: vo_text and prompt default to "".
        if isinstance(data, dict) and (data.get("format") or ("music_video" if data.get("song_path") else None)) == "music_video":
            script = data.get("script")
            if isinstance(script, dict) and isinstance(script.get("scenes"), list):
                script = dict(script)
                script["scenes"] = [{"vo_text": "", "prompt": "", **s} if isinstance(s, dict) else s for s in script["scenes"]]
                data = {**data, "script": script}
        return data

    @model_validator(mode="after")
    def _format_rules(self):
        scenes = self.script.scenes
        music_video = self.resolved_format == "music_video"
        if music_video:
            if not self.song:
                raise ValueError("format: music_video needs song_path (the song file, relative to the project folder)")
            spoken = [s.scene_id for s in scenes if s.vo_text.strip()]
            if spoken:
                raise ValueError(f"music_video scenes use lyric, not vo_text ({', '.join(spoken[:3])}); nothing is synthesized. Move the text to lyric.")
        elif all(s.start_s is None and s.end_s is None for s in scenes):
            return self
        previous_end = 0.0
        for s in scenes:
            if s.start_s is None or s.end_s is None:
                if music_video:
                    raise ValueError(f"{s.scene_id}: music_video scenes need start_s and end_s (run `parallax segment`)")
                raise ValueError(f"{s.scene_id}: needs both start_s and end_s. Cut times go on every scene or on none; add them here or remove start_s/end_s from the other scenes")
            if s.end_s <= s.start_s:
                raise ValueError(f"{s.scene_id}: end_s {s.end_s} must be after start_s {s.start_s}")
            if abs(s.start_s - previous_end) > 0.011:
                raise ValueError(f"{s.scene_id}: start_s {s.start_s} must equal the previous scene's end_s {previous_end} (scenes tile the {'song' if music_video else 'video'} with no gaps or overlaps)")
            previous_end = s.end_s
        return self

    # ---------------------------------------------------------------- I/O

    @model_validator(mode="after")
    def _timing_speed(self):
        if "timing" not in self.model_fields_set:
            self.timing.speed = self.voice_speed
        import re
        for scene in self.script.scenes:
            legacy = scene.brand_ref
            if legacy.status == "not_needed":
                continue
            description = legacy.note or "Brand reference"
            base = re.sub(r"[^a-z0-9]+", "_", description.lower()).strip("_") or "brand_reference"
            ref_id = base
            n = 2
            while any(r.id == ref_id and (r.description, r.status, r.paths, r.kind) != (description, legacy.status, legacy.paths, "other") for r in self.references):
                ref_id = f"{base}_{n}"
                n += 1
            if not any(r.id == ref_id for r in self.references):
                self.references.append(Reference(id=ref_id, kind="other", description=description, status=legacy.status, paths=legacy.paths))
            if ref_id not in scene.refs:
                scene.refs.append(ref_id)
        ids = [r.id for r in self.references]
        if len(ids) != len(set(ids)):
            raise ValueError("Reference ids must be unique")
        for scene in self.script.scenes:
            for ref_id in scene.refs:
                if ref_id not in ids:
                    raise ValueError(f"{scene.scene_id} cites unknown reference '{ref_id}'")
        return self

    @classmethod
    def from_yaml(cls, path: str | Path) -> "Brief":
        """Load and validate a brief.yaml file. Raises on schema errors."""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"brief not found: {p}")
        with p.open("r", encoding="utf-8") as fp:
            data = yaml.safe_load(fp) or {}
        if not isinstance(data, dict):
            raise ValueError(
                f"brief.yaml must be a mapping at the top level, got {type(data).__name__}"
            )
        return cls.model_validate(data)

    def to_dict(self) -> dict:
        """Round-trippable dict representation (JSON-safe)."""
        return self.model_dump(mode="json")

    # --------------------------------------------------------- Validation

    def validate_assets(self, folder: str | Path) -> list[str]:
        """Check provided assets, scene references, and still/clip locks exist.

        Returns a list of missing absolute paths (empty = all good).
        Generated assets are NOT checked — they're an inventory hint, not
        a precondition.
        """
        root = Path(folder).expanduser().resolve()
        missing: list[str] = []
        for asset_path in (self.audio_path, self.words_path, self.song_path):
            if asset_path:
                ap = Path(asset_path).expanduser()
                full = ap if ap.is_absolute() else root / ap
                if not full.is_file(): missing.append(str(full))
        for asset in self.assets.provided:
            ap = Path(asset.path)
            full = ap if ap.is_absolute() else root / ap
            if not full.is_file():
                missing.append(str(full))
        for scene in self.script.scenes:
            for asset_path in [scene.still_path, scene.clip_path, scene.html_path, *scene.image_refs]:
                if asset_path:
                    sp = Path(asset_path).expanduser()
                    full = sp if sp.is_absolute() else root / sp
                    if not full.is_file():
                        missing.append(str(full))
        return missing

    # ----------------------------------------------------- Plan derivation

    def to_plan_skeleton(self, *, stills_only: bool = False) -> dict:
        """Project the brief into a partial plan.yaml dict.

        The planner (`parallax plan`) is responsible for filling in
        per-scene model aliases, locked stills, and any
        provider-specific fields. This method gives it a starting point
        with the brief's deterministic fields already populated.
        """
        if not stills_only:
            for scene in self.script.scenes:
                if (
                    scene.scene_type == "motion_graphic"
                    and not scene.clip_path
                    and not scene.motion_style
                    and not scene.html_path
                ):
                    raise ValueError(
                        f"scene {scene.index}: motion_graphic needs a locally rendered clip_path before planning. "
                        "Review the storyboard, render the graphic, then add its clip_path; AI generation is not supported for this scene type."
                    )
        if self.resolved_format == "music_video":
            return self._music_video_plan_skeleton(stills_only=stills_only)
        # Scene starts are the declared cut times, else an estimate from the configured words/s and
        # voice speed, which is deliberately conservative: every beat beginning in the opening
        # window is animated unless the author explicitly wrote animate: false.
        cursor = 0.0
        scenes_out = []
        for s in self.script.scenes:
            explicit_false = "animate" in s.model_fields_set and not s.animate
            auto = self.aspect == "9:16" and cursor < self.animate_opening_s and not explicit_false and s.resolved_scene_type == "still" and s.generation_method not in ("direct_clip", "external")
            animate = s.animate or auto
            item = {
                "index": s.index, "shot_type": s.shot_type,
                **({"scene_type": "animation"} if auto else ({"scene_type": s.scene_type} if s.scene_type else {})),
                "vo_text": s.vo_text, "prompt": s.prompt,
                # Measured from the previous end_s so each cut lands on its declared time.
                **({"duration_s": round(s.end_s - cursor, 3)} if self.timed else {}),  # type: ignore[operator]
                **({"animate": True} if animate else {}),
                **({"motion_prompt": s.motion_prompt or s.prompt} if animate else {}),
                **({"aspect": s.aspect} if s.aspect else {}), **({"reference_images": s.image_refs} if s.image_refs else {}),
                **({"reference": True} if self.character_reference and s.shot_type == "character" else {}),
                **({"still_path": s.still_path} if s.still_path else {}), **({"clip_path": s.clip_path} if s.clip_path else {}),
                **({"clip_trim_start_s": s.clip_in_s} if s.clip_in_s else {}),
                **({"motion_style": s.motion_style} if s.motion_style else {}),
                **({"html_path": s.html_path} if s.html_path else {}),
                **({"regenerate": True} if s.regenerate else {}),
            }
            scenes_out.append(item)
            cursor = s.end_s if self.timed else cursor + max(.5, len(s.vo_text.split()) / (self.timing.estimate_wps * self.timing.speed))  # type: ignore[assignment]
        return {
            **self._plan_carry_through(stills_only=stills_only),
            **({"voice_prompt": self.voice_prompt} if self.voice_prompt else {}),
            "voice_speed": self.voice_speed if "voice_speed" in self.model_fields_set or not self.audio_path else 1.15,
            **({"audio_path": self.audio_path, "audio_supplied": True} if self.audio_path else {}),
            **({"pronunciations": self.pronunciations} if self.pronunciations else {}),
            "animate_opening_s": self.animate_opening_s,
            "scenes": scenes_out,
        }

    def _plan_carry_through(self, *, stills_only: bool) -> dict:
        """Top-level plan keys every format copies from the brief unchanged."""
        return {
            "aspect": self.aspect,
            "voice": self.voice,
            **({"brand": self.brand} if self.brand else {}),
            **({"words_path": self.words_path} if self.words_path else {}),
            **({"stills_only": True} if stills_only else {}),
            **({"headline": self.headline} if self.headline else {}),
        }

    def music_video_framings(self) -> list[str]:
        """Resolved framing per scene: explicit `framing`, else alternate wide/punch_in whenever a
        scene shows the same source as the previous one (Scene_07.mp4 and Scene_07.jpg are one source)."""
        out: list[str] = []
        prev_key = None
        for s in self.script.scenes:
            key = source_key(s)
            if s.framing:
                framing = s.framing
            elif key is not None and key == prev_key and out:
                framing = "wide" if out[-1] == "punch_in" else "punch_in"
            else:
                framing = "wide"
            out.append(framing)
            prev_key = key
        return out

    def _music_video_plan_skeleton(self, *, stills_only: bool = False) -> dict:
        """music_video: the song plays untouched at 1.0x and scenes cut on the song clock.

        No auto-animation (that would spend); stills get a slow 6% push-in; clip_in_s
        becomes the clip trim in-point. Assembly never loops a short clip in this format.
        """
        scenes_out = []
        for s, framing in zip(self.script.scenes, self.music_video_framings()):
            item: dict[str, Any] = {
                "index": s.index, "shot_type": s.shot_type,
                **({"scene_type": s.scene_type} if s.scene_type else {}),
                **({"punch_in": PUNCH_IN_ZOOM} if framing == "punch_in" else {}),
                "vo_text": "", "prompt": s.prompt or (s.lyric or ""),
                "duration_s": round(float(s.end_s) - float(s.start_s), 3),  # type: ignore[arg-type]
                **({"animate": True, "motion_prompt": s.motion_prompt or s.prompt} if s.animate else {}),
                **({"aspect": s.aspect} if s.aspect else {}), **({"reference_images": s.image_refs} if s.image_refs else {}),
                **({"still_path": s.still_path} if s.still_path else {}), **({"clip_path": s.clip_path} if s.clip_path else {}),
                **({"clip_trim_start_s": s.clip_in_s} if s.clip_in_s else {}),
                **({"motion_style": s.motion_style} if s.motion_style else {}),
                **({"html_path": s.html_path} if s.html_path else {}),
                **({"regenerate": True} if s.regenerate else {}),
            }
            if not s.clip_path and s.resolved_scene_type == "still" and not s.animate:
                item.update(zoom_direction="in", zoom_amount=1.06)
            scenes_out.append(item)
        return {
            "format": "music_video",
            **self._plan_carry_through(stills_only=stills_only),
            "voice_speed": 1.0,
            "audio_path": self.song,
            "audio_supplied": True,
            **({"captions": "skip"} if self.captions is False else {}),
            "animate_opening_s": 0.0,
            "scenes": scenes_out,
        }
