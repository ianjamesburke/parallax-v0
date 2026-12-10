"""music_video format: inference, segmentation, brief rules, 1.0x song, no looping, pacing, guide."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from parallax.brief import Brief
from parallax.front_half import check_folder
from parallax.music_video import align_lyrics, infer_format, segment_project, segment_song
from parallax.pacing import review_full_pacing, suggested_scene_count

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def _tone(path: Path, seconds: float) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", str(path)], check=True)


def _clip(path: Path, seconds: float, color: str = "red") -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=180x320:rate=24:duration={seconds}",
                    "-pix_fmt", "yuv420p", str(path)], check=True)


def _lines(n: int, line_s: float = 3.0, gap: float = 0.4, start: float = 4.0, words_per_line: int = 6) -> list[dict]:
    lines, t = [], start
    for i in range(n):
        step = line_s / words_per_line
        words = [{"word": f"w{i}_{k}", "start": round(t + k * step, 3), "end": round(t + (k + 1) * step - 0.05, 3)} for k in range(words_per_line)]
        lines.append({"text": " ".join(w["word"] for w in words), "start": words[0]["start"], "end": words[-1]["end"], "words": words})
        t += line_s + gap
    return lines


def _mv_brief(**over) -> dict:
    data = {"goal": "mv", "format": "music_video", "song_path": "song.mp3", "script": {"scenes": [
        {"index": 0, "start_s": 0.0, "end_s": 2.5, "lyric": "la la"},
        {"index": 1, "start_s": 2.5, "end_s": 5.0},
    ]}}
    data.update(over)
    return data


# ---------------------------------------------------------------- format inference


def test_infer_song_without_script_is_music_video(tmp_path):
    (tmp_path / "song.mp3").write_bytes(b"x")
    info = infer_format(tmp_path)
    assert info == {"format": "music_video", "explicit": False, "reason": "song.mp3 supplied, no script"}


def test_infer_song_with_script_is_voiceover(tmp_path):
    (tmp_path / "music.mp3").write_bytes(b"x")
    (tmp_path / "script.txt").write_text("Narration.")
    assert infer_format(tmp_path)["format"] == "voiceover_ad"


def test_infer_default_and_explicit(tmp_path):
    assert infer_format(tmp_path) == {"format": "voiceover_ad", "explicit": False, "reason": "default: no song supplied"}
    (tmp_path / "song.mp3").write_bytes(b"x")
    (tmp_path / "brief.yaml").write_text(yaml.safe_dump({"goal": "g", "format": "voiceover_ad", "script": {"scenes": []}}))
    assert infer_format(tmp_path)["explicit"] is True and infer_format(tmp_path)["format"] == "voiceover_ad"


def test_infer_audio_path_without_vo_text(tmp_path):
    (tmp_path / "brief.yaml").write_text(yaml.safe_dump({"goal": "g", "audio_path": "track01.wav", "script": {"scenes": [{"index": 0, "prompt": "p"}]}}))
    assert infer_format(tmp_path)["format"] == "music_video"


def test_check_prints_format_and_warns_when_missing(tmp_path):
    (tmp_path / "song.mp3").write_bytes(b"x")
    result = check_folder(tmp_path)
    assert result["format"]["format"] == "music_video"
    assert any(f["id"] == "format_missing" and f["severity"] == "warning" for f in result["findings"])
    from typer.testing import CliRunner
    from parallax.cli import app
    out = CliRunner().invoke(app, ["check", "--folder", str(tmp_path)]).output
    assert out.splitlines()[0] == "format: music_video (inferred: song.mp3 supplied, no script) — set format: in brief.yaml to override"


# ---------------------------------------------------------------- brief rules


def test_music_video_brief_needs_no_vo_text():
    brief = Brief.model_validate(_mv_brief())
    assert brief.resolved_format == "music_video"
    assert [s.vo_text for s in brief.script.scenes] == ["", ""]
    assert brief.script.scenes[0].lyric == "la la"


def test_song_path_infers_music_video():
    data = _mv_brief(); data.pop("format")
    assert Brief.model_validate(data).resolved_format == "music_video"


def test_voiceover_brief_still_requires_vo_text():
    with pytest.raises(Exception, match="vo_text"):
        Brief.model_validate({"goal": "g", "script": {"scenes": [{"index": 0, "prompt": "p"}]}})


def test_music_video_rejects_gaps_and_narration():
    data = _mv_brief(); data["script"]["scenes"][1]["start_s"] = 3.0
    with pytest.raises(Exception, match="previous scene"):
        Brief.model_validate(data)
    data = _mv_brief(); data["script"]["scenes"][0]["vo_text"] = "spoken"
    with pytest.raises(Exception, match="lyric, not vo_text"):
        Brief.model_validate(data)
    with pytest.raises(Exception, match="song_path"):
        Brief.model_validate({**_mv_brief(), "song_path": None})


def test_start_s_rejected_for_voiceover():
    with pytest.raises(Exception, match="music_video scene fields"):
        Brief.model_validate({"goal": "g", "script": {"scenes": [{"index": 0, "vo_text": "a", "prompt": "p", "start_s": 0, "end_s": 1}]}})


# ---------------------------------------------------------------- plan: 1.0x, clip_in_s, push-in


def test_plan_skeleton_song_at_1x_with_clip_in_and_push_in():
    data = _mv_brief()
    data["script"]["scenes"][0].update(clip_path="clips/a.mp4", clip_in_s=2.7)
    data["script"]["scenes"][1]["still_path"] = "stills/a.jpg"
    plan = Brief.model_validate(data).to_plan_skeleton()
    assert plan["format"] == "music_video" and plan["voice_speed"] == 1.0 and plan["audio_path"] == "song.mp3"
    assert plan["animate_opening_s"] == 0.0
    s0, s1 = plan["scenes"]
    assert s0["clip_trim_start_s"] == 2.7 and s0["duration_s"] == 2.5 and "animate" not in s0
    assert s1["zoom_direction"] == "in" and 1.05 <= s1["zoom_amount"] <= 1.08 and "animate" not in s1


def test_voiceover_supplied_audio_keeps_1_15_default():
    plan = Brief.model_validate({"goal": "g", "audio_path": "vo.mp3", "script": {"scenes": [{"index": 0, "vo_text": "a", "prompt": "p"}]}}).to_plan_skeleton()
    assert plan["voice_speed"] == 1.15 and "format" not in plan


def test_planner_karaoke_captions_and_no_autowire(tmp_path):
    from parallax.planner import plan_from_brief
    (tmp_path / "song.mp3").write_bytes(b"x")
    (tmp_path / "parallax").mkdir()
    (tmp_path / "parallax/lyrics.json").write_text(json.dumps({"words": [], "lines": []}))
    (tmp_path / "stills").mkdir(); (tmp_path / "stills/a.jpg").write_bytes(b"x")
    data = _mv_brief(); data["script"]["scenes"][0]["scene_id"] = "Scene_01"; data["script"]["scenes"][0]["still_path"] = "stills/a.jpg"
    (tmp_path / "brief.yaml").write_text(yaml.safe_dump(data))
    assets = tmp_path / "parallax/assets"; assets.mkdir()
    (assets / "Scene_01.mp4").write_bytes(b"x")
    (assets / "import-manifest.json").write_text(json.dumps([{"scene_id": "Scene_01", "filename": "Scene_01.mp4", "preferred": False}]))
    plan = yaml.safe_load(plan_from_brief(tmp_path / "brief.yaml", tmp_path).plan_path.read_text())
    assert plan["caption_style"] == "lyric" and plan["words_path"] == "parallax/lyrics.json"
    assert "clip_path" not in plan["scenes"][0] and "captions" not in plan
    plan = yaml.safe_load(plan_from_brief(tmp_path / "brief.yaml", tmp_path, captions=False).plan_path.read_text())
    assert plan["captions"] == "skip"


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg required")
def test_stage_voiceover_music_video_does_not_speed_up(tmp_path, monkeypatch):
    from parallax.stages import PipelineState, stage_voiceover
    _tone(tmp_path / "song.mp3", 3.0)
    (tmp_path / "lyrics.json").write_text(json.dumps({"words": [{"word": "la", "start": 0.5, "end": 1.0}], "lines": []}))
    monkeypatch.setattr("parallax.audio.speedup", lambda *a, **k: pytest.fail("song must not be sped up"))
    plan = {"format": "music_video", "audio_path": "song.mp3", "audio_supplied": True, "voice_speed": 1.15, "words_path": "lyrics.json", "scenes": [{"index": 0}]}
    state = PipelineState(audio_dir=str(tmp_path / "audio"))
    stage_voiceover(plan, SimpleNamespace(folder=tmp_path, events=lambda *a: None), state)
    assert state.audio_path == str(tmp_path / "song.mp3")
    assert state.vo_result["words"] == [{"word": "la", "start": 0.5, "end": 1.0}]
    assert abs(state.vo_result["total_duration_s"] - 3.0) < 0.1


# ---------------------------------------------------------------- segmentation


def test_segment_bounds_and_coverage():
    lines = _lines(20, line_s=6.5)  # long lines must split
    duration = lines[-1]["end"] + 7.0  # outro
    scenes = segment_song(lines, duration)
    durations = [s["end_s"] - s["start_s"] for s in scenes]
    assert scenes[0]["start_s"] == 0.0 and abs(scenes[-1]["end_s"] - duration) < 1e-6
    assert all(abs(a["end_s"] - b["start_s"]) < 1e-9 for a, b in zip(scenes, scenes[1:]))
    assert min(durations) >= 1.2 - 1e-6 and max(durations) <= 4.5 + 1e-6
    assert scenes[0]["lyric"] is None and scenes[-1]["lyric"] is None  # intro and outro are instrumental scenes
    assert abs(len(scenes) - suggested_scene_count(duration)) <= 0.25 * suggested_scene_count(duration)


def test_segment_merges_short_and_cuts_on_words():
    lines = _lines(6, line_s=0.6, gap=0.1, start=0.2, words_per_line=2)
    scenes = segment_song(lines, 6.0)
    assert all(s["end_s"] - s["start_s"] >= 1.2 - 1e-6 for s in scenes)
    onsets = {w["start"] for l in lines for w in l["words"]}
    assert all(round(s["start_s"], 2) in {round(o, 2) for o in onsets} or s["start_s"] == 0.0 or s["lyric"] is None for s in scenes)


def test_align_lyrics_uses_supplied_text_and_transcript_timing():
    heard = [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, w in enumerate("my dad married katy last spring".split())]
    lines, ratio = align_lyrics(["My dad married Katie", "last spring, beautiful"], heard)
    assert [l["text"] for l in lines] == ["My dad married Katie", "last spring, beautiful"]
    assert lines[0]["words"][3]["word"] == "Katie" and lines[0]["words"][3]["start"] == 1.5  # misheard word keeps its timing
    assert lines[1]["words"][2]["start"] >= lines[1]["words"][1]["end"]  # unheard word interpolated after its neighbour
    assert 0.5 < ratio < 1.0


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg required")
def test_segment_project_writes_brief(tmp_path):
    _tone(tmp_path / "song.mp3", 30.0)
    (tmp_path / "parallax").mkdir()
    lines = _lines(6, line_s=3.0)
    (tmp_path / "parallax/lyrics.json").write_text(json.dumps({"duration_s": 30.0, "lines": lines, "words": [w for l in lines for w in l["words"]]}))
    result = segment_project(tmp_path)
    assert result["suggested_scene_count"] == 12 and result["brief"]
    brief = Brief.from_yaml(tmp_path / "brief.yaml")
    assert brief.resolved_format == "music_video" and brief.song_path == "song.mp3"
    assert brief.script.scenes[0].scene_id.startswith("Shot_")
    assert (tmp_path / "references").is_dir() and (tmp_path / "storyboard-package").is_dir()


# ---------------------------------------------------------------- pacing


def test_full_pacing_report():
    fast = [{"index": i, "start_s": i * 2.5, "end_s": (i + 1) * 2.5} for i in range(40)]
    r = review_full_pacing(fast)
    assert r["scene_count"] == 40 and r["median_s"] == 2.5 and abs(r["cuts_per_min"] - 23.4) < 0.1 and not r["warnings"]
    slow = [{"index": i, "start_s": i * 8.0, "end_s": (i + 1) * 8.0} for i in range(24)]
    codes = {(w["code"], w["severity"]) for w in review_full_pacing(slow)["warnings"]}
    assert ("pacing_too_slow", "error") in codes and ("too_few_scenes", "error") in codes and ("scene_too_long", "warning") in codes


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg required")
def test_check_music_video_errors_on_slow_cut_and_short_clip(tmp_path):
    for d in ("references", "storyboard-package", "clips"):
        (tmp_path / d).mkdir()
    _tone(tmp_path / "song.mp3", 48.0)
    _clip(tmp_path / "clips/a.mp4", 3.0)
    scenes = [{"index": i, "start_s": i * 8.0, "end_s": (i + 1) * 8.0, "prompt": "p", "clip_path": "clips/a.mp4"} for i in range(6)]
    scenes[0]["clip_in_s"] = 0.0
    (tmp_path / "brief.yaml").write_text(yaml.safe_dump({"goal": "g", "format": "music_video", "song_path": "song.mp3", "script": {"scenes": scenes}}))
    result = check_folder(tmp_path, "media")
    ids = {f["id"]: f["severity"] for f in result["findings"]}
    assert ids["pacing_too_slow"] == "error" and ids["too_few_scenes"] == "error" and ids["clip_short"] == "error"
    assert ids["repeated_source"] == "info" and "invisible_cut" not in ids and result["pacing"]["cuts_per_min"] == pytest.approx(6.25, abs=0.05)
    assert result["status"] == "invalid"


# ---------------------------------------------------------------- assembly: never loop


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg required")
def test_assembly_no_loop_holds_instead_of_pingpong(tmp_path, monkeypatch):
    from parallax import assembly
    _clip(tmp_path / "a.mp4", 2.0)
    calls = []
    real = assembly.run_ffmpeg
    def spy(cmd, *a, **k):
        calls.append(cmd)
        return real(cmd, *a, **k)
    monkeypatch.setattr(assembly, "run_ffmpeg", spy)
    scenes = [{"index": 0, "clip_path": str(tmp_path / "a.mp4"), "clip_trim_start_s": 1.0, "start_s": 0.0, "end_s": 1.5, "duration_s": 1.5, "no_loop": True}]
    out = assembly.ken_burns_assemble(json.dumps(scenes), None, str(tmp_path / "out.mp4"), resolution="180x320")
    flat = [" ".join(map(str, c)) for c in calls]
    assert not any("reverse" in c for c in flat) and not any("-stream_loop" in c for c in flat)
    assert any("-ss 1.0" in c for c in flat)  # clip_in_s in-point
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out], capture_output=True, text=True).stdout)
    assert abs(dur - 1.5) < 0.1


# ---------------------------------------------------------------- guide


def test_guide_step0_and_music_video_topic():
    from typer.main import get_group
    from parallax.cli import app
    from parallax.guide import build_guide
    full = build_guide(get_group(app))
    keys = list(full)
    assert keys[2] == "step_0_pick_the_format"
    step0 = full["step_0_pick_the_format"]
    assert set(step0["formats"]) == {"voiceover_ad", "music_video"} and "parallax guide music_video" in step0["formats"]["music_video"]["next"]
    topic = build_guide(get_group(app), "music_video")
    text = json.dumps(topic)
    for needle in ("parallax lyrics", "parallax segment", "clip_in_s", "ping-pong", "parallax check", "storyboard_prompt"):
        assert needle in text


def test_align_lyrics_spreads_a_line_the_transcript_missed():
    heard = [{"word": "clock", "start": 1.0, "end": 1.4}, {"word": "your", "start": 1.5, "end": 1.6},
             {"word": "cortisol", "start": 1.6, "end": 4.6}, {"word": "high", "start": 4.6, "end": 5.0}]
    lines, _ = align_lyrics(["clock", "and when you sleep wrong", "your cortisol high"], heard)
    missed = lines[1]
    assert missed["end"] - missed["start"] > 1.0
    assert lines[2]["start"] >= missed["end"]


def test_same_source_alternates_framing_and_check_warns_when_forced():
    data = _mv_brief()
    data["script"]["scenes"] = [{"index": i, "start_s": i * 2.0, "end_s": (i + 1) * 2.0, "clip_path": "clips/Scene_07.mp4", "clip_in_s": i * 2.0} for i in range(3)]
    data["script"]["scenes"].append({"index": 3, "start_s": 6.0, "end_s": 8.0, "still_path": "stills/Scene_07.jpg"})
    brief = Brief.model_validate(data)
    assert brief.music_video_framings() == ["wide", "punch_in", "wide", "punch_in"]
    plan = brief.to_plan_skeleton()
    assert [s.get("punch_in") for s in plan["scenes"]] == [None, 1.25, None, 1.25]
    data["script"]["scenes"][1]["framing"] = "wide"
    assert Brief.model_validate(data).music_video_framings()[:2] == ["wide", "wide"]


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg required")
def test_check_warns_invisible_cut(tmp_path):
    for d in ("references", "storyboard-package", "clips"):
        (tmp_path / d).mkdir()
    _tone(tmp_path / "song.mp3", 6.0)
    _clip(tmp_path / "clips/a.mp4", 8.0)
    scenes = [{"index": i, "start_s": i * 2.0, "end_s": (i + 1) * 2.0, "prompt": "p", "clip_path": "clips/a.mp4", "clip_in_s": i * 2.0, "framing": "wide"} for i in range(3)]
    (tmp_path / "brief.yaml").write_text(yaml.safe_dump({"goal": "g", "format": "music_video", "song_path": "song.mp3", "script": {"scenes": scenes}}))
    ids = {f["id"]: f["severity"] for f in check_folder(tmp_path, "media")["findings"]}
    assert ids["invisible_cut"] == "warning"


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg required")
def test_punch_in_clip_assembles(tmp_path):
    from parallax import assembly
    _clip(tmp_path / "a.mp4", 3.0)
    scenes = [{"index": 0, "clip_path": str(tmp_path / "a.mp4"), "start_s": 0.0, "end_s": 1.0, "duration_s": 1.0, "no_loop": True, "punch_in": 1.25}]
    out = assembly.ken_burns_assemble(json.dumps(scenes), None, str(tmp_path / "out.mp4"), resolution="180x320")
    assert Path(out).is_file()


def test_lyric_caption_style():
    from parallax.captions.chunker import chunk_words
    from parallax.captions.styles import resolve_caption_style
    style = resolve_caption_style("lyric")
    assert style["center_y"] == 0.60 and style["uppercase"] and style["highlight_color"]
    words = [{"word": w, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, w in enumerate("she never talks about dieting she eats dessert".split())]
    assert max(len(c["text"].split()) for c in chunk_words(words, "smart", style)) == 4


def test_lyric_captions_break_at_line_end():
    from parallax.captions.chunker import chunk_words
    from parallax.captions.styles import resolve_caption_style
    words = [{"word": w, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, w in enumerate("her whole life Meanwhile me gym".split())]
    words[2]["line_end"] = True
    texts = [c["text"] for c in chunk_words(words, "smart", resolve_caption_style("lyric"))]
    assert texts[0] == "her whole life" and not any("life Meanwhile" in t for t in texts)
