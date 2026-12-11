"""`parallax analyze`: cut detection, the typed output file, and the paid --visual path."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from parallax import analysis
from parallax.cli import main
from parallax.ffmpeg_utils import detect_cuts

# Verbatim body of one real OpenRouter reply (google/gemini-3.1-flash-lite, recorded 2026-12-10).
RECORDED = Path(__file__).parent / "fixtures" / "openrouter_shot_describe_response.json"


def _clip(path: Path, *segments: tuple[str, float]) -> Path:
    """Hard-cut solid colors together at 30 fps: cut times are the running sum of the durations."""
    inputs: list[str] = []
    for color, seconds in segments:
        inputs += ["-f", "lavfi", "-i", f"color=c={color}:s=160x284:r=30:d={seconds}"]
    chain = "".join(f"[{i}:v]" for i in range(len(segments))) + f"concat=n={len(segments)}:v=1:a=0"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", chain,
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_detect_cuts_finds_known_cuts_and_merges_a_flash(tmp_path):
    # Two-frame white flash between red and blue, then a plain cut to green.
    clip = _clip(tmp_path / "flash.mp4", ("red", 1.0), ("white", 2 / 30), ("blue", 1.0), ("green", 0.5))
    raw = detect_cuts(clip, analysis.CUT_THRESHOLD)
    assert raw == pytest.approx([1.0, 1.0 + 2 / 30, 2.0 + 2 / 30], abs=0.02)
    merged = detect_cuts(clip, analysis.CUT_THRESHOLD, merge_within_s=analysis.CUT_MERGE_WITHIN_S)
    assert merged == pytest.approx([1.0, 2.0 + 2 / 30], abs=0.02)


def test_build_shots_assigns_each_word_to_the_shot_holding_its_midpoint():
    words = [{"word": "one", "start": 0.2, "end": 0.6}, {"word": "two", "start": 0.9, "end": 1.3},
             {"word": "three", "start": 1.4, "end": 1.9}, {"word": "late", "start": 2.9, "end": 3.4}]
    shots = analysis.build_shots(3.0, [1.0, 2.0], words)
    assert [(s.index, s.start_s, s.end_s, s.text) for s in shots] == [
        (1, 0.0, 1.0, "one"), (2, 1.0, 2.0, "two three"), (3, 2.0, 3.0, "late")]


def test_analyze_free_path_needs_no_key_and_writes_the_typed_file(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    clip = _clip(tmp_path / "ad.mp4", ("red", 1.2), ("blue", 0.6))
    assert main(["analyze", str(clip)]) == 0
    data = json.loads((tmp_path / "ad.analysis.json").read_text())
    result = analysis.Analysis.model_validate(data)
    assert (result.source.width, result.source.height, result.source.fps) == (160, 284, 30.0)
    assert result.source.duration_s == pytest.approx(1.8, abs=0.05) and len(result.source.sha256) == 64
    assert result.words == []  # no audio stream: nothing is said
    assert [(s.start_s, s.end_s) for s in result.shots] == [(0.0, pytest.approx(1.2, abs=0.02)), (pytest.approx(1.2, abs=0.02), result.source.duration_s)]
    assert all("visual" not in shot for shot in data["shots"])
    capsys.readouterr()
    assert main(["analyze", str(clip), "--visual"]) == 1
    assert "OPENROUTER_API_KEY is required" in capsys.readouterr().err
    assert main(["schema", "analysis"]) == 0
    assert "ShotVisual" in json.loads(capsys.readouterr().out)["$defs"]


def test_analyze_visual_replays_a_recorded_openrouter_reply(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PARALLAX_TEST_MODE", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    bodies: list[dict] = []

    def fake_post(url, *, headers, json, timeout):
        bodies.append(json)
        return httpx.Response(200, text=RECORDED.read_text(), request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    clip = _clip(tmp_path / "ad.mp4", ("red", 1.2), ("blue", 0.6))
    out = tmp_path / "out.json"
    assert main(["analyze", str(clip), "--visual", "--out", str(out)]) == 0

    assert "Estimated cost: ~$0.0020 (analyze --visual: 2 shots)" in capsys.readouterr().err
    result = analysis.Analysis.model_validate_json(out.read_text())
    assert [s.visual for s in result.shots] == [analysis.ShotVisual(
        description="A 3D animated woman with purple hair looks directly at the camera with a serious expression.",
        shot_size="close", imagery="3d_animation", on_screen_text="TURNED ON ME",
        has_person=True, has_brand=False)] * 2
    # A shot of 1 s or longer sends two frames, a shorter one sends its middle frame.
    frames = sorted(sum(part["type"] == "image_url" for part in body["messages"][0]["content"]) for body in bodies)
    assert frames == [1, 2]
    schema = bodies[0]["response_format"]["json_schema"]
    assert schema["strict"] is True and schema["schema"] == analysis.ShotVisual.model_json_schema()
    row = json.loads((tmp_path / "usage.ndjson").read_text())
    assert row["alias"] == "shot-describe" and row["cost_source"] == "billed"
    assert row["cost_usd"] == pytest.approx(2 * json.loads(RECORDED.read_text())["usage"]["cost"])
