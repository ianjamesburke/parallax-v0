"""Brief-to-plan projection: every brief field is classified, and what the classification promises holds."""
from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from PIL import Image

from parallax import brief as brief_module
from parallax import cli, openrouter
from parallax.brief import Brief, BriefScene
from parallax.plan import Plan, PlanScene

_NO_REF = [{"gate": "editorial-reference", "choice": "no_reference", "scenes": [0], "note": "test"}]
_STYLE = "Flat pastel gouache, soft grain"

# A value for every CARRIED field, so the test below fails when a new one is added without one.
_CARRIED_TOP = {"aspect": "16:9", "voice": "Kore", "brand": {"name": "Acme"}, "words_path": "words.json", "headline": "Stop", "visual_style": _STYLE,
                "animate_resolution": "720x1280"}
_CARRIED_SCENE = {"index": 0, "shot_type": "character", "generation_method": "external", "vo_text": "", "aspect": "1:1", "still_path": "a.png", "clip_path": "a.mp4",
                  "motion_style": "flat-explainer", "html_path": "a.html", "regenerate": True}
_FORMATS = {
    "voiceover_ad": ({}, {"vo_text": "One two.", "prompt": "A mug"}),
    "music_video": ({"format": "music_video", "song_path": "song.mp3"}, {"start_s": 0.0, "end_s": 2.0, "lyric": "la"}),
}


def _brief(format: str, top: dict | None = None, scene: dict | None = None) -> Brief:
    base_top, base_scene = _FORMATS[format]
    return Brief.model_validate({"goal": "g", **base_top, **(top or {}), "script": {"scenes": [{"index": 0, **base_scene, **(scene or {})}]}})


@pytest.mark.parametrize("model, carried, transformed, review_only", [
    (Brief, brief_module.BRIEF_CARRIED, brief_module.BRIEF_TRANSFORMED, brief_module.BRIEF_REVIEW_ONLY),
    (BriefScene, brief_module.SCENE_CARRIED, brief_module.SCENE_TRANSFORMED, brief_module.SCENE_REVIEW_ONLY),
])
def test_every_brief_field_is_in_exactly_one_class(model, carried, transformed, review_only):
    classes = [set(carried), set(transformed), set(review_only)]
    assert sum(map(len, classes)) == len(set().union(*classes)), "a field is in two classes"
    assert set().union(*classes) == set(model.model_fields), (
        "classify every brief field in parallax/brief.py: CARRIED, TRANSFORMED or REVIEW_ONLY")
    assert all(reason.strip() for reason in [*transformed.values(), *review_only.values()])


def test_carried_fields_are_plan_fields():
    assert set(brief_module.BRIEF_CARRIED) <= set(Plan.model_fields)
    assert set(brief_module.SCENE_CARRIED) <= set(PlanScene.model_fields)
    assert (set(_CARRIED_TOP), set(_CARRIED_SCENE)) == (set(brief_module.BRIEF_CARRIED), set(brief_module.SCENE_CARRIED))


@pytest.mark.parametrize("format", _FORMATS)
def test_carried_fields_reach_the_plan_under_the_same_name(format):
    scene = {**_CARRIED_SCENE, **({"vo_text": "One two."} if format == "voiceover_ad" else {})}
    plan = _brief(format, _CARRIED_TOP, scene).to_plan_skeleton()
    assert {name: plan[name] for name in _CARRIED_TOP} == _CARRIED_TOP
    assert {name: plan["scenes"][0][name] for name in scene} == scene
    Plan.model_validate(plan)


@pytest.mark.parametrize("format", _FORMATS)
def test_review_only_fields_do_not_change_the_plan(format):
    top = {"concept_name": "c", "name": "n", "title": "t", "concept_id": "id", "narration_locked": True, "success_criteria": ["x"],
           "references": [{"id": "logo", "kind": "logo", "description": "Logo"}],
           "reference_decisions": _NO_REF}
    scene = {"purpose": "cta", "refs": ["logo"], "brand_ref": {"status": "missing", "note": "Box"}, "pause_after_s": 0.5, "on_screen_text": "HI",
             "storyboard_id": "S1", "storyboard_title": "t", "storyboard_kicker": "k", "storyboard_treatment": "tr"}
    assert (set(top), set(scene)) == (set(brief_module.BRIEF_REVIEW_ONLY) - {"goal"}, set(brief_module.SCENE_REVIEW_ONLY))
    assert _brief(format, top, scene).to_plan_skeleton() == _brief(format).to_plan_skeleton()


@pytest.mark.parametrize("format", _FORMATS)
def test_captions_false_turns_captions_off_and_unset_leaves_them_alone(format):
    assert _brief(format, {"captions": False}).to_plan_skeleton()["captions"] == "skip"
    assert "captions" not in _brief(format).to_plan_skeleton() and "captions" not in _brief(format, {"captions": True}).to_plan_skeleton()


@pytest.mark.parametrize("method", ["external", "direct_clip", "provided"])
def test_a_scene_made_outside_parallax_is_never_auto_animated(method):
    scenes = [{"index": 0, "vo_text": "One two.", "prompt": "Outside", "generation_method": method}, {"index": 1, "vo_text": "Three.", "prompt": "Ours"}]
    outside, ours = Brief.model_validate({"goal": "g", "script": {"scenes": scenes}}).to_plan_skeleton()["scenes"]
    assert "animate" not in outside and "motion_prompt" not in outside and outside["generation_method"] == method
    assert ours["animate"] is True


# ---------------------------------------------------------------- mocked provider

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg/ffprobe")


@pytest.fixture
def provider(monkeypatch, tmp_path):
    """Real mode with the paid entry points replaced by recorders of (kind, prompt, size); conftest fails any HTTP."""
    calls: list[tuple[str, str, str | None]] = []

    def generate_image(prompt, *args, out_dir: str | Path = ".", size=None, **kwargs):
        calls.append(("image", prompt, size))
        out = Path(out_dir) / "raw.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (720, 1280), "#224466").save(out)
        return str(out)

    def generate_video(prompt, *args, out_dir, size=None, **kwargs):
        calls.append(("video", prompt, size))
        out = Path(out_dir) / "raw.mp4"
        out.write_bytes(b"clip")
        return out

    def check_credits(**kwargs):
        raise openrouter.InsufficientCreditsError("halted after the pre-spend gates")

    monkeypatch.setenv("PARALLAX_TEST_MODE", "0")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    monkeypatch.setattr(openrouter, "generate_image", generate_image)
    monkeypatch.setattr(openrouter, "generate_video", generate_video)
    monkeypatch.setattr(openrouter, "check_credits", check_credits)
    return calls


@pytest.fixture
def funded(provider, monkeypatch):
    monkeypatch.setattr(openrouter, "check_credits", lambda **kwargs: SimpleNamespace(remaining=10.0, total=10.0, used=0.0))
    return provider


def _write(folder: Path, scene: dict, **top) -> Path:
    path = folder / "brief.yaml"
    path.write_text(yaml.safe_dump({"goal": "Demo", "reference_decisions": _NO_REF, **top, "script": {"scenes": [
        {"index": 0, "scene_id": "Scene_01", "vo_text": "One two.", "prompt": "A mug on a desk", **scene}]}}, sort_keys=False))
    return path


def test_visual_style_is_in_the_prompt_sent_for_a_still(tmp_path, funded):
    brief = _write(tmp_path, {"scene_type": "still"}, visual_style=_STYLE)
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--stills-only", "--json"]) == 0
    assert [call[:2] for call in funded] == [("image", f"A mug on a desk\n\nVisual style: {_STYLE}")]
    plan = yaml.safe_load((tmp_path / "parallax/scratch/plan.yaml").read_text())
    assert plan["visual_style"] == _STYLE and plan["scenes"][0]["prompt"] == "A mug on a desk"


@pytest.mark.parametrize("typed", [True, False])
def test_visual_style_and_animate_resolution_reach_the_video_call(tmp_path, provider, typed):
    from parallax.settings import resolve_settings
    from parallax.stages import PipelineState, SceneRuntime, _animate_one_scene

    Image.new("RGB", (72, 128)).save(tmp_path / "still.png")
    _write(tmp_path, {"animate": True, "motion_prompt": "Slow push in", "still_path": "still.png"}, visual_style=_STYLE, animate_resolution="720x1280")
    assert cli.main(["plan", "--folder", str(tmp_path)]) == 0
    plan_path = tmp_path / "parallax/scratch/plan.yaml"
    plan = Plan.from_yaml(plan_path)
    settings = resolve_settings(plan if typed else plan.to_dict(), tmp_path, plan_path)
    scene = plan.scenes[0]
    (tmp_path / "assets").mkdir()
    _animate_one_scene(SceneRuntime(index=0, shot_type="broll", vo_text=scene.vo_text, prompt=scene.prompt, still_path=str(tmp_path / "still.png"),
                                    aspect="9:16", animate=True, motion_prompt=scene.motion_prompt),
                       settings, PipelineState(assets_dir=str(tmp_path / "assets")), "draft")
    assert provider == [("video", f"Slow push in\n\nVisual style: {_STYLE}", "720x1280")]


def test_stills_only_still_draws_the_review_still_of_an_external_scene(tmp_path, funded):
    """Front-half flow: the clip is made outside Parallax later; the storyboard still is Parallax's."""
    brief = _write(tmp_path, {"generation_method": "external"})
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--stills-only", "--json"]) == 0
    assert [call[0] for call in funded] == ["image"]


@pytest.mark.parametrize("scene", [
    {"generation_method": "external"}, {"generation_method": "direct_clip"}, {"generation_method": "provided"},
    {"generation_method": "external", "animate": True}, {"generation_method": "external", "scene_type": "animation"},
    {"generation_method": "external", "still_path": "review.png"},
])
def test_produce_refuses_an_external_scene_with_no_clip_before_any_provider_call(tmp_path, provider, capsys, scene):
    Image.new("RGB", (720, 1280)).save(tmp_path / "review.png")
    brief = _write(tmp_path, scene)
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--json"]) == 1
    assert provider == []
    err = capsys.readouterr().err
    assert f"scene 0 (generation_method: {scene['generation_method']})" in err and "no provider was called" in err
    assert "parallax assets import" in err and "clip_path" in err


def test_produce_accepts_an_external_scene_whose_clip_is_supplied_and_never_animates_it(tmp_path, provider, capsys):
    (tmp_path / "clip.mp4").write_bytes(b"clip")
    brief = _write(tmp_path, {"generation_method": "external", "animate": True, "clip_path": "clip.mp4"})
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--json"]) == 1
    out = capsys.readouterr()
    assert "halted after the pre-spend gates" in out.out and provider == []
    estimate = out.err.split("pre-flight cost estimate")[1]
    assert "scene 0 — clip (local" in estimate and "still (" not in estimate and "will regenerate" not in estimate.split("voiceover")[0]


@needs_ffmpeg
@pytest.mark.parametrize("captions, burned", [(False, False), (None, True)])
def test_voiceover_brief_with_captions_false_burns_no_captions(tmp_path, monkeypatch, capsys, captions, burned):
    monkeypatch.setenv("PARALLAX_TEST_MODE", "1")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    brief = _write(tmp_path, {"animate": False}, **({} if captions is None else {"captions": captions}))
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--no-editor-export"]) == 0
    assert ("burn_captions" in capsys.readouterr().out) is burned
