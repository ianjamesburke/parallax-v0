"""Unified media-generation client.

Three entry points: `generate_image`, `generate_video`, `generate_tts`. Each
resolves an alias from `models/`, dispatches to OpenRouter, and returns a
local file path (plus per-word timings for tts).

Backends:
  - test mode (`PARALLAX_TEST_MODE=1`): all three route through `shim.py`.
    No network, no spend, fully deterministic.
  - real mode: routes through OpenRouter (image + video via the chat /
    videos endpoints, TTS via `/api/v1/audio/speech`). OPENROUTER_API_KEY
    is the single required env var.

The fallback chain encoded in models.ModelSpec.fallback_alias is honored on
RuntimeError: if the primary errors, the resolver walks one step down and
retries. Test-mode never fails, so fallbacks are real-mode-only.

Submodules
----------
client  — HTTP primitives, auth headers, credits check
retry   — fallback chain and transient-network-error retry
image   — image generation, reference describe, aspect cue
video   — video generation and polling
tts     — TTS synthesis, emotional-tag stripping, style directives
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .. import runlog
from .. import usage as _usage
from ..context import current_session_id
from ..log import get_logger
from ..models import Kind, ModelSpec, resolve, resolve_chain
from ..shim import (
    is_test_mode,
    output_dir,
    render_mock_image,
    render_mock_tts,
    render_mock_video,
)

# ---------------------------------------------------------------------------
# Re-export submodule symbols so `from parallax.openrouter import X` keeps
# working and monkeypatching `openrouter.X` in tests patches the right binding.
# ---------------------------------------------------------------------------

from .client import (  # noqa: F401
    _BASE,
    _BASE_HEADERS,
    _auth_headers,
    _check_key,
    _get,
    _post,
    _raise_for_credits_or_status,
    _stream_post,
    _strip_or_prefix,
    capture_cost,
    note_billed_cost,
    note_estimated_cost,
    CreditsBalance,
    InsufficientCreditsError,
    UntrustedURLError,
    _download_url,
    _openrouter_get,
    is_openrouter_url,
    check_credits,
)

from .image import (  # noqa: F401
    _ASPECT_TO_REF_RES,
    VISION_MODEL,
    ReferenceDescribeError,
    _REFERENCE_DESCRIBE_PROMPT,
    _describe_reference_cache,
    _image_real,
    _validate_refs,
    analyze_image,
    describe_frames,
    describe_reference,
)

from .tts import (  # noqa: F401
    _EMOTIONAL_TAG_RE,
    _GEMINI_TTS_DEFAULT_VOICE,
    _TTS_DEFAULT_MODEL,
    _TTS_DEFAULT_STYLE,
    _TTS_DEFAULT_VOICE,
    _TTS_PCM_BYTES_PER_SAMPLE,
    _TTS_PCM_SAMPLE_RATE,
    _TTS_STYLE_PRESETS,
    _tts_evenly_distributed_words,
    _tts_real,
    _tts_real_speech,
    _tts_resolve_directive,
    strip_emotional_tags,
)

from .video import (  # noqa: F401
    _VIDEO_POLL_TIMEOUT_S,
    _video_real,
    JOB_RECEIPT_MARKER,
    JOB_RECEIPT_SCHEMA,
    JobReceiptError,
    load_job_receipt,
    resume_video_job,
    write_job_receipt,
)

from .retry import (  # noqa: F401
    _is_transient_network_error,
)

log = get_logger("openrouter")

# Poll interval lives here (not in video.py) so monkeypatching
# `openrouter._VIDEO_POLL_INTERVAL_S` in tests affects the value that
# _video_real reads from this module at runtime.
_VIDEO_POLL_INTERVAL_S = 5.0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _path_of(result: Any) -> str:
    if isinstance(result, tuple) and result and isinstance(result[0], (str, Path)):
        return str(result[0])
    if isinstance(result, (str, Path)):
        return str(result)
    return ""


def _record_usage(
    spec: ModelSpec, prompt: str, output_path: str, *, duration_ms: int, cost_usd: float, test: bool,
    cost_source: str = "billed",
    generation_ids: list[str] | None = None,
) -> None:
    _usage.record(
        session_id=current_session_id.get(),
        backend="openrouter" if not test else "shim",
        alias=spec.alias,
        fal_id=spec.model_id,
        tier=spec.tier,
        prompt=prompt[:120],
        output_path=output_path,
        duration_ms=duration_ms,
        cost_usd=cost_usd,
        cost_source=cost_source,
        generation_ids=generation_ids or [],
        test_mode=test,
    )


# ---------------------------------------------------------------------------
# Dispatcher with fallback chain
# ---------------------------------------------------------------------------

def _dispatch(
    *,
    kind: Kind,
    alias: str,
    primary_call,
    test_call,
    prompt: str,
    out_dir: Path | None,
    allow_fallback: bool = False,
) -> Path:
    spec0 = resolve(alias, kind=kind)  # validates kind early
    if is_test_mode():
        runlog.event(f"openrouter.{kind}.test", alias=alias, prompt_preview=prompt[:120])
        path = test_call(spec0)
        _record_usage(spec0, prompt, str(path), duration_ms=0, cost_usd=0.0, test=True, cost_source="test")
        return path
    return _with_fallback(kind=kind, alias=alias, primary_call=primary_call, allow_fallback=allow_fallback)


def _with_fallback(*, kind: Kind, alias: str, primary_call, allow_fallback: bool = False):
    chain = resolve_chain(alias, kind=kind)
    last_error: Exception | None = None
    for pos, spec in enumerate(chain):
        try:
            result = _call_with_transient_retry(kind=kind, spec=spec, primary_call=primary_call)
            return result
        except (InsufficientCreditsError, UntrustedURLError, ReferenceDescribeError):
            # 402 hits the wallet, not the model — every fallback is on the same
            # wallet, so trying alternates is a guaranteed waste. Re-raise loud.
            # An untrusted provider URL is a security refusal, not a model
            # failure: never resubmit (and re-pay) on another model.
            # A failed reference describe is the vision model's fault, same for every image model.
            raise
        except Exception as e:
            last_error = e
            nxt = chain[pos + 1] if pos + 1 < len(chain) else None
            if nxt and (nxt.cost_usd > spec.cost_usd or (kind == "video" and spec.end_frame and not nxt.end_frame)) and not allow_fallback:
                body = getattr(getattr(e, "response", None), "text", "")[:500]
                raise RuntimeError(f"{kind} model {spec.alias} failed ({type(e).__name__}: {e}; provider body: {body}); skipped fallback {nxt.alias} because it is pricier or lacks requested capability. Re-run with --allow-fallback / allow_fallback: true.") from e
            if nxt:
                log.warning("WARNING: %s model %s failed; substituting %s ($%.4f/unit)", kind, spec.alias, nxt.alias, nxt.cost_usd)
    # Exhausted chain
    raise RuntimeError(
        f"openrouter: all fallbacks exhausted for {kind} alias {alias!r}: "
        f"{type(last_error).__name__}: {last_error}"
    ) from last_error


def _call_with_transient_retry(*, kind: Kind, spec, primary_call):
    """Run `primary_call(spec)` with retry-on-transient-network-error.

    Three attempts, exponential backoff (1s, 2s). A transient TLS / connection
    / read / 5xx error is the network's fault, not the model's — falling
    straight through to a different model in `_with_fallback` would (a) waste
    the chance to recover the original model and (b) silently change visual
    style mid-run. Non-transient errors (validation, safety, no images
    returned) raise immediately so `_with_fallback` can move on.
    """
    import time

    last_err: Exception | None = None
    for attempt in range(3):
        t0 = time.monotonic()
        try:
            runlog.event(
                f"openrouter.{kind}.call",
                alias=spec.alias, model_id=spec.model_id,
                attempt=attempt + 1,
            )
            with capture_cost() as cost:
                result = primary_call(spec)
            duration_ms = int((time.monotonic() - t0) * 1000)
            runlog.event(
                f"openrouter.{kind}.response",
                alias=spec.alias, model_id=spec.model_id,
                duration_ms=duration_ms, ok=True,
                attempt=attempt + 1,
            )
            if cost.billed:
                cost_usd, cost_source = sum(cost.billed), "billed"
            elif cost.estimated:
                cost_usd, cost_source = sum(cost.estimated), "estimate"
            else:
                log.warning(
                    "%s alias %s: response carried no cost; recording $0 (cost_source=unknown)",
                    kind, spec.alias,
                )
                cost_usd, cost_source = 0.0, "unknown"
            _record_usage(spec, "", _path_of(result), duration_ms=duration_ms,
                          cost_usd=cost_usd, test=False, cost_source=cost_source,
                          generation_ids=cost.generation_ids)
            return result
        except (InsufficientCreditsError, UntrustedURLError):
            raise
        except Exception as e:
            duration_ms = int((time.monotonic() - t0) * 1000)
            transient = _is_transient_network_error(e)
            runlog.event(
                f"openrouter.{kind}.error",
                level="WARN",
                alias=spec.alias, model_id=spec.model_id,
                duration_ms=duration_ms,
                error=f"{type(e).__name__}: {e}",
                attempt=attempt + 1, transient=transient,
                fallback_alias=spec.fallback_alias,
            )
            if not transient or attempt == 2:
                raise
            last_err = e
            log.warning(
                "%s alias %s transient %s on attempt %d/3 — retrying",
                kind, spec.alias, type(e).__name__, attempt + 1,
            )
            time.sleep(2 ** attempt)  # 1s, 2s
    assert False, f"unreachable: retries exhausted ({last_err})"


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def generate_image(
    prompt: str,
    alias: str,
    *,
    reference_images: list[str] | list[Path] | None = None,
    out_dir: Path | None = None,
    out_file: Path | None = None,
    size: str | None = None,
    aspect_ratio: str | None = None,
    allow_fallback: bool = False,
) -> Path:
    """Generate an image via `/api/v1/images`. Output size is not chosen here: the
    catalog's `request:` params (quality / resolution) set it, to the smallest
    output with a short side of at least 720 px. `size` only drives the mock
    image dimensions in test mode.

    `aspect_ratio` (e.g. '9:16') is the user-chosen aspect; it is forwarded as
    the request's `aspect_ratio` and drives the reference pre-crop. It must be
    one the model's catalog entry lists.
    """
    spec = resolve(alias, kind="image")
    refs = _validate_refs(reference_images, spec)
    # Test-mode (shim) resolution: prefer explicit `size`, then derive from
    # `aspect_ratio` so non-9:16 runs render the correct shape under shim,
    # then fall back to the 720x1280 default.
    from ..settings import _ASPECT_TO_RESOLUTION as _ASPECT_RES
    test_resolution = size or _ASPECT_RES.get(aspect_ratio or "", "720x1280")
    return _dispatch(
        kind="image",
        alias=alias,
        primary_call=lambda s: _image_real(prompt, s, refs, out_dir, aspect_ratio=aspect_ratio, out_file=out_file),
        test_call=lambda s: render_mock_image(
            prompt=prompt, model=s.alias, out_dir=out_dir,
            resolution=test_resolution, out_file=out_file,
        ),
        prompt=prompt,
        out_dir=out_dir,
        allow_fallback=allow_fallback,
    )


def generate_video(
    prompt: str,
    alias: str,
    *,
    image_path: Path | None = None,
    end_image_path: Path | None = None,
    input_references: list[Path] | None = None,
    duration_s: float,
    out_dir: Path | None = None,
    size: str | None = None,
    aspect_ratio: str | None = None,
    resolution: str | None = None,
    allow_fallback: bool = False,
    on_submit=None,
) -> Path:
    """Generate a video. `size` is a passthrough like '1280x720' / '720x1280';
    `aspect_ratio` is e.g. '9:16'. Each video model has its own
    `supported_sizes` list (verifiable via `/api/v1/videos/models`); requesting
    a size outside that list will fail at submit time with a clear error.
    `resolution` is an optional provider tier such as '720p' and overrides a
    catalog request default.

    `end_image_path` — when set, is sent as a `last_frame` conditioning image
    alongside the `first_frame` start image, directing the model to interpolate
    between the two.

    `input_references` — character/style reference images for visual consistency
    throughout the clip. Mutually exclusive with `image_path` (frame_images):
    when `image_path` is set, the model uses frame_images and ignores
    input_references. Only pass input_references when there is no image_path.
    """
    spec = resolve(alias, kind="video")
    if end_image_path is not None:
        if image_path is None:
            raise ValueError("--end requires --start")
        if not spec.end_frame:
            from ..models import VIDEO_MODELS
            supported = ", ".join(sorted(s.alias for s in VIDEO_MODELS.values() if s.end_frame))
            raise ValueError(f"Video model {alias!r} does not support end frames. Choose one of: {supported}.")
    from ..settings import _ASPECT_TO_RESOLUTION as _ASPECT_RES
    test_resolution = size or _ASPECT_RES.get(aspect_ratio or "", "720x1280")
    # Mock image-to-video keeps the start-frame geometry, making contact-sheet
    # and assembly iteration representative without touching a provider.
    if is_test_mode() and image_path is not None and not size:
        try:
            from PIL import Image
            with Image.open(image_path) as _im:
                test_resolution = f"{_im.width}x{_im.height}"
        except Exception:
            pass
    return _dispatch(
        kind="video",
        alias=alias,
        primary_call=lambda spec: _video_real(
            prompt, spec, image_path, duration_s, out_dir,
            size=size, aspect_ratio=aspect_ratio,
            resolution=resolution,
            end_image_path=end_image_path,
            input_references=input_references,
            on_submit=on_submit,
        ),
        test_call=lambda spec: render_mock_video(
            prompt=f"MOCK · {spec.alias} · {prompt[:40]}", model=spec.alias, duration_s=duration_s, out_dir=out_dir,
            resolution=test_resolution,
        ),
        prompt=prompt,
        out_dir=out_dir,
        allow_fallback=allow_fallback,
    )


def generate_tts(
    text: str,
    alias: str,
    *,
    voice: str = "default",
    voice_description: str | None = None,
    out_dir: Path | None = None,
    style: str | None = None,
    style_hint: str | None = None,
) -> tuple[Path, list[dict[str, Any]], float]:
    """Returns (audio_path, words [{word, start, end}], total_duration_s).

    Two backends are supported depending on the alias:
      chat_audio (tts-mini): OpenAI gpt-audio-mini via chat-completions audio
        modality. Inline [emotional] tags are stripped before sending.
      speech (tts-gemini): Gemini TTS via /api/v1/audio/speech. Inline
        [emotional] tags are passed through to the model unchanged — Gemini
        interprets them natively for expressive delivery.

    Voice names are backend-specific; see `parallax models show <alias>`.
    """
    out = out_dir or output_dir()
    spec0 = resolve(alias, kind="tts")

    if voice and voice != "default" and spec0.voices and voice not in spec0.voices:
        raise ValueError(
            f"Voice {voice!r} is not available for {spec0.alias!r}. "
            f"Valid voices: {', '.join(spec0.voices)}"
        )

    if is_test_mode():
        runlog.event("openrouter.tts.test", alias=alias, chars=len(text), voice=voice)
        result = render_mock_tts(text=text, voice=voice, out_dir=out)
        _record_usage(spec0, text, str(result[0]), duration_ms=0, cost_usd=0.0, test=True)
        return result

    def _tts_call(spec):
        # /audio/speech responses carry no usage; record the catalog rate on the spoken text.
        note_estimated_cost(spec.estimate_tts_usd(len(text)))
        model_id = _strip_or_prefix(spec.model_id)
        if spec.tts_backend == "speech":
            chosen_voice = voice if voice and voice != "default" else _GEMINI_TTS_DEFAULT_VOICE
            # Gemini: pass emotional tags through unchanged
            return _tts_real_speech(text, voice=chosen_voice, out_dir=out, model=model_id)
        else:
            chosen_voice = voice if voice and voice != "default" else _TTS_DEFAULT_VOICE
            # Default style applies only when neither style nor style_hint was
            # explicitly passed — passing style=None means "natural" (no prefix).
            effective_style = style if (style or style_hint) else _TTS_DEFAULT_STYLE
            # chat_audio backends don't interpret inline tags — strip them so the
            # model reads clean text rather than pronouncing the brackets literally.
            return _tts_real(
                strip_emotional_tags(text), voice=chosen_voice, out_dir=out,
                style=effective_style, style_hint=style_hint, model=model_id,
            )

    return _with_fallback(kind="tts", alias=alias, primary_call=_tts_call)
