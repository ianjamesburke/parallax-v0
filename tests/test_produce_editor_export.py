"""0.8.1: produce writes the editor XML package to parallax/output/vN/editor/ by default."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import typer.testing
import yaml

from parallax import cli
from parallax.editor_export import export_editor_package, validate_editor_package

from .test_editor_export import _make_color_mp4, _make_sine_audio, mock_project  # noqa: F401


@pytest.fixture()
def produce_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setenv("PARALLAX_TEST_MODE", "1")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    proj = tmp_path / "auto-proj"
    proj.mkdir()
    plan_path = proj / "plan.yaml"
    plan_path.write_text(yaml.safe_dump({
        "aspect": "9:16",
        "captions": "skip",
        "scenes": [
            {"index": 0, "shot_type": "broll", "vo_text": "Opening hook in test mode.", "prompt": "A bright room."},
            {"index": 1, "shot_type": "broll", "vo_text": "Closing call to action now.", "prompt": "Product close up."},
        ],
    }), encoding="utf-8")
    return proj, plan_path


def _run_cli(args: list[str]) -> typer.testing.Result:
    return typer.testing.CliRunner().invoke(cli.app, args)


def test_produce_writes_run_editor_package_by_default(produce_project: tuple[Path, Path]) -> None:
    from parallax.produce import run_plan

    proj, plan_path = produce_project
    res = run_plan(folder=proj, plan_path=plan_path)
    assert res.status == "ok" and res.final_video and res.final_video.is_file()
    editor = res.output_dir / "editor"
    assert res.editor_export is not None and res.editor_export["path"] == str(editor.resolve())
    for name in ("timeline.xml", "timeline.fcpxml", "README.txt", "handoff.json"):
        assert (editor / name).is_file(), name
    assert (editor / "assets").is_dir()
    assert validate_editor_package(editor) == []
    assert res.editor_export["files"]["timeline_xml"] == str(editor.resolve() / "timeline.xml")
    # voiceover_ad naming unchanged
    assert (editor / "assets" / Path(res.editor_export["files"]["main_audio"]).name).name.startswith("voiceover.")
    # the manual `export editor` default location is untouched
    assert not (proj / "editor-handoff").exists()
    # manifest carries no format for voiceover_ad plans; package says voiceover_ad
    assert json.loads((editor / "handoff.json").read_text())["format"] == "voiceover_ad"


def test_produce_cli_json_reports_editor_export(produce_project: tuple[Path, Path]) -> None:
    proj, plan_path = produce_project
    r = _run_cli(["produce", "--folder", str(proj), "--plan", str(plan_path), "--json"])
    assert r.exit_code == 0, r.output
    payload = json.loads(r.stdout)
    ee = payload["editor_export"]
    assert ee["path"].endswith("/parallax/output/v1/editor")
    assert Path(ee["files"]["timeline_xml"]).is_file()
    assert Path(payload["final_video"]).is_file()


def test_produce_cli_prints_editor_path(produce_project: tuple[Path, Path]) -> None:
    proj, plan_path = produce_project
    r = _run_cli(["produce", "--folder", str(proj), "--plan", str(plan_path)])
    assert r.exit_code == 0, r.output
    assert "editor package → " in r.stdout and "/parallax/output/v1/editor" in r.stdout


def test_no_editor_export_skips_package(produce_project: tuple[Path, Path]) -> None:
    proj, plan_path = produce_project
    r = _run_cli(["produce", "--folder", str(proj), "--plan", str(plan_path), "--no-editor-export", "--json"])
    assert r.exit_code == 0, r.output
    payload = json.loads(r.stdout)
    assert payload["editor_export"] is None
    assert Path(payload["final_video"]).is_file()
    assert not (Path(payload["output_dir"]) / "editor").exists()


def test_plan_key_editor_export_false_skips_package(produce_project: tuple[Path, Path]) -> None:
    from parallax.produce import run_plan

    proj, plan_path = produce_project
    data = yaml.safe_load(plan_path.read_text())
    data["editor_export"] = False
    plan_path.write_text(yaml.safe_dump(data))
    res = run_plan(folder=proj, plan_path=plan_path)
    assert res.status == "ok" and res.editor_export is None
    assert not (res.output_dir / "editor").exists()


def test_editor_export_failure_keeps_mp4_and_exits_zero(
    produce_project: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import parallax.editor_export as ee_mod

    def _boom(*_a, **_k):
        raise RuntimeError("synthetic export failure")

    monkeypatch.setattr(ee_mod, "export_editor_package", _boom)
    proj, plan_path = produce_project
    r = _run_cli(["produce", "--folder", str(proj), "--plan", str(plan_path), "--json"])
    assert r.exit_code == 0, r.output
    payload = json.loads(r.stdout)
    assert payload["status"] == "ok"
    assert Path(payload["final_video"]).is_file()
    assert payload["editor_export"]["path"] is None
    assert "synthetic export failure" in payload["editor_export"]["error"]
    assert "WARNING: editor XML export FAILED" in r.stderr

    r2 = _run_cli(["produce", "--folder", str(proj), "--plan", str(plan_path)])
    assert r2.exit_code == 0
    assert "WARNING: editor XML export FAILED" in r2.stderr


def _assert_song_package(out: Path, ext: str) -> None:
    assert (out / "assets" / f"song{ext}").is_file()
    assert not list((out / "assets").glob("voiceover.*"))
    seq = ET.parse(out / "timeline.xml").getroot().find("sequence")
    a1 = seq.find("media/audio/track/clipitem")
    assert a1.findtext("name") == "Song"
    assert a1.find("file").findtext("pathurl") == f"assets/song{ext}"
    assert a1.find("file").findtext("name") == f"song{ext}"
    froot = ET.parse(out / "timeline.fcpxml").getroot()
    asset = froot.find("resources/asset[@id='r_song']")
    assert asset is not None and asset.get("name") == "Song" and asset.get("src") == f"assets/song{ext}"
    clip = next(c for c in froot.iter("asset-clip") if c.get("ref") == "r_song")
    assert clip.get("name") == "Song" and clip.get("audioRole") == "music"
    assert "Track A1: Song" in (out / "README.txt").read_text()
    handoff = json.loads((out / "handoff.json").read_text())
    assert handoff["format"] == "music_video"
    assert handoff["main_audio"] == {"label": "Song", "path": f"assets/song{ext}"}
    assert validate_editor_package(out) == []


def test_music_video_manifest_names_song(mock_project: dict[str, Path]) -> None:  # noqa: F811
    m = yaml.safe_load(mock_project["manifest"].read_text())
    m["format"] = "music_video"
    mock_project["manifest"].write_text(yaml.safe_dump(m))
    summary = export_editor_package(mock_project["folder"])
    _assert_song_package(Path(summary["out_dir"]), ".wav")


def test_music_video_inferred_from_run_plan_yaml(mock_project: dict[str, Path]) -> None:  # noqa: F811
    # Manifests written before 0.8.1 carry no format; the run's plan.yaml says music_video.
    (mock_project["manifest"].parent / "plan.yaml").write_text(yaml.safe_dump({"format": "music_video"}))
    summary = export_editor_package(mock_project["folder"])
    _assert_song_package(Path(summary["out_dir"]), ".wav")


def test_voiceover_ad_naming_unchanged(mock_project: dict[str, Path]) -> None:  # noqa: F811
    out = Path(export_editor_package(mock_project["folder"])["out_dir"])
    assert (out / "assets" / "voiceover.wav").is_file()
    a1 = ET.parse(out / "timeline.xml").getroot().find("sequence/media/audio/track/clipitem")
    assert a1.findtext("name") == "voiceover.wav"
    assert ET.parse(out / "timeline.fcpxml").getroot().find("resources/asset[@id='r_voiceover']") is not None


def test_run_editor_dir_allowed_but_other_state_dirs_refused(mock_project: dict[str, Path]) -> None:  # noqa: F811
    folder = mock_project["folder"]
    out = folder / "parallax" / "output" / "v1" / "editor"
    summary = export_editor_package(folder, out, version=1)
    assert Path(summary["out_dir"]) == out.resolve()
    with pytest.raises(ValueError, match="parallax state directory"):
        export_editor_package(folder, folder / "parallax" / "output" / "v1" / "other")
    with pytest.raises(ValueError, match="parallax state directory"):
        export_editor_package(folder, folder / "parallax" / "assets" / "editor")


def test_music_video_produce_writes_format_into_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A music_video produce run (test mode, supplied song + footage) writes song.<ext> into vN/editor/."""
    from parallax.produce import run_plan

    monkeypatch.setenv("PARALLAX_TEST_MODE", "1")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    proj = tmp_path / "mv"
    proj.mkdir()
    _make_sine_audio(proj / "song.mp3", duration_s=4.0)
    _make_color_mp4(proj / "clips" / "a.mp4", duration_s=2.5, size="720x1280")
    _make_color_mp4(proj / "clips" / "b.mp4", duration_s=2.5, size="720x1280", color="red")
    (proj / "lyrics.json").write_text(json.dumps({"words": [
        {"word": "la", "start": 0.2, "end": 0.6}, {"word": "la", "start": 2.2, "end": 2.6}]}))
    plan_path = proj / "plan.yaml"
    plan_path.write_text(yaml.safe_dump({
        "format": "music_video",
        "aspect": "9:16",
        "audio_path": "song.mp3",
        "audio_supplied": True,
        "words_path": "lyrics.json",
        "voice_speed": 1.0,
        "captions": "skip",
        "scenes": [
            {"index": 0, "shot_type": "broll", "vo_text": "", "prompt": "", "clip_path": "clips/a.mp4",
             "duration_s": 2.0},
            {"index": 1, "shot_type": "broll", "vo_text": "", "prompt": "", "clip_path": "clips/b.mp4",
             "duration_s": 2.0},
        ],
    }), encoding="utf-8")
    res = run_plan(folder=proj, plan_path=plan_path)
    assert res.status == "ok", res.error
    assert yaml.safe_load((res.output_dir / "manifest.yaml").read_text())["format"] == "music_video"
    assert res.editor_export and not res.editor_export.get("error"), res.editor_export
    _assert_song_package(res.output_dir / "editor", ".mp3")
