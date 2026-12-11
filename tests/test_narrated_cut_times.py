"""A voiceover_ad brief can declare cut times (start_s/end_s on every scene)."""
from __future__ import annotations

import logging
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from parallax import stages
from parallax.brief import Brief

# (vo_text, start_s, end_s); scene 1 has no words of its own.
SHOTS = [("Lions do not apologize", 0, 1.2), ("", 1.2, 2.0), ("for being hungry. Neither should you.", 2.0, 4.4), ("Start today.", 4.4, 6.5)]


def _brief(**over) -> dict:
    scenes = [{"index": i, "vo_text": vo, "prompt": f"shot {i}", "animate": False, "start_s": start, "end_s": end}
              for i, (vo, start, end) in enumerate(SHOTS)]
    return {"goal": "g", "format": "voiceover_ad", "script": {"scenes": scenes}, **over}


def _words(total: float, n: int = 12) -> list[dict]:
    spoken = " ".join(vo for vo, _, _ in SHOTS).split()
    assert len(spoken) == n
    step = total / n
    return [{"word": w, "start": round(i * step, 3), "end": round((i + 1) * step, 3)} for i, w in enumerate(spoken)]


def _align(total: float, logs: list | None = None, **plan_over):
    plan = {**Brief.model_validate(_brief()).to_plan_skeleton(), **plan_over}
    scenes = [stages.SceneRuntime(index=s["index"], shot_type="broll", vo_text=s["vo_text"], prompt=s["prompt"],
                                  still_path="", aspect="9:16", duration_s=s["duration_s"]) for s in plan["scenes"]]
    state = stages.PipelineState(scenes=scenes)
    state.vo_result = {"words": _words(total), "total_duration_s": total}
    sink = logs if logs is not None else []
    stages.stage_align(plan, SimpleNamespace(events=lambda kind, payload: sink.append(payload.get("msg", ""))), state)
    return state.aligned


def test_timed_brief_validates_and_untimed_stays_untimed():
    assert Brief.model_validate(_brief()).timed
    untimed = Brief.model_validate({"goal": "g", "script": {"scenes": [{"index": 0, "vo_text": "a", "prompt": "p"}]}})
    assert not untimed.timed
    assert "duration_s" not in untimed.to_plan_skeleton()["scenes"][0]


def test_partial_timing_names_the_scene_and_the_fix():
    data = _brief()
    del data["script"]["scenes"][2]["start_s"], data["script"]["scenes"][2]["end_s"]
    with pytest.raises(ValueError, match=r"Scene_03: needs both start_s and end_s.*every scene or on none"):
        Brief.model_validate(data)
    data = _brief()
    del data["script"]["scenes"][0]["end_s"]
    with pytest.raises(ValueError, match="Scene_01: needs both start_s and end_s"):
        Brief.model_validate(data)


def test_times_must_tile_from_zero():
    data = _brief(); data["script"]["scenes"][2]["start_s"] = 2.5
    with pytest.raises(ValueError, match=r"Scene_03: start_s 2.5 must equal the previous scene's end_s 2.0 \(scenes tile the video"):
        Brief.model_validate(data)
    data = _brief(); data["script"]["scenes"][0]["start_s"] = 0.5
    with pytest.raises(ValueError, match="Scene_01: start_s 0.5 must equal the previous scene's end_s 0.0"):
        Brief.model_validate(data)
    data = _brief(); data["script"]["scenes"][3]["end_s"] = 4.4
    with pytest.raises(ValueError, match="Scene_04: end_s 4.4 must be after start_s 4.4"):
        Brief.model_validate(data)


def test_plan_carries_the_times_as_durations(tmp_path):
    from parallax.planner import plan_from_brief
    (tmp_path / "brief.yaml").write_text(yaml.safe_dump(_brief()))
    result = plan_from_brief(tmp_path / "brief.yaml", folder=tmp_path)
    plan = yaml.safe_load(result.plan_path.read_text())
    assert [s["duration_s"] for s in plan["scenes"]] == [1.2, 0.8, 2.4, 2.1]
    assert plan["scenes"][1]["vo_text"] == ""
    assert "format" not in plan  # still a narrated plan: one synthesized voiceover


def test_cuts_land_on_declared_times_whatever_the_words_do(caplog):
    for total in (3.0, 6.5):  # fast and slow narration: same cuts
        with caplog.at_level(logging.WARNING, logger="parallax.assembly"):
            aligned = _align(total)
        assert [(s["start_s"], s["end_s"]) for s in aligned] == [(0.0, 1.2), (1.2, 2.0), (2.0, 4.4), (4.4, 6.5)]
    assert aligned[1]["vo_text"] == "" and aligned[1]["duration_s"] == 0.8
    assert "TTS audio ended early" not in caplog.text


def test_narration_longer_than_the_picture_stops_with_both_lengths_and_fixes():
    with pytest.raises(ValueError) as err:
        _align(8.0, voice_speed=1.1)
    message = str(err.value)
    assert "narration is 8.00s" in message and "last scene ends at 6.50s" in message
    assert "extend the last scenes" in message and "shorten the script" in message
    assert "voice_speed: 1.36 (now 1.1)" in message  # ceil(1.1 * 8.0 / 6.5, 2 places): 8.0 * 1.1 / 1.36 = 6.47s fits


def test_trailing_silence_past_the_last_cut_does_not_stop_the_run():
    # Speech ends at 6.3 s inside the 6.5 s picture; the file runs to 6.9 s of silence.
    plan = {**Brief.model_validate(_brief()).to_plan_skeleton()}
    scenes = [stages.SceneRuntime(index=s["index"], shot_type="broll", vo_text=s["vo_text"], prompt=s["prompt"],
                                  still_path="", aspect="9:16", duration_s=s["duration_s"]) for s in plan["scenes"]]
    state = stages.PipelineState(scenes=scenes)
    state.vo_result = {"words": _words(6.3), "total_duration_s": 6.9}
    stages.stage_align(plan, SimpleNamespace(events=lambda kind, payload: None), state)
    assert state.aligned[-1]["end_s"] == pytest.approx(6.5)


def test_narration_shorter_than_the_picture_holds_and_is_logged():
    logs: list[str] = []
    aligned = _align(5.0, logs)
    assert aligned[-1]["end_s"] == 6.5
    assert any("narration ends at 5.00s" in line and "6.50s" in line for line in logs)
    quiet: list[str] = []
    _align(6.52, quiet)  # within one frame: neither an error nor a note
    assert not any("narration" in line for line in quiet)


def test_validate_storyboard_and_check_show_declared_times(tmp_path):
    from parallax.front_half import check_folder
    from parallax.storyboard import review_storyboard
    from parallax.validate import validate_brief
    path = tmp_path / "brief.yaml"
    path.write_text(yaml.safe_dump(_brief()))
    result = validate_brief(path, tmp_path)
    assert result["valid"] and result["opening_pacing"]["timing_basis"] == "declared scene durations"
    review = review_storyboard(Brief.from_yaml(path), tmp_path, path)
    assert [(s["start_s"], s["end_s"]) for s in review["timeline"]] == [(0.0, 1.2), (1.2, 2.0), (2.0, 4.4), (4.4, 6.5)]
    check = check_folder(tmp_path)
    basis = next(f for f in check["findings"] if f["id"] == "timing_basis")
    assert check["timing"]["basis"] == "declared" and "6.50s" in basis["message"]


def test_rendered_cuts_match_the_brief_within_a_frame(monkeypatch, tmp_path):
    """Test-mode render, then measure the cuts on the file by frame difference."""
    from PIL import Image
    from parallax.planner import plan_from_brief
    from parallax.produce import run_plan
    monkeypatch.setenv("PARALLAX_TEST_MODE", "1")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    folder = tmp_path / "timed"
    folder.mkdir()
    data = _brief()
    for scene, colour in zip(data["script"]["scenes"], ("black", "white", "black", "white")):
        Image.new("RGB", (72, 128), colour).save(folder / f"{colour}.png")
        scene["still_path"] = f"{colour}.png"
    (folder / "brief.yaml").write_text(yaml.safe_dump(data))
    plan_path = plan_from_brief(folder / "brief.yaml", folder=folder, captions=False).plan_path
    result = run_plan(folder=folder, plan_path=plan_path)
    assert result.status == "ok", result.error
    video = next(folder.rglob("timed-v*.mp4"))
    out = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(video), "-vf",
                          "tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
                          "-an", "-f", "null", "-"], capture_output=True, text=True, check=True).stdout
    cuts, at = [], 0.0
    for line in out.splitlines():
        if "pts_time:" in line:
            at = float(line.split("pts_time:")[1])
        elif "YAVG=" in line and float(line.split("=")[1]) > 5:
            cuts.append(at)
    assert len(cuts) == 3 and all(abs(cut - want) <= 1 / 30 for cut, want in zip(cuts, (1.2, 2.0, 4.4))), cuts
    frames = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames",
                             "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True).stdout.strip()
    assert int(frames) == 195  # 6.5s at 30 fps: the picture holds past the 4s stub narration
