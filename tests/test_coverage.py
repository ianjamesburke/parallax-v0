"""Pre-spend coverage: declared assets are probed before any paid provider call."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from PIL import Image

from parallax import cli, openrouter
from parallax.brief import Brief
from parallax.coverage import format_report, report

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg/ffprobe")

# Answers the editorial gate so the reference gates stay out of these tests.
_NO_REF = [{"gate": "editorial-reference", "choice": "no_reference", "scenes": [0], "note": "test"}]


def _png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 96), "#aabbcc").save(path)


def _tone(path: Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(path)], check=True)


def _brief(scene: dict | None = None, **top) -> dict:
    return {"goal": "Demo", "reference_decisions": _NO_REF, **top,
            "script": {"scenes": [{"index": 0, "scene_type": "still", "vo_text": "One two.", "prompt": "A mug on a desk", **(scene or {})}]}}


def _music_video(**top) -> dict:
    return {"goal": "mv", "format": "music_video", "song_path": "song.mp3", "reference_decisions": _NO_REF, **top,
            "script": {"scenes": [{"index": 0, "start_s": 0.0, "end_s": 2.0, "lyric": "la", "prompt": "a mug on a desk"}]}}


def _write(folder: Path, data: dict) -> Path:
    path = folder / "brief.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def _logo_ref(**over) -> dict:
    return {"id": "logo", "kind": "logo", "description": "Logo", "status": "supplied", "paths": ["brand/logo.png"], **over}


_MISSING = _logo_ref(status="missing", paths=[])
_WAIVED = _logo_ref(status="waived", paths=[], waiver_reason="client has no logo yet")
# A scene the run pays to animate, citing the logo reference.
_ANIMATED_WITH_LOGO = {"scene_type": "animation", "animate": True, "refs": ["logo"]}


@pytest.fixture
def provider(monkeypatch, tmp_path):
    """Real mode with the paid entry points replaced by counters; conftest already fails any HTTP."""
    calls: list[str] = []

    def generate_image(*args, out_dir: str | Path = ".", out_file: str | Path | None = None, **kwargs):
        calls.append("image")
        out = Path(out_file) if out_file else Path(out_dir) / "raw.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (720, 1280), "#224466").save(out)
        return str(out)

    monkeypatch.setenv("PARALLAX_TEST_MODE", "0")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    def _clip(name: str, out_dir: str | Path) -> Path:
        calls.append(name)
        out = Path(out_dir) / "raw.mp4"
        out.write_bytes(b"clip")
        return out

    monkeypatch.setattr(openrouter, "generate_image", generate_image)
    monkeypatch.setattr(openrouter, "generate_video", lambda *args, out_dir, **kwargs: _clip("video", out_dir))
    monkeypatch.setattr(openrouter, "resume_video_job", lambda job_path, out_dir, *, root: _clip("resume", out_dir))
    monkeypatch.setattr(openrouter, "check_credits",
                        lambda **kw: calls.append("credits") or SimpleNamespace(remaining=10.0, total=10.0, used=0.0))
    return calls


@pytest.fixture
def halted(provider, monkeypatch):
    """Past the coverage gate the next step is the credits call; end the run there rather than render a video."""
    def check_credits(**kwargs):
        provider.append("credits")
        raise openrouter.InsufficientCreditsError("halted after the coverage gate")

    monkeypatch.setattr(openrouter, "check_credits", check_credits)
    return provider


def _produce(folder: Path, *extra: str) -> list[str]:
    return ["produce", "--folder", str(folder), "--stills-only", "--json", *extra]


# ---------------------------------------------------------------- report


@needs_ffmpeg
def test_valid_declared_assets_pass(tmp_path):
    for name in ("refs/char.png", "refs/style.png", "brand/logo.png", "brand/screen.png"):
        _png(tmp_path / name)
    _tone(tmp_path / "song.mp3")
    brief = Brief.model_validate(_music_video(
        assets={"provided": [{"path": "refs/char.png", "kind": "character_ref"}, {"path": "refs/style.png", "kind": "style_ref", "scene_scope": [0]}]},
        references=[_logo_ref()], brand={"name": "X", "logo": "brand/logo.png", "app_screens": ["brand/screen.png"]}))
    result = report(brief, tmp_path)
    assert result["status"] == "ok"
    assert [(r["kind"], r["path"], r["probe"], r["severity"]) for r in result["requirements"]] == [
        ("song", "song.mp3", "ok", "ok"), ("character_ref", "refs/char.png", "ok", "ok"), ("style_ref", "refs/style.png", "ok", "ok"),
        ("logo", "brand/logo.png", "ok", "ok"), ("brand", "brand/logo.png", "ok", "ok"), ("brand", "brand/screen.png", "ok", "ok")]
    assert all(set(r) == {"id", "kind", "required", "scenes", "path", "probe", "severity", "remedy"} for r in result["requirements"])


@pytest.mark.parametrize("top, garbage, probe", [
    ({"assets": {"provided": [{"path": "refs/char.png", "kind": "character_ref"}]}}, None, "missing"),
    ({"assets": {"provided": [{"path": "refs/style.png", "kind": "style_ref"}]}}, "refs/style.png", "unreadable"),
    ({"references": [_logo_ref()]}, None, "missing"),
    ({"brand": {"logo": "brand/logo.png"}}, None, "missing"),
    ({"audio_path": "vo.mp3"}, "vo.mp3", "unreadable"),
])
def test_missing_or_unreadable_declared_asset_blocks(tmp_path, top, garbage, probe):
    if garbage:
        (tmp_path / garbage).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / garbage).write_bytes(b"not media")
    result = report(Brief.model_validate(_brief(**top)), tmp_path)
    assert result["status"] == "blocked"
    [row] = [r for r in result["requirements"] if r["severity"] == "error"]
    assert row["probe"].startswith(probe) and row["remedy"]
    text = format_report(result)
    assert "coverage: blocked" in text and row["probe"] in text and row["remedy"] in text


@pytest.mark.parametrize("ref", [_MISSING, _logo_ref(paths=[])])
def test_reference_not_yet_supplied_blocks_only_paid_video_for_a_scene_that_uses_it(tmp_path, ref):
    """`missing` is the schema default and the front-half flow generates review stills with it set."""
    brief = Brief.model_validate(_brief(scene={"refs": ["logo"]}, references=[ref]))
    warns = "not supplied: blocks paid video for scenes 0; review stills still generate"
    for paid_video, status, severity, probe in [((), "ok", "warning", warns), ([7], "ok", "warning", warns),
                                                ([0], "blocked", "error", "not supplied: blocks paid video for scenes 0")]:
        result = report(brief, tmp_path, paid_video)
        [row] = result["requirements"]
        assert (result["status"], row["severity"], row["required"], row["probe"]) == (status, severity, severity == "error", probe)
        assert "waiver_reason" in row["remedy"]
    assert format_report(report(brief, tmp_path)).startswith("coverage: ok (1 declared asset(s) checked, 1 warning(s))")
    [unused] = report(Brief.model_validate(_brief(references=[ref])), tmp_path, [0])["requirements"]
    assert (unused["severity"], unused["probe"]) == ("warning", "not supplied: no scene uses it")


def test_waiver_needs_a_reason_and_is_recorded(tmp_path):
    with pytest.raises(ValueError, match="waiver_reason"):
        Brief.model_validate(_brief(references=[_logo_ref(status="waived", paths=[])]))
    with pytest.raises(ValueError, match="waiver_reason"):
        Brief.model_validate(_brief(references=[_logo_ref(status="waived", paths=[], waiver_reason="  ")]))
    result = report(Brief.model_validate(_brief(scene={"refs": ["logo"]}, references=[_WAIVED])), tmp_path, [0])
    assert result["status"] == "ok"
    assert result["requirements"][0]["probe"] == "waived: client has no logo yet" and result["requirements"][0]["severity"] == "info"


def test_undeclared_brand_warns_without_blocking(tmp_path):
    result = report(Brief.model_validate(_brief(scene={"prompt": "The app logo on a phone"})), tmp_path)
    assert result["status"] == "ok"
    assert [(r["probe"], r["severity"], r["required"]) for r in result["requirements"]] == [("not declared", "warning", False)]


# ---------------------------------------------------------------- produce


@pytest.mark.parametrize("top", [
    {"references": [_logo_ref()]},
    {"brand": {"logo": "brand/logo.png"}},
])
def test_produce_never_calls_a_provider_while_a_declared_asset_is_missing(tmp_path, provider, capsys, top):
    brief = _write(tmp_path, _brief(**top))
    assert cli.main(_produce(tmp_path, "--brief", str(brief))) == 1
    assert provider == []
    out = capsys.readouterr()
    payload = json.loads(out.out)
    assert payload["status"] == "error" and payload["coverage"]["status"] == "blocked"
    assert [r["severity"] for r in payload["coverage"]["requirements"]] == ["error"]
    assert "no provider was called" in out.err and "Fix:" in out.err


def test_produce_proceeds_when_declared_assets_are_valid(tmp_path, provider, capsys):
    _png(tmp_path / "brand/logo.png")
    brief = _write(tmp_path, _brief(references=[_logo_ref()], brand={"logo": "brand/logo.png"}))
    assert cli.main(_produce(tmp_path, "--brief", str(brief))) == 0
    assert provider == ["credits", "image"]
    assert "coverage" not in json.loads(capsys.readouterr().out)


def test_stills_only_warns_before_the_estimate_and_proceeds_with_a_missing_reference(tmp_path, provider, capsys):
    brief = _write(tmp_path, _brief(scene=_ANIMATED_WITH_LOGO, references=[_MISSING]))
    assert cli.main(_produce(tmp_path, "--brief", str(brief))) == 0
    assert provider == ["credits", "image"]
    out = capsys.readouterr()
    assert "coverage" not in json.loads(out.out)
    warning = out.err.find("WARNING logo logo (scenes 0): not supplied: blocks paid video for scenes 0; review stills still generate")
    assert 0 <= warning < out.err.find("pre-flight cost estimate")


def test_paid_video_for_a_scene_using_a_missing_reference_never_calls_a_provider(tmp_path, halted, capsys):
    brief = _write(tmp_path, _brief(scene=_ANIMATED_WITH_LOGO, references=[_MISSING]))
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--json"]) == 1
    assert halted == []
    out = capsys.readouterr()
    [row] = json.loads(out.out)["coverage"]["requirements"]
    assert (row["severity"], row["probe"]) == ("error", "not supplied: blocks paid video for scenes 0")
    assert "no provider was called" in out.err and "waiver_reason" in out.err


def test_paid_video_proceeds_once_the_reference_is_waived(tmp_path, halted, capsys):
    brief = _write(tmp_path, _brief(scene=_ANIMATED_WITH_LOGO, references=[_WAIVED]))
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--json"]) == 1
    assert halted == ["credits"]
    payload = json.loads(capsys.readouterr().out)
    assert "coverage" not in payload and "halted after the coverage gate" in payload["error"]


@needs_ffmpeg
def test_paid_video_proceeds_when_only_a_locked_scene_uses_the_missing_reference(tmp_path, halted, capsys):
    (tmp_path / "clips").mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=180x320:rate=24:duration=1",
                    "-pix_fmt", "yuv420p", str(tmp_path / "clips/a.mp4")], check=True)
    data = _brief(scene={"clip_path": "clips/a.mp4", "refs": ["logo"]}, references=[_MISSING])
    data["script"]["scenes"].append({"index": 1, "scene_type": "animation", "animate": True, "vo_text": "Three four.", "prompt": "Steam rising"})
    data["reference_decisions"] = [{**_NO_REF[0], "scenes": [0, 1]}]
    brief = _write(tmp_path, data)
    assert cli.main(["produce", "--folder", str(tmp_path), "--brief", str(brief), "--json"]) == 1
    assert halted == ["credits"]
    out = capsys.readouterr()
    assert "coverage" not in json.loads(out.out)
    assert "WARNING logo logo (scenes 0): not supplied: blocks paid video for scenes 0; review stills still generate" in out.err


@needs_ffmpeg
def test_produce_from_a_plan_rechecks_the_source_brief(tmp_path, provider):
    _tone(tmp_path / "song.mp3")
    _write(tmp_path, _music_video())
    assert cli.main(["plan", "--folder", str(tmp_path), "--stills-only"]) == 0
    (tmp_path / "song.mp3").unlink()
    assert cli.main(_produce(tmp_path, "--plan", str(tmp_path / "parallax/scratch/plan.yaml"))) == 1
    assert provider == []


def test_zero_cost_work_is_not_blocked(tmp_path, provider):
    """Planning and a recut of locked stills spend nothing, so a missing declared file does not stop them."""
    _png(tmp_path / "stills/a.png")
    brief = _write(tmp_path, _brief(scene={"still_path": "stills/a.png"}, references=[_logo_ref()]))
    assert cli.main(["plan", "--folder", str(tmp_path), "--stills-only"]) == 0
    assert cli.main(_produce(tmp_path, "--brief", str(brief))) == 0
    assert "image" not in provider


# ---------------------------------------------------------------- standalone generation


def test_standalone_generation_inside_a_project_is_gated(tmp_path, provider, capsys):
    project = tmp_path / "project"
    project.mkdir()
    _write(project, _brief(references=[_logo_ref()]))
    argv = ["image", "generate", "a mug", "--out", str(project / "parallax/assets/x.png")]
    assert cli.main(argv) == 1
    assert provider == []
    assert "no provider was called" in capsys.readouterr().err

    _png(project / "brand/logo.png")
    assert cli.main(argv) == 0
    assert provider == ["image"]


def test_video_animate_inside_a_project_is_gated_but_a_paid_job_still_resumes(tmp_path, provider, capsys):
    project = tmp_path / "project"
    (project / "parallax/assets").mkdir(parents=True)
    _write(project, _brief(references=[_logo_ref()]))
    out = project / "parallax/assets/clip.mp4"
    argv = ["video", "animate", "--prompt", "slow push in", "--out", str(out)]
    assert cli.main(argv) == 1
    assert provider == [] and not out.exists()
    assert "no provider was called" in capsys.readouterr().err

    # A job receipt means the provider already accepted (and billed) the call: recovering it is not refused.
    openrouter.write_job_receipt(Path(str(out) + ".job.json"), {"id": "gen-1", "polling_url": "https://openrouter.ai/api/v1/videos/gen-1", "model": "mid"}, out=out)
    assert cli.main(argv) == 0
    assert provider == ["resume"] and out.is_file()
    Path(str(out) + ".job.json").unlink()
    out.unlink()
    provider.clear()

    _png(project / "brand/logo.png")
    assert cli.main(argv) == 0
    assert provider == ["video"] and out.is_file()


def test_video_animate_refuses_while_any_scene_uses_a_missing_reference(tmp_path, provider, capsys):
    project = tmp_path / "project"
    (project / "parallax/assets").mkdir(parents=True)
    _write(project, _brief(scene={"refs": ["logo"]}, references=[_MISSING]))
    out = project / "parallax/assets/clip.mp4"
    animate = ["video", "animate", "--prompt", "slow push in", "--out", str(out)]
    assert cli.main(animate) == 1
    assert provider == [] and not out.exists()
    err = capsys.readouterr().err
    assert "not supplied: blocks paid video for scenes 0" in err and "does not know which scene it animates" in err

    # A still is not paid video: the same project only warns.
    assert cli.main(["image", "generate", "a mug", "--out", str(project / "parallax/assets/x.png")]) == 0
    assert provider == ["image"]
    assert "WARNING logo logo (scenes 0): not supplied" in capsys.readouterr().err

    for allowed in (_brief(scene={"refs": ["logo"]}, references=[_WAIVED]), _brief(references=[_MISSING])):
        provider.clear()
        _write(project, allowed)
        assert cli.main(animate) == 0
        assert provider == ["video"]


def test_standalone_generation_outside_a_project_says_coverage_was_not_checked(tmp_path, provider, capsys):
    assert cli.main(["image", "generate", "a mug", "--out", str(tmp_path / "x.png")]) == 0
    assert provider == ["image"]
    assert "Project coverage not checked" in capsys.readouterr().err


# ---------------------------------------------------------------- check


def test_check_lists_coverage_in_json_and_human_output(tmp_path, capsys):
    _write(tmp_path, _brief(references=[_logo_ref()]))
    cli.main(["check", "--folder", str(tmp_path), "--json"])
    coverage = json.loads(capsys.readouterr().out)["coverage"]
    assert coverage["status"] == "blocked"
    assert coverage["requirements"] == [{
        "id": "logo", "kind": "logo", "required": True, "scenes": [], "path": "brand/logo.png", "probe": "missing", "severity": "error",
        "remedy": "Supply the file and set status: supplied with paths on reference logo in brief.yaml, or set status: waived with a waiver_reason."}]
    cli.main(["check", "--folder", str(tmp_path)])
    human = capsys.readouterr().out
    assert "coverage: blocked" in human and "ERROR logo logo (scenes none): brand/logo.png: missing" in human


def test_check_says_what_a_missing_reference_will_stop(tmp_path, capsys):
    _write(tmp_path, _brief(scene={"refs": ["logo"]}, references=[_MISSING]))
    cli.main(["check", "--folder", str(tmp_path), "--json"])
    coverage = json.loads(capsys.readouterr().out)["coverage"]
    [row] = coverage["requirements"]
    assert coverage["status"] == "ok" and row["severity"] == "warning"
    assert row["probe"] == "not supplied: blocks paid video for scenes 0; review stills still generate"


def test_check_still_lists_coverage_when_a_provided_asset_is_missing(tmp_path, capsys):
    """Brief validation rejects a missing provided file; the coverage list must survive that."""
    _write(tmp_path, _brief(assets={"provided": [{"path": "refs/char.png", "kind": "character_ref"}]}))
    cli.main(["check", "--folder", str(tmp_path), "--json"])
    coverage = json.loads(capsys.readouterr().out)["coverage"]
    assert coverage["status"] == "blocked" and coverage["requirements"][0]["probe"] == "missing"
