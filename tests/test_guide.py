"""parallax guide: machine-readable workflow map that cannot drift from the CLI."""
from __future__ import annotations

import json

from parallax import cli


def test_guide_lists_only_commands_and_flags_that_exist():
    import typer
    from parallax.guide import build_guide

    group = typer.main.get_group(cli.app)
    guide = build_guide(group)
    ids = [s["id"] for s in guide["stages"]]
    assert ids[:4] == ["intake", "brief", "storyboard", "reference_gates"]
    assert all(s["next"] in ids or s["next"] is None for s in guide["stages"])
    for stage in guide["stages"]:
        for command in stage["commands"]:
            node = group
            for part in command["command"].split()[1:]:
                node = node.commands[part]
            real = {"/".join(p.opts) for p in node.params if p.param_type_name == "option"}
            assert {f["name"] for f in command["flags"] if f["name"].startswith("-")} <= real
            required = {f["name"] for f in command["flags"] if f["required"]}
            if command["command"] != "parallax reference resolve":
                assert required <= set(command.get("pass", [])), f"{command['command']} requires {required}"
            assert set(command.get("pass", [])) <= {f["name"] for f in command["flags"]}
    gate_stage = next(s for s in guide["stages"] if s["id"] == "reference_gates")
    assert "supplied reference" in gate_stage["human_decision"]["question"]
    assert any(s["spends_money"] for s in guide["stages"]) and not guide["stages"][2]["spends_money"]


def test_guide_command_prints_parsable_json(capsys):
    assert cli.main(["guide"]) == 0
    guide = json.loads(capsys.readouterr().out)
    storyboard = next(c for s in guide["stages"] for c in s["commands"] if c["command"] == "parallax storyboard")
    assert {"--folder"} <= {f["name"] for f in storyboard["flags"] if f["required"]}
    assert {"--brief", "--json"} <= {f["name"] for f in storyboard["flags"]}


def test_help_and_click_usage_errors_point_agents_to_guide(capsys):
    assert cli.main(["--help"]) == 0
    assert "Agents: start with `parallax guide`" in capsys.readouterr().out
    assert cli.main(["not-a-command"]) == 2
    assert "parallax guide single_shot" in capsys.readouterr().err
    assert cli.main(["guide", "--not-an-option"]) == 2
    assert "parallax guide single_shot" in capsys.readouterr().err


def test_guide_documents_brief_shape_and_gate_wiring():
    from parallax.brief import Brief
    from parallax.guide import build_guide
    import typer
    guide = build_guide(typer.main.get_group(cli.app))["brief"]
    Brief.model_validate(guide["example"])
    assert guide["scene_fields"]["shot_type"]["values"] == ["broll", "character", "screen"]
    assert guide["scene_fields"]["scene_type"]["values"] == ["still", "animation", "motion_graphic"]
    detection = guide["reference_gates"]["detection"]
    assert "image_refs" in detection["editorial-reference"]["rule"] and "prompt" in detection["product-reference"]["rule"]
    assert "product gate before the editorial gate" in guide["reference_gates"]["order"]
    assert "never approves" in guide["reference_gates"]["review_status"]


def test_every_top_level_command_has_one_line_help():
    import typer
    group = typer.main.get_group(cli.app)
    missing = [name for name, command in group.commands.items() if not (command.get_short_help_str() or "").strip()]
    assert missing == []


def _topic(capsys, name):
    assert cli.main(["guide", name]) == 0
    return json.loads(capsys.readouterr().out)


def test_guide_topic_prints_a_small_parsable_slice(capsys):
    from parallax.guide import topic_names
    assert cli.main(["guide"]) == 0
    full = json.loads(capsys.readouterr().out)
    listed = full["topics"]["stages"] + full["topics"]["reference"]
    assert listed == topic_names()
    for name in listed:
        assert cli.main(["guide", name]) == 0
        out = capsys.readouterr().out
        assert json.loads(out)["topic"] == name
        assert len(out) < 16_000, f"guide {name} is too large to read in one call"


def test_guide_unknown_topic_names_the_choices(capsys):
    assert cli.main(["guide", "nope"]) == 2
    err = capsys.readouterr().err
    assert "unknown guide topic 'nope'" in err and "produce_loop" in err


def test_guide_topics_chain_and_cross_references_resolve(capsys):
    from parallax.guide import topic_names
    names = set(topic_names())
    full_stages = {}
    for name in names:
        data = _topic(capsys, name)
        if "stage" in data:
            full_stages[name] = data["stage"]
        target = data.get("next") if "stage" not in data else data["stage"]["next"]
        assert target is None or target in names
        for ref in (data["stage"].get("see", []) if "stage" in data else data.get("see", [])):
            assert ref in names
    assert {"produce_loop", "asset_locking", "models", "cost", "motion_graphic", "voiceover_broll", "single_shot", "character_first", "cut"} <= names


def test_cut_guide_topic_documents_agent_workflow_and_mapping_format(capsys):
    topic = _topic(capsys, "cut")
    assert "agent_workflow" in topic
    assert topic["mapping_format"]["version"] == 1
    assert isinstance(topic["mapping_format"]["segments"], list)
    assert any("parallax cut" in cmd for cmd in topic["commands"])


def test_single_shot_guide_derives_end_frame_models_from_catalog(capsys):
    from parallax.models import VIDEO_MODELS
    topic = _topic(capsys, "single_shot")
    assert topic["animate"]["end_frame_models"] == sorted(s.alias for s in VIDEO_MODELS.values() if s.end_frame)


def test_guide_topics_only_name_real_commands(capsys):
    """Every `parallax <cmd> [sub]` mentioned in an operator topic exists in the CLI."""
    import re
    import typer
    from parallax.guide_topics import TOPICS

    group = typer.main.get_group(cli.app)
    text = json.dumps(TOPICS)
    for mention in set(re.findall(r"`?parallax ((?:[a-z][a-z-]*)(?: [a-z][a-z-]*)?)", text)):
        words = mention.split()
        node = group
        assert words[0] in node.commands, f"`parallax {mention}` is not a command"
        node = node.commands[words[0]]
        if len(words) > 1 and hasattr(node, "commands"):
            assert words[1] in node.commands or words[1] in {"latest", "list", "scene"}, f"`parallax {mention}`: unknown subcommand"


def test_guide_topics_only_name_real_plan_fields():
    from parallax.plan import Plan, PlanScene
    plan_fields = {"stills_only", "audio_path", "words_path", "vo_text_hashes", "voice_postprocess", "trim_pauses", "voice_speed",
                   "image_model", "video_model", "voice_model", "style", "style_hint", "caption_style", "fontsize", "words_per_chunk",
                   "caption_shift_s", "captions", "resolution"}
    scene_fields = {"still_path", "clip_path", "end_frame_path", "regenerate", "reference", "reference_images", "image_model",
                    "video_model", "voice_model", "duration_s", "start_offset_s", "scene_type", "motion_prompt"}
    assert plan_fields <= set(Plan.model_fields)
    assert scene_fields <= set(PlanScene.model_fields)


def test_guide_says_there_is_no_yes_flag_on_paid_commands():
    import typer
    group = typer.main.get_group(cli.app)
    for name in ("produce", "plan"):
        opts = {opt for p in group.commands[name].params for opt in p.opts}
        assert "-y" not in opts and "--yes" not in opts


def _dry_run_plan(monkeypatch, tmp_path, scenes):
    import yaml
    monkeypatch.setenv("PARALLAX_TEST_MODE", "1")
    monkeypatch.setenv("PARALLAX_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("PARALLAX_USAGE_LOG", str(tmp_path / "usage.ndjson"))
    folder = tmp_path / "project"
    folder.mkdir()
    plan_path = folder / "plan.yaml"
    plan_path.write_text(yaml.safe_dump({"captions": "skip", "scenes": scenes}))
    return folder, plan_path


def test_dry_run_writes_no_locks_into_the_plan_so_real_estimates_stay_honest(monkeypatch, tmp_path):
    """Pins `guide produce_loop.dry_run`: a test-mode run leaves plan.yaml untouched and the real estimate still counts the scenes."""
    from parallax.preflight import compute_preflight
    from parallax.produce import run_plan

    folder, plan_path = _dry_run_plan(monkeypatch, tmp_path, [
        {"index": 0, "shot_type": "broll", "vo_text": "A typed pipeline.", "prompt": "A still."},
        {"index": 1, "shot_type": "broll", "vo_text": "Second beat.", "prompt": "Another.", "animate": True, "motion_prompt": "slow"},
    ])
    before = plan_path.read_text()

    assert run_plan(folder=folder, plan_path=plan_path).status == "ok"

    assert plan_path.read_text() == before
    monkeypatch.delenv("PARALLAX_TEST_MODE")
    import yaml
    estimate = compute_preflight(yaml.safe_load(plan_path.read_text()), folder=folder, output_resolution="720x1280")
    assert not any(sc.locked for sc in estimate.scenes) and estimate.estimated_total_usd > 0


def test_produce_without_ffmpeg_fails_fast_naming_it_and_how_to_install(monkeypatch, tmp_path):
    from parallax.produce import run_plan

    folder, plan_path = _dry_run_plan(monkeypatch, tmp_path, [{"index": 0, "vo_text": "Hi.", "prompt": "A still."}])
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))

    result = run_plan(folder=folder, plan_path=plan_path)

    assert result.status == "error"
    assert "ffmpeg" in result.error and "brew install ffmpeg-full" in result.error and "apt install ffmpeg" in result.error


def test_motion_graphic_placeholder_command_in_the_guide_renders_a_usable_clip(tmp_path, capsys):
    """The documented testsrc2 placeholder command runs and writes the clip."""
    import shlex
    import shutil
    import subprocess

    import pytest
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    cmd = _topic(capsys, "motion_graphic")["clip_convention"]["placeholder"]
    clip_cmd = next(c for c in cmd.split("`") if c.startswith("ffmpeg") and "final.mp4" in c).replace("<name>", "g")
    (tmp_path / "graphics" / "g").mkdir(parents=True)
    subprocess.run(shlex.split(clip_cmd), cwd=tmp_path, check=True)
    assert (tmp_path / "graphics" / "g" / "final.mp4").stat().st_size > 0


def test_motion_graphic_guide_instructs_using_motion_styles_and_pil_templates(capsys):
    topic = _topic(capsys, "motion_graphic")
    renderer = topic["renderer"]
    workflow = " ".join(topic["workflow"])
    for text in (renderer, workflow):
        assert "parallax video motion --style" in text
        assert "flat-explainer" in text
        assert "neo-brutal" in text
        assert "glass-ui" in text
        assert "editorial-clinical" in text
        assert "kinetic-type" in text
        assert "app-screen" in text
        assert "end-card" in text
        assert "diagram" in text
        assert "text-overlay" in text
        assert "Remotion" not in text
        assert "remotion" not in text


def test_existing_clips_entry_point_is_on_first_screen_of_guide_and_help(capsys):
    assert cli.main(["guide"]) == 0
    raw = capsys.readouterr().out
    guide = json.loads(raw)
    # Step 0 (pick the format) comes first; the footage entry point follows immediately.
    assert list(guide)[:4] == ["guide_version", "cli_version", "step_0_pick_the_format", "start_here"]
    assert "parallax guide footage_job" in guide["start_here"]
    assert raw.index("start_here") < raw.index('"stages"')
    assert cli.main(["--help"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "parallax guide footage_job" in out
    assert out.index("parallax guide footage_job") < out.index("Agents: start with")


def test_existing_footage_topics_redirect_to_brief_workflow(capsys):
    for topic in ("intake", "voiceover_broll", "produce_loop", "voiceover"):
        payload = _topic(capsys, topic)
        view = payload.get("stage", payload)
        assert "parallax guide footage_job" in view["redirect"]



def test_footage_job_guide_pins_ordered_brief_workflow(capsys):
    assert cli.main(["guide"]) == 0
    workflow = json.loads(capsys.readouterr().out)
    start = workflow["start_here"]
    assert "parallax guide footage_job" in start
    assert "parallax cut" not in start

    topic = _topic(capsys, "footage_job")
    steps = " ".join(topic["steps"])
    positions = [next(i for i, step in enumerate(topic["steps"]) if command in step)
                 for command in ("brief.yaml", "Run parallax assets import", "Run parallax check", "Run parallax plan", "Run parallax produce")]
    assert positions == sorted(positions)
    assert "parallax cut" not in steps


def test_footage_help_routes_to_brief_workflow(capsys):
    for command in (["--help"], ["produce", "--help"], ["audio", "voiceover", "--help"]):
        assert cli.main(command) == 0
        help_text = " ".join(capsys.readouterr().out.split())
        assert "parallax guide footage_job" in help_text
        assert "brief → assets import → check → plan → produce" in help_text
        assert "use `parallax cut`" not in help_text
        assert "use parallax cut" not in help_text

def test_cut_guide_documents_cut_map_format_so_agents_need_not_read_source(capsys):
    assert cli.main(["guide", "cut"]) == 0
    topic = json.loads(capsys.readouterr().out)
    fmt = topic["cut_map_format"]
    assert set(fmt["segment_fields"]) == {"anchor", "clip", "in", "note"}
    assert "required" in fmt["segment_fields"]["anchor"] and "required" in fmt["segment_fields"]["clip"]
    assert "SCRIPT ORDER" in fmt["file"]
    # the documented example must be a map the real loader accepts
    import yaml
    example = yaml.safe_load(fmt["example"])
    assert example["version"] == 1 and all({"anchor", "clip"} <= set(s) for s in example["segments"])
    assert set().union(*(set(s) for s in example["segments"])) <= set(fmt["segment_fields"])
    assert "tts-gemini" in topic["voice_defaults"] and "Charon" in topic["voice_defaults"]
    assert "--vo-retries 0" in topic["voiceover_hygiene"]["verification"]
    assert "--no-vo-verify" in topic["voiceover_hygiene"]["verification"]
    assert "--no-strict-vo" in topic["voiceover_hygiene"]["verification"]


def test_footage_guide_and_readme_allow_unused_clips(capsys):
    from pathlib import Path

    topic = _topic(capsys, "footage_job")
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    agents = readme.split("## For agents", 1)[1].split("## Start here", 1)[0]
    brief_step = next(line for line in agents.splitlines() if line.startswith("3. "))
    for text in (brief_step, topic["steps"][1]):
        normalized = text.replace("`", "")
        assert "picking the clips that fit the narration, in Scene_NN order" in normalized
        assert "Extra takes and options stay in the folder unused" in text
        assert "parallax check lists them" in normalized
        for old_rule in ("exactly one", "one scene per", "never drop", "never merge"):
            assert old_rule not in text.lower()
    assert "For duplicate takes of a scene the brief uses" in agents
    assert "preferred: true" in agents
    assert "exactly one preferred take" in topic["steps"][2]
    assert "a scene the brief uses" in topic["steps"][2]


def _assert_agent_delivery_defaults(text):
    text = text.replace('`', '')
    for required in (
        'Share ONLY the storyboard PDF as one attachment in chat',
        'Do not upload them anywhere unless asked',
        'Stop at storyboard approval, before any animated scene/video generation or other paid video spend',
        'Before the first review, make the stills with Parallax if OPENROUTER_API_KEY is set',
        'render the storyboard PDF with the stills',
        "After approval, generate animated scenes with the requester's tool (e.g. Google Flow)",
        'or with Parallax if a key is set',
        'parallax assets import --folder P --from MEDIA_DIR',
        'brief → check → plan → produce',
        'parallax guide footage_job',
        'your own Google Drive connection',
        'mirror the whole local Parallax project folder as-is, without restructuring it',
        "requester's named folder, or a new folder named after the concept",
        'Reply with the folder link and the final MP4 link',
        'parallax plan --folder P --stills-only',
        'parallax produce --folder P --plan P/parallax/scratch/plan.yaml --stills-only',
        'needs OPENROUTER_API_KEY and spends money; plan itself is local',
        'Without a key, generate stills with your own image tools before the first review',
        "import them as each scene's still_path",
        'Never stall asking for a key',
        'Scene_NN.jpg or Scene_NN.png',
        'parallax assets import --folder P --from STILLS_DIR',
        'does not set still_path',
        "Set each scene's still_path in P/brief.yaml",
        'still_path: parallax/assets/Scene_01.png',
        'actual filename from import-manifest.json',
        'Scene_NN_take02',
        'paths are relative to P',
    ):
        assert required in text
    for outdated in (
        'if new stills require generation',
        'generate stills with your own tools after approval',
        'before any paid or external media generation',
    ):
        assert outdated not in text


def test_start_map_pins_agent_delivery_defaults(capsys):
    assert cli.main(['guide']) == 0
    guide = json.loads(capsys.readouterr().out)
    _assert_agent_delivery_defaults(' '.join(guide['agent_defaults'].values()))


def test_front_half_pins_agent_delivery_defaults(capsys):
    topic = _topic(capsys, 'front_half')
    _assert_agent_delivery_defaults(' '.join(topic['agent_defaults'].values()))
    steps = topic['steps']
    positions = [next(i for i, step in enumerate(steps) if phrase in step) for phrase in (
        'Before the first review, make stills',
        'render the PDF with the stills',
        'After approval, generate animated scenes',
    )]
    assert positions == sorted(set(positions))
    assert 'After approval, generate stills' not in ' '.join(steps)


def test_footage_job_pins_agent_delivery_defaults(capsys):
    topic = _topic(capsys, 'footage_job')
    _assert_agent_delivery_defaults(' '.join(topic['agent_defaults'].values()))


def test_readme_pins_agent_delivery_defaults():
    from pathlib import Path

    readme = (Path(__file__).resolve().parents[1] / 'README.md').read_text()
    agents = readme.split('## For agents', 1)[1].split('## Start here', 1)[0]
    _assert_agent_delivery_defaults(agents)
    assert 'uv tool install --python 3.11 --force' in agents
    assert '/opt/hatch/bin/hatch_gws_cli drive +upload' in agents
    assert 'Watch the MP4' in agents

    assert agents.index('Before the first review, make the stills') < agents.index('render the storyboard PDF with the stills') < agents.index('Share ONLY the storyboard PDF') < agents.index('After approval, generate animated scenes')


def test_review_wording_removed_from_start_map_topics_and_readme(capsys):
    from pathlib import Path
    assert cli.main(['guide']) == 0
    text = capsys.readouterr().out
    guide = json.loads(text)
    assert 'share ONLY the storyboard PDF as one attachment' in guide['start_here']
    for content in (text, json.dumps(_topic(capsys, 'front_half')), (Path(__file__).resolve().parents[1] / 'README.md').read_text()):
        assert 'PDF and stills' not in content
        assert 'one attachment' in content
        assert 'short summary of open flags' in content
        assert 'Stills go inside the PDF' in content
        assert 'Do not post individual stills or scene images in chat unless the requester asks' in content
