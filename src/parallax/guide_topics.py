"""Operator knowledge for `parallax guide <topic>`: plan/produce loop, locking, models, cost, motion graphics, voiceover.

Every fact here was checked against the code that enforces it (docs/skill-retirement.md lists
the sources). Authored as data so an agent reads fields, not prose walls.

"""
from __future__ import annotations

from .models import VIDEO_MODELS


def _end_frame_models() -> list[str]:
    """Read end-frame capability from the catalog; never duplicate aliases here."""
    return sorted(spec.alias for spec in VIDEO_MODELS.values() if spec.end_frame)

AGENT_DEFAULTS = {
    "review": "Share ONLY the storyboard PDF as one attachment in chat, with a short summary of open flags (references needed, ambiguous takes). Stills go inside the PDF. Do not post individual stills or scene images in chat unless the requester asks. Do not upload them anywhere unless asked. Stop at storyboard approval, before any animated scene/video generation or other paid video spend.",
    "stills": "Before the first review, make the stills with Parallax if OPENROUTER_API_KEY is set. Parallax still generation (`parallax plan --folder P --stills-only`, then `parallax produce --folder P --plan P/parallax/scratch/plan.yaml --stills-only`) needs OPENROUTER_API_KEY and spends money; plan itself is local. Without a key, generate stills with your own image tools before the first review and import them as each scene's still_path. Never stall asking for a key.",
    "stills_import": "Name images Scene_NN.jpg or Scene_NN.png and run `parallax assets import --folder P --from STILLS_DIR`. Import copies files to P/parallax/assets/ but does not set still_path. Set each scene's still_path in P/brief.yaml, e.g. still_path: parallax/assets/Scene_01.png. Use the actual filename from import-manifest.json (collisions become Scene_NN_take02 etc.); paths are relative to P. Before the first review, run `parallax storyboard --folder P --text-only --pdf` to render the storyboard PDF with the stills. For Parallax-generated stills, set each brief scene’s still_path to its generated file relative to P; no extra import copy is needed.",
    "after_approval": "After approval, generate animated scenes with the requester's tool (e.g. Google Flow), or with Parallax if a key is set. Name the clips Scene_NN.mp4 and bring them in with `parallax assets import --folder P --from MEDIA_DIR`; then update the brief and run brief → check → plan → produce via `parallax guide footage_job`, supplying voiceover for the zero-provider-cost footage flow.",
    "delivery": "After watching the final MP4, use your own Google Drive connection to mirror the whole local Parallax project folder as-is, without restructuring it. Use the requester's named folder, or a new folder named after the concept. Reply with the folder link and the final MP4 link. This final delivery does not upload review materials before approval.",
}

FORMAT_STEP = {
    "rule": "Resolve the format before anything else; do not author scenes, stills or clips until brief.yaml sets `format:`. `parallax check --folder P` prints the resolved format and why.",
    "formats": {
        "voiceover_ad": {"what": "Narrated ad: a script/voiceover drives the scenes; cuts land on spoken words, or on declared start_s/end_s (`parallax guide voiceover_broll`, cut_times).", "next": "parallax guide front_half (new concept) or parallax guide footage_job (supplied clips + voiceover)"},
        "music_video": {"what": "A supplied song (sung lyrics or instrumental) drives the cut: ~2.5s shots on the song clock, song untouched at 1.0x, lyric captions.", "next": "parallax guide music_video"},
    },
    "inference": "No `format:` in brief.yaml → music_video when a song is supplied (song.*/music.* in the folder, brief song_path, or an audio_path) and nothing needs narration (no script.txt, no scene vo_text); otherwise voiceover_ad. \"Here is the song, make the video\" is music_video. Write the format into brief.yaml explicitly.",
}

MUSIC_VIDEO = {
    "summary": "Cut a music video on the song: lyric-timed scenes of ~2.5s (1.2-4.5s, about 17-21 cuts/min), song untouched at 1.0x, lyric captions (2-4 words, white caps, purple highlight on the sung word, ~60% down). Zero provider cost when footage and stills are supplied.",
    "steps": [
        "Set format: music_video. Put the song at P/song.mp3, the correct lyrics (one sung line per line) at P/lyrics.txt if you have them, and character sheets under P/references/characters/.",
        "Run `parallax lyrics --folder P`. It times every sung word locally (no paid API) and writes P/parallax/lyrics.json. Proofread the printed lines: whisper mishears brand names and numbers. Without lyrics.txt, write the corrected text to lyrics.txt and re-run; timings are kept.",
        "Run `parallax segment --folder P` (default --target 2.5). It writes time-based scenes (scene_id, start_s, end_s, lyric) into brief.yaml and prints the suggested scene count (song seconds / 2.5). Edit timings only by moving a shared boundary: scenes must tile the song with no gaps.",
        "Storyboard: fill each scene's prompt with ONE concrete visual for its lyric phrase (see storyboard_prompt). Instrumental scenes (no lyric) carry mood, setting or reaction shots.",
        "Stills: make or import one still per new visual and set still_path (stills get a slow 6% push-in). Review with `parallax storyboard --folder P --text-only --pdf`.",
        "Animate: generate 8s clips from the approved stills (your tool or Parallax, paid). Reuse each 8s clip for 2-3 scenes at different in-points with clip_path + clip_in_s (e.g. 0, 2.7, 5.3). Footage is never looped or ping-ponged: clip_in_s + scene length must fit in the clip. Avoid the same clip on consecutive scenes.",
        "Run `parallax check --folder P --stage media` and fix every error (clip_short, song_coverage, too_few_scenes, pacing_too_slow, missing_media).",
        "Run `parallax plan --folder P`, then `parallax produce --folder P --plan P/parallax/scratch/plan.yaml --aspect 9:16`. With supplied media the estimate is $0.00. `parallax plan --no-captions` or brief captions: false turns lyric captions off.",
        "Watch the MP4: cuts on lyric lines, captions in sync, duration equals the song.",
        "Editor handoff: produce also writes P/parallax/output/vN/editor/ (timeline.xml, timeline.fcpxml, captions/captions.srt, assets/, README.txt). The song is the main audio track: assets/song.<ext>, clip named \"Song\". Skip with --no-editor-export.",
    ],
    "scene_fields": {"start_s/end_s": "Song-clock seconds from `parallax segment`; contiguous from 0 to the song end.", "lyric": "Sung text for review; captions come from lyrics.json.",
                     "clip_path + clip_in_s": "Source clip and in-point (seconds) for this shot.", "still_path": "Still with a slow push-in.", "framing": "wide | punch_in (1.25x crop). Unset: adjacent shots from the same source alternate automatically so the cut reads; check warns invisible_cut otherwise.", "vo_text": "Not used: music videos have no narration."},
    "storyboard_prompt": "For each scene write one frozen, concrete, literal-to-lyric image: who (recurring characters exactly as in the character sheets), where, doing what, shot size and angle. Keep story continuity across scenes. Vary shot size or angle on every cut (wide → close-up → over-the-shoulder → insert). Montage is fine. No ad structure: no hook/proof/CTA beats, no on-screen marketing copy beyond what the lyric says.",
    "pacing": "Target 2.5s shots; check warns over 4.5s and errors when the average exceeds 4s or there are fewer than 0.6 x the suggested scenes. A 192s song wants about 77 scenes.",
}

TOPICS: dict[str, dict] = {
    "music_video": MUSIC_VIDEO,
    "footage_job": {
        "agent_defaults": AGENT_DEFAULTS,
        "summary": "Produce supplied Scene_NN clips, a script and recorded voiceover at zero provider cost.",
        "steps": ["Create the project with references/, storyboard-package/, script.txt and vo.mp3.", "Write brief.yaml by picking the clips that fit the narration, in Scene_NN order, with audio_path: vo.mp3, generation_method: external, prompt and each selected clip’s share of the exact script in vo_text. Extra takes and options stay in the folder unused, and parallax check lists them.", "Run parallax assets import --folder P --from clips/; select exactly one preferred take for duplicates of a scene the brief uses in import-manifest.json.", "Run parallax check --folder P --stage media and fix every error.", "Run parallax plan --folder P.", "Run parallax produce --folder P --plan P/parallax/scratch/plan.yaml --aspect 9:16; ensure the estimate is $0.00.", "Watch the output MP4 to verify scene order, captions, audio and framing."],
    },
    "front_half": {
        "agent_defaults": AGENT_DEFAULTS,
        "summary": "Create stills inside a single storyboard PDF for the first review; approval gates animation and video generation. PDF rendering itself needs no provider calls.",
        "template": {"goal": "Describe the story", "references": [{"id": "wellybox_ui", "kind": "app_ui", "description": "WellyBox app UI", "status": "missing", "paths": []}], "script": {"scenes": [{"index": 0, "scene_id": "Scene_01", "vo_text": "Exact narration.", "prompt": "The WellyBox app receipt screen.", "generation_method": "external", "refs": ["wellybox_ui"]}]}},
        "reference_rule": "Only the advertised product's own logo, packaging, app UI or product photo counts. The character's own phone, inbox, laptop and other apps are generic; VO mentioning the brand does not put it on screen. Jim scrolling his own email inbox is generic (no ref); the WellyBox app receipt screen cites wellybox_ui (app_ui). Keep the list short: one entry per real asset, reused across scenes.",
        "steps": ["Create references/ and storyboard-package/ and author brief.yaml; copy the narration to script.txt if available.", "Declare a short project references list, one entry per real asset, and reuse its id in refs on each scene that shows it. Mark it missing until supplied with paths: review stills still generate, but paid video for a scene that uses it is refused until the reference is supplied or set to status: waived with a waiver_reason.", "Put shared art direction once in visual_style; keep each scene prompt specific to that scene.", "Run parallax check --folder PROJECT --json after authoring and resolve open gates.", "Before the first review, make stills following agent_defaults: use Parallax with OPENROUTER_API_KEY (paid), otherwise your own image tools. Import external stills and set each brief scene’s still_path.", "Run parallax storyboard --folder PROJECT --text-only --pdf --json to render the PDF with the stills. Share ONLY the storyboard PDF as one attachment in chat, with a short summary of open flags (references needed, ambiguous takes). Stills go inside the PDF. Do not post individual stills or scene images in chat unless the requester asks. Present it to the human for approval BEFORE any animated scene/video generation or other paid video spend. Stop at storyboard approval. Do not upload unless asked.", "After approval, generate animated scenes following agent_defaults; import Scene_NN media with parallax assets import --folder PROJECT --from MEDIA_DIR, then follow parallax guide footage_job.", "Run parallax check --folder PROJECT --stage media --json before handoff; duplicate takes require a decision."],
        "timing": "Estimated at 3 words/s times timing.speed (default 1.0); minimum usable footage is duration plus 1 second. Estimates are not measured audio.",
        "plan": "Plan is optional for text-only review.",
    },
    "brand": {
        "summary": "For any product or app ad, collect real brand assets before making shots.",
        "rules": ["First collect the official site, App Store lookup (`https://itunes.apple.com/lookup?id=<id>`) screenshotUrls/artworkUrl512, and an inline SVG logo where available; save each with its source URL.", "Use real app screens composited in local app-screen motion graphics—never AI-generate UI.", "Pass logo/screens as image refs only in shots that show the product, and finish on a brand CTA end card."],
        "brand_shape": {"name":"RISE","logo":"brand/logo.png","logo_on_dark":"brand/logo-white.png","app_screens":["brand/screen01.jpg"],"colors":["#721CFF"],"font":"Montserrat","cta":"Try RISE free","sources":["https://example.com"]},
        "commands": ["parallax video app-screen --screen brand/screen01.jpg --title 'Track the sleep you owe' --duration 4 --out app.mp4", "parallax video end-card --logo brand/logo-white.png --headline 'Become a morning person' --cta 'Try RISE free' --duration 3 --out end.mp4"],
        "next": "assemble",
    },
    "mock": {"summary":"Iterate structure, timing, and captions in PARALLAX_TEST_MODE=1, then rerun the same commands for real.", "next":"produce_loop"},
    "voiceover": {"redirect": "For supplied footage, follow `parallax guide footage_job`.", "summary":"Seed Audio requires a natural-language voice_prompt. Social default: A fast documentary narrator revealing a secret: fast-paced social-media-ad delivery, rapid with minimal pauses between lines, highly expressive animated storyteller building intrigue, deep, low, warm, slightly gravelly male voice, punchy emphasis on key words.", "next":"assemble"},
    "single_shot": {
        "summary": "One camera move, using separate frozen start and end frames when the view, scale, or subject changes.",
        "separate_stills": {
            "when": "Make separate start and end stills for any viewpoint, scale, or subject change: overhead to pillow-level macro, pushing into an object, or a reveal.",
            "commands": [
                "parallax image generate \"<one frozen start moment>\" --aspect 9:16 --out START.png",
                "parallax image generate \"<one frozen end moment>\" --aspect 9:16 --out END.png",
            ],
            "continuity": "Keep style and palette consistent. Use a character sheet as --ref only in stills where that character appears; drop a reference that carries the wrong material (for example papercraft when the shot needs a realistic human).",
        },
        "still_prompt_rule": "NEVER put a multi-step camera move in a still prompt: image models turn it into a comic/panel grid. Describe ONE frozen moment; put motion in the video prompt.",
        "animate": {
            "command": "parallax video animate --start START.png --end END.png --model <tier> --duration N --prompt \"<move>\" --out shot.mp4",
            "end_frame_models": _end_frame_models(),
            "default_note": "The default video model may not support end frames. With --end, Parallax fails before spending and names the supported models above.",
        },
        "video_prompt_layout": [
            "Named move.", "Start state.", "Continuous motion.", "Settled end state.", "Tone, lighting, texture."
        ],
        "clip_scope": "One move per clip. Give a complex move more duration or split it into two clips.",
        "audio": "Model-generated clip audio is stripped before assembly; do not depend on it.",
        "wait": "animate can block for minutes with no output. Do not kill or retry a paid call; rerun the same command to resume/reuse saved work.",
        "privacy_rejection": "If Seedance rejects an input image as a possible real person, hide faces or stylize it, or explicitly choose another model such as `--model kling` (pricier).",
        "next": "asset_locking",
    },
    "assemble": {
        "summary": "Zero-spend local finishing: concatenate clips/stills, voiceover, and safe captions without raw ffmpeg.",
        "commands": [
            "parallax video ken-burns --image still.png --duration 3 --move in --out clip.mp4",
            "parallax video text-overlay --in still.png --text '+20%' --preset count-up --y .50 --size 96 --color '#ffffff' --resolution 1080x1920 --duration 3 --out graphic.mp4",
            "parallax video assemble --shots shots.json --voice vo.wav --voice-offset 1 --words words.json --captions --caption-y .72 --report caption-boxes.json --resolution 1080x1920 --out final.mp4",
            "# --shots shots.json also accepts clip {\"path\": \"clip.mp4\", \"trim_start\": 1.5, \"duration\": 2.0, \"speed\": 1.25}",
            "parallax video captions --video final.mp4 --words words.json --report boxes.json --out captioned.mp4",
        ],
        "contract": "All commands use local ffmpeg only. text-overlay outputs a silent clip appropriate for scene_type: motion_graphic clip_path. Caption reports expose actual safe-area boxes. `video assemble` defaults to `--encode-preset drive-safe` (H.264 High@L4.0, yuv420p, CFR, -bf 2 -g 48, AAC-LC 48kHz stereo, +faststart, stripped encoder tags; pass `--encode-preset source` for legacy settings).",
        "social_ad_example": "9:16 social ad: shots.json starts with animated clips using trim_start and speed; after about 15 seconds use stills with move: pan-left/pan-right; insert the count-up graphic as a motion_graphic clip; then assemble at 1080x1920 with the delayed VO, --caption-y .72, and --report.",
    },
    "character_first": {
        "summary": "For a new character-driven ad, lock an approved character sheet before storyboarding or generating production shots.",
        "steps": [
            {"step": 1, "do": "Get the user's character and style description."},
            {"step": 2, "do": "Generate one 2x4 or 4x2 grid with eight clearly numbered, different character options.", "template": "An 8-panel 2x4 character design grid for <CHARACTER DESCRIPTION>, eight distinct <STYLE> designs. Print a clear number 1–8 inside each panel; no extra panels."},
            {"step": 3, "do": "User picks one number; do not choose for them."},
            {"step": 4, "do": "Crop the selection, then use it as --ref for a sheet.", "crop": "parallax image crop-grid options.png --rows 2 --cols 4 --pick N --out selected.png", "sheet_template": "Character sheet for the selected character: front, 3/4, side, back, a few action poses, scale reference, and color palette. Preserve the selected design, materials, and style."},
            {"step": 5, "do": "Lock the approved sheet as brief character_image, then storyboard (plan --stills-only / produce)."},
        ],
        "asset_locking": "Do not regenerate approved grid picks or character sheets. Keep and lock the approved assets; use the sheet as the character reference for applicable shots.",
        "next": "produce_loop",
    },
    "produce_loop": {
        "redirect": "For supplied footage, follow `parallax guide footage_job`.",
        "summary": "brief.yaml (human spec) -> `parallax plan` -> plan.yaml (engine spec) -> `parallax produce` -> <folder>/parallax/output/vN/.",
        "paths": {
            "folder": "--folder is the project root. Pass an absolute path; paths inside plan.yaml are relative to it.",
            "plan_from_brief": "<folder>/parallax/scratch/plan.yaml (override with `plan --out`). When assets are missing, `plan` writes <folder>/parallax/scratch/questions.yaml instead and exits 1.",
            "generated_assets": "<folder>/parallax/assets/scene_NN_still.png and scene_NN_animated.mp4 (reused by later runs; regenerated takes archive the prior version into <folder>/parallax/assets/versions/scene_NN_still_vK.png).",
            "run_output": "<folder>/parallax/output/vN/ (N increments each run): <project>-vN-<hash>.mp4, plan.yaml (snapshot of the plan that ran; do not edit), manifest.yaml, cost.json, run.log, audio/, editor/ (editor XML package, see `parallax guide export`).",
        },
        "flow": [
            {"step": "validate", "command": "parallax validate --folder F --brief B", "spends": False, "use": "Catches brief and plan errors before any spend; prints JSON with `errors` and `warnings`."},
            {"step": "plan", "command": "parallax plan --folder F --brief B", "spends": False, "use": "Writes plan.yaml. Inspect and edit it before producing (model picks, locks, caption settings)."},
            {"step": "dry_run", "command": "PARALLAX_TEST_MODE=1 parallax produce --folder F --plan P", "spends": False, "use": "Full pipeline on stub assets with no network; spends nothing."},
            {"step": "produce", "command": "parallax produce --folder F --plan P", "spends": True, "use": "Real run. Prints a pre-flight cost estimate first, then proceeds. Re-running regenerates only unlocked scenes."},
            {"step": "export", "command": "parallax export editor --folder F", "spends": False, "use": "Automatic: every produce run already writes the editor package to parallax/output/vN/editor/. Run this only to re-export (other --out, --music, --logo, an older --version); it writes <folder>/editor-handoff/ by default."},
        ],
        "one_shot": "`parallax produce --folder F --brief B` plans from the brief then produces in one command. Use the two-step form when the plan needs inspection or edits first.",
        "produce_flags": {
            "--scene N": "Render only scene N, not the full pipeline.",
            "--hq": "Use premium-tier models.",
            "--resolution WxH": "Writes `resolution` into the plan being run (also on `plan`).",
            "--stills-only": "Generate stills only (writes `stills_only: true` into the plan; also on `plan`); skips voiceover, animation, and assembly.",
            "--debug 1|2|3": "Burn a debug overlay on every scene (1 index, 2 +prompt, 3 +script and motion).",
            "--no-editor-export": "Skip the editor XML package produce writes to parallax/output/vN/editor/ by default (plan key `editor_export: false` does the same). If the export fails the MP4 is kept, a WARNING goes to stderr and produce still exits 0.",
            "--json": "Print the result as JSON on stdout (progress goes to stderr): status, run_id, output_dir, final_video, cost_usd, editor_export ({path, files, ...}; {path: null, error} if the export failed; null when skipped).",
        },
        "plan_settings": "Model, caption, headline, and transition settings live in plan.yaml, not brief.yaml. `parallax schema plan` lists every field with its default; unknown or renamed fields are rejected at load.",
        "prerequisites": {
            "ffmpeg": "`ffmpeg` and `ffprobe` must be on PATH for every produce run, including PARALLAX_TEST_MODE (produce fails fast otherwise). macOS: `brew install ffmpeg-full`; Debian/Ubuntu: `sudo apt install ffmpeg`. Captions and headlines need the drawtext filter; without it they fall back to a slower path.",
            "api_key": "OPENROUTER_API_KEY for real (paid) runs; test mode needs none.",
        },
        "dry_run": "PARALLAX_TEST_MODE=1 runs every stage on stub assets and writes nothing back into plan.yaml (no still_path, clip_path, audio locks), so it is safe on the real plan and the real cost estimate still counts those scenes as unlocked. Stub files land under <folder>/parallax/ and are overwritten, not reused, by a real run.",
        "resolution": "Output resolution comes from plan `resolution` (or `--resolution`). When unset it is the largest resolution among the scenes' existing clip_path files, else the aspect default (9:16 is 720x1280, 16:9 1920x1080, 1:1 1080x1080). Locking or adding a clip can therefore change it between runs: set `resolution` explicitly to pin it. Animation requests use a cheaper `animate_resolution` (9:16 default 480x854) that assembly scales up.",
        "stills_only": "Plan field `stills_only: true` (or `--stills-only` on `plan` and `produce`) runs only the stills stage: no audio, animation, or assembly. Use it to generate and approve stills first, including before `motion_graphic` clips are rendered.",
        "review_checkpoints": [
            "Storyboard: `parallax storyboard --json`, answer open gates, show storyboard-package/storyboard.html, collect feedback on scene breakdown and treatments.",
            "Stills: before the first storyboard review, generate stills (stills_only plan with a key, otherwise your own image tools), inspect them against the scene/reference map, and set brief still_path fields for the review PDF; lock the approved ones.",
            "Narrated draft and motion: with approved stills, produce a draft with captions skipped (`captions: skip`), check narration against vo_text, then a small animation pilot before extending to every shot.",
            "Final: inspect captions and every scene transition in the assembled video, decode the export. Mechanical checks are not human acceptance.",
        ],
        "checkpoints_note": "Conversational checkpoints, not an enforced CLI state machine. A simulated user response cannot authorize spend or advance a human gate.",
        "after_each_artifact": "Show the artifact to the human (open the image, audio, video, or storyboard.html) before declaring the stage done. A successful command is not evidence of style, character, or product fidelity.",
        "next": "asset_locking",
    },
    "asset_locking": {
        "summary": "Approved assets are locked in plan.yaml so a re-run regenerates only unlocked scenes. Unlocked scenes cost money.",
        "automatic": "`produce` writes each generated still (`still_path`) and animated clip (`clip_path`) back into the working plan.yaml (and `source_brief` brief.yaml when present, refreshing `storyboard-package/`) as it goes, so an interrupted or repeated run reuses them. It patches only that scene's field and keeps your other edits.",
        "scene_locks": {
            "still_path": "Reuse this image instead of generating one.",
            "clip_path": "Reuse this clip instead of animating. Required for scene_type: motion_graphic.",
            "end_frame_path": "Cleared together with the other scene locks by `regenerate`.",
            "reference": "true: use plan.character_image as the still reference.",
            "reference_images": "Explicit per-scene references; merged with applicable global references.",
        },
        "regenerate": "Set `regenerate: true` on a scene (in `brief.yaml` or `plan.yaml`): the next `produce` clears its still_path, clip_path, and end_frame_path locks and the flag itself, moves the previous still/clip into `<folder>/parallax/assets/versions/scene_NN_still_vK.png` (so prior takes are cleanly preserved), and generates a fresh take at `<folder>/parallax/assets/scene_NN_still.png`. Top-level audio locks are not cleared.",
        "audio_locks": {
            "where": "Top level of plan.yaml, not inside a scene: `audio_path` and `words_path`. `produce` writes them itself only when `voice_postprocess` runs; otherwise set them by hand after approving narration.",
            "effect": "Narration is reused, not synthesized. A brief audio_path sets plan `audio_supplied: true`, so voice_speed is applied once to a cached copy and word timings are adjusted. Without that flag, locked audio is used as-is and voice_speed is ignored. trim_pauses and voice_postprocess are ignored for locked audio (preflight warns).",
            "drift": "`vo_text_hashes` records each scene's vo_text when audio is first locked. Editing a scene's vo_text afterwards triggers a pre-flight warning; clear audio_path to regenerate.",
            "preparing": "Copy approved audio and word-timing files to run-local paths first, keep scene narration matched to the recording, and keep the reviewed voice speed and post-processing settings.",
        },
        "paths": "Locked paths resolve from the project folder (--folder).",
        "broll_reuse": "When creating a new concept variation or when the project folder supplies a reusable asset pool (e.g. `assets/reused/` or `reuse-index.json`), match reusable stills and clips by story state (problem vs. healthy/after, setting, character/product continuity), lock them on matching scenes in `brief.yaml` via `still_path` / `clip_path`, and generate only the newly needed coverage (e.g. new opening hook shots).",
        "rules": [
            "Never edit <folder>/parallax/output/vN/plan.yaml: it is a snapshot of the run. Edit the working plan.",
            "Lock approved assets before re-running.",
            "A brief scene can also carry still_path and clip_path; `parallax plan` carries them into plan.yaml.",
        ],
        "next": "models",
    },
    "models": {
        "summary": "Choose models from the installed catalog, never from memory: names, prices, and limits change.",
        "commands": {
            "parallax models list": "All aliases with price, aspect support, reference limits, and native resolution. `--kind image|video|tts` filters.",
            "parallax models show <alias>": "Full spec for one alias: model_id, cost, fallback, supported aspects, reference limit, inputs.",
        },
        "plan_fields": {
            "image_model": "Alias for stills (default mid).",
            "video_model": "Alias for animation (default draft).",
            "voice_model": "Alias for plan.yaml narration (default tts-gemini with Charon).",
            "per_scene": "A scene may override image_model, video_model, voice_model.",
        },
        "tiers": "`draft` / `mid` / `premium` exist per kind; `--hq` on produce selects the premium tier. Named aliases (e.g. grok-image, veo-lite, tts-gemini) come from the catalog.",
        "choose_by": ["the approved references (the model's max reference count and supported inputs)", "output aspect and resolution", "shot duration", "the agreed budget"],
            "tts": "Plan narration defaults to `tts-gemini` / `Charon`. `tts-gemini` uses the dedicated `/audio/speech` endpoint (voices: Kore, Fenrir, Aoede, Sulafat, etc.), reads long multi-scene scripts verbatim without chat-model abridgement, and passes inline [emotional] tags (e.g. `[dramatically] Hello.`) to the model. `tts-mini` (OpenAI chat_audio, voices: nova, alloy, shimmer, etc.) strips tags and is best for short scripts; select `voice_model: tts-mini` with its matching voice when needed.",
        "style_fields": "Plan `style` and `style_hint` steer voice synthesis only, not still generation. Put shared visual direction in brief visual_style and keep each scene prompt specific to its shot.",
        "next": "cost",
    },
    "cost": {
        "summary": "Paid commands print their estimated cost first and then proceed. There is no approval step: watch the printed estimate. The OpenRouter key limit is your own backstop. Catalog prices are estimates.",
        "estimate_before_spending": [
            "`parallax models list` for per-image, per-second, and per-1k-character prices.",
            "`parallax produce` prints a pre-flight cost table before paid work; locked scenes cost nothing. `image generate`, `image analyze`, `video animate`, `audio voiceover`, `analyze --visual`, and `ingest --visual` print `Estimated cost: ...` to stderr before the provider call.",
            "`parallax ingest <path> --estimate` reports clip duration and cost without transcribing; add `--visual` to include the per-shot vision estimate.",
        ],
        "track_actuals": {
            "parallax usage": "Recorded generation spend by model and session.",
            "parallax credits": "OpenRouter credit balance.",
            "parallax log latest | parallax log list": "Run summary / all runs. <folder>/parallax/output/vN/cost.json holds each run's cost.",
        },
        "budget_rule": "Count billed calls, including failed and retried ones, against the agreed cap. Estimates are not receipts.",
        "approval": "There is no approval step, budget file, or `--yes`. Show the user the printed estimate; they can stop the run.",
        "dry_run": "PARALLAX_TEST_MODE=1 stubs every provider call: no network, no spend, and nothing is written into plan.yaml.",
        "next": "produce",
    },
    "motion_graphic": {
        "summary": "scene_type: motion_graphic renders a styled HTML/SVG + GSAP clip (`parallax video motion --style ...` or `motion_style` on the scene) or a zero-spend local PIL template (`app-screen`, `end-card`, `diagram`, `text-overlay`) into `clip_path`.",
        "styles": ["flat-explainer", "neo-brutal", "glass-ui", "editorial-clinical", "kinetic-type"],
        "commands": [
            "parallax video motion --list-styles",
            "parallax video motion --style flat-explainer --brand brand.yaml --text 'Stop phone scams before they reach you' --duration 4 --out scene.mp4",
            "parallax video motion --from-html scene.html --words words.json --duration 4 --out scene.mp4",
            "parallax video app-screen --screen shot.jpg --callout '6.3 HRS SLEEP DEBT' --highlight .1,.2,.5,.2 --duration 4 --out app.mp4",
            "parallax video diagram --preset clock-window --duration 3 --out clock.mp4",
            "parallax video end-card --logo logo.png --duration 3 --out end.mp4",
            "parallax video text-overlay --bg-color '#14102A' --text 'SLEEP DEBT' --duration 2 --out type.mp4",
        ],
        "brand_note": "For product shots use actual screenshots, never generated UI; complete the sequence with a branded CTA end card.",
        "local_primitives": {
            "motion": "`parallax video motion --style <flat-explainer|neo-brutal|glass-ui|editorial-clinical|kinetic-type> [--brand brand.yaml] --text '<copy>' [--words words.json] --duration S --out c.mp4` (and `--from-spec c.spec.json` or `--from-html c.html` to re-render/re-time with zero LLM calls).",
            "app_screen": "`parallax video app-screen --screen shot.png --full-bleed --highlight x,y,w,h --callout TEXT [--callout-y 0.6] --duration S --out c.mp4`. Titles and any opening text are fully visible on frame 0 by default; `--title-fade-in S` is an explicit override. --full-bleed for App Store screenshots that already include a device frame + headline (fills 9:16, push-in, glowing highlight, pop callout; pixels as-is). Without it the screenshot sits in a drawn phone frame. Crop marketing text off the bottom first if captions would sit on it.",
            "diagram": "`parallax video diagram --preset clock-window --label .. --sub ..` | `--preset meter --value 6.3 --max 10 --unit \" HRS\" --label ..` | `--preset curve --label .. --peak PEAK --dip DIP`. Brand colors via --colors hex,hex,...",
            "end_card": "`parallax video end-card --logo wordmark.png --icon icon.png --headline .. --cta .. --sub .. --duration 3`: icon pop, wordmark, headline slide-up, pulsing CTA pill.",
            "kinetic_text": "`parallax video text-overlay --bg-color '#14102A' --text .. --preset pop|count-up|slide-up|typewriter --duration S --out c.mp4` (or --in still/clip).",
            "layout": "Graphics stay above y=0.70 of the frame, so captions at `--caption-y 0.78` never collide. For 1080x1920 social ads use `--caption-style clean --caption-size 78 --words-per-chunk 3` (55 px single words read small).",
        },
        "contract": {
            "brief_scene": "scene_type: motion_graphic plus clip_path (a rendered MP4 under the project folder) or motion_style / html_path (rendered automatically after VO alignment). Optional still_path for the poster. `prompt` and `motion_prompt` describe the graphic for review.",
            "storyboard": "A scene with no existing clip file is storyboarded with advisory `motion_graphic_clip_missing`, and `produce` stays blocked (`blocked_by`) until the clip exists (unless `motion_style` or `html_path` is set).",
            "plan_and_produce": "`parallax plan` (without `--stills-only`) and full `plan.yaml` loading require either `clip_path` or `motion_style` / `html_path` on a motion_graphic scene; `produce` renders `motion_style` scenes after alignment and writes `html_path` + `clip_path` back into `plan.yaml`. `--stills-only` allows planning and generating non-graphic stills before motion_graphic clips exist.",
            "reference_gate": "motion_graphic scenes are excluded from the editorial reference gate.",
            "animate": "scene_type implies `animate`; setting it inconsistently (a motion_graphic with animate: true) is a validation error.",
        },
        "example_scene": {
            "index": 3, "shot_type": "screen", "scene_type": "motion_graphic",
            "motion_style": "flat-explainer",
            "vo_text": "On day 14, I finally felt like I had control.",
            "prompt": "The approved illustrated timeline and day-14 milestone.",
            "motion_prompt": "The marker reaches day 14 on the spoken cue.",
            "still_path": "graphics/day-14/poster.png", "clip_path": "graphics/day-14/final.mp4",
        },
        "clip_convention": {
            "clip": "Any MP4 under the project folder, set as the scene's `clip_path`. Assembly normalizes it to the output resolution at 30 fps and loops or trims it to the scene's duration, so render at the output dimensions, 30 fps, with the measured scene length to avoid looping.",
            "poster": "Optional still (PNG) set as `still_path` for layout review; not used for assembly.",
            "location": "Conventionally graphics/<name>/final.mp4 and graphics/<name>/poster.png, kept with the source composition.",
            "placeholder": "To test the pipeline before the real graphic exists (no drawtext filter needed): `ffmpeg -f lavfi -i testsrc2=size=1080x1920:rate=30:duration=2 -c:v libx264 -pix_fmt yuv420p -an graphics/<name>/final.mp4` and `ffmpeg -f lavfi -i testsrc2=size=1080x1920 -frames:v 1 graphics/<name>/poster.png`. Replace it with the approved render before a real run.",
        },
        "output_contract": [
            "Poster image for layout review.",
            "Silent MP4 at the project's output dimensions and frame rate, with the measured scene duration.",
            "Source composition and cue data kept in the project (conventionally graphics/) so a narration revision can be re-rendered.",
            "Playback and sampled frames at native resolution: first frame, the first few tenths of a second, each cue, the end.",
        ],
        "workflow": [
            "Before rendering, fix the narration, exact on-screen text, visual hierarchy, aspect, resolution, and frame rate.",
            "When generating or authoring `scene_type: motion_graphic` layout posters (`still_path`) or animated clips (`clip_path`), use `parallax video motion --style <style>` (styles: `flat-explainer`, `neo-brutal`, `glass-ui`, `editorial-clinical`, `kinetic-type`) or the existing PIL templates (`parallax video app-screen`, `parallax video end-card`, `parallax video diagram`, `parallax video text-overlay`), adapting the visual style to the project's supplied references and brand palette.",
            "Review a layout poster first. A silent timing sketch may use estimated duration; label it a preview.",
            "After narration approval, render with measured scene boundaries (`parallax storyboard --timing <folder>/parallax/output/vN/manifest.yaml`, which carries index, start_s, end_s per scene) and scene-relative cue times; keep estimated durations out of duration_s locks.",
            "Set clip_path (or motion_style) in the brief, run `parallax storyboard` again, then plan and validate.",
            "If narration or scene boundaries change, re-render cue-driven graphics with `parallax video motion --from-html` and keep the approved audio unchanged for a visual timing revision.",
        ],
        "design_rules": [
            "Use a motion graphic for an exact diagram, timeline, interface schematic, comparison, or typography beat; not as a fallback for every line of narration (advisories motion_graphic_share above 40% of scenes, motion_graphic_run for 3+ consecutive).",
            "Label a schematic app screen as a concept, not a product screenshot.",
            "Start motion at the beginning of the shot: give elements an early entrance instead of a static card until a spoken cue; keep the meaningful change synchronized to the narration.",
            "For vertical 9:16, keep essential labels clear of the bottom third and top platform chrome; reserve the caption band before composing, and check the largest zoom state with captions overlaid.",
            "Use bounded text layout and inspect rendered frames; fix the template, not one overflowing card.",
            "Do not independently infer a second timing map: reuse the assembler's scene boundaries and word cues.",
        ],
        "renderer": "Use `parallax video motion --style <style>` (styles: `flat-explainer`, `neo-brutal`, `glass-ui`, `editorial-clinical`, `kinetic-type`) or the existing PIL templates (`parallax video app-screen`, `parallax video end-card`, `parallax video diagram`, `parallax video text-overlay`) when generating or authoring `scene_type: motion_graphic` layout posters (`still_path`) or animated clips (`clip_path`), adapting the visual style to the project's supplied references and brand palette. Any local renderer that satisfies the output contract works; renderer choice does not dictate aesthetic. If a repeated operation needs engine access, report the missing CLI operation instead of adding a project-specific helper.",
        "next": "voiceover_broll",
    },
    "voiceover_broll": {
        "redirect": "For supplied footage, follow `parallax guide footage_job`.",
        "summary": "Voiceover-led social video: the narrator tells the story, visuals demonstrate it. Characters take part in scenes; they do not present to the viewer.",
        "mode": "A first-person voiceover does not imply a talking avatar. Choose on-screen presenter delivery only when requested.",
        "scene_rules": [
            "One readable visual beat per scene: one concrete action, an object or environment to interact with, a visual change that supports the spoken beat.",
            "Reject passive front-facing poses as filler ('smiling at camera', 'looking confident'). Translate abstract benefits into visible actions.",
            "Vary shot size and viewpoint; avoid consecutive interchangeable portraits. A camera zoom alone does not supply an action.",
            "Carry the action into both the still prompt and motion_prompt; the still must be a credible starting pose.",
            "Keep mouths at rest during animation unless the scene calls for speech; voiceover does not authorize lip sync. Inspect footage for unintended talking.",
            "Use one sufficient reference per still by default. Use a prior scene frame only for a deliberate same-setting continuity link, and name it in the storyboard.",
            "Animate from the accepted scene still; add reference inputs only when the model and a concrete continuity need justify them.",
            "When narration names an app or product, consider showing it (screen inset, over-the-shoulder, split composition). Preserve official screen content; label illustrative UI as a concept.",
            "Do not send a compound direction (diptych, split screen, before/after, 'does X then Y') to one still: it raises advisory `compound_direction`. Split it into beats or make it an approved motion_graphic.",
            "Preserve the supplied narration wording unless the user asks for a rewrite.",
        ],
        "opening_review": {
            "advisories": "Opening pacing advisories (kinds opening_long_hold, opening_few_cuts, opening_delayed_first_word) appear in `storyboard --json` `advisories` and `validate` warnings. A shot over 3s, or fewer than 3 cuts in the first 6s, needs a deliberate exception or a revised breakdown.",
            "after_narration": "`parallax storyboard --timing <aligned manifest>` replaces reading estimates with measured scene lengths for the pacing advisories.",
            "judgement": "More cuts alone do not prove excitement. Compare the first twelve seconds in storyboard.html; split narration at meaningful words into distinct actions, preserving the script.",
        },
        "narration_commands": {
            "parallax audio trim-leading-quiet": "Remove proven opening quiet without touching the first spoken phoneme (target first word within 0.1s). If it cannot reach the target safely, get a better take instead of clipping speech.",
            "parallax audio cap-sentence-silence": "Shorten measured quiet between sentences using punctuation-defined boundaries and acoustic silence (default cap 0.075s); writes revised word timestamps (--words-out) and an edit report. Preferred for tight pause targets.",
            "parallax audio cap-pauses": "Older word-timestamp gap trimming. Not for tight acoustic-silence targets.",
            "parallax audio speed": "Change tempo (--rate or --by) on an existing file.",
            "parallax audio transcribe | detect-silences | trim | pad-onsets": "Inspect and edit audio; read each command's --help.",
        },
        "narration_edit_chain": "Edit preserved narration first, keep the previous audio and the edit report, verify the edited speech, then update the plan's audio_path and words_path locks, recompute scene boundaries, re-render cue-timed graphics, and reassemble with approved visuals. Never shift the video alone to compensate for audio edits.",
        "narration_qa": [
            "Compare provider audio, edited narration, and assembled soundtrack at any suspect word onset. A file named 'raw' is not proof nothing was processed: check the generating command's trim and speed settings.",
            "Transcription can recognize a word whose first phoneme was damaged; exact text matching does not clear audible clicks or clipping.",
            "Pause removal must keep phonetic lead-in; inserted silence cannot recover deleted speech.",
        ],
        "cut_times": {
            "use": "To cut at exact times (e.g. to match a reference ad), set start_s and end_s (seconds) on every scene in brief.yaml, or on none. Scenes tile the video from 0: each start_s equals the previous end_s. The picture cuts on those times; `parallax plan` writes them as per-scene duration_s, and storyboard, validate and check show them instead of reading estimates.",
            "narration": "Narration is one continuous track (every vo_text joined in order). It is never moved, stretched or trimmed to fit a scene, so a line may run across a cut. A scene may have an empty vo_text: a shot with no words of its own, or a cut inside a sentence.",
            "fit": "If the narration runs more than one frame past the last end_s, produce stops at align with both lengths and the fixes: extend the last scenes, shorten the script, or set the voice_speed it prints. If it ends earlier, the picture holds to the last end_s and the gap is logged.",
            "move_a_cut": "Edit the shared boundary in brief.yaml (one scene's end_s and the next scene's start_s), then re-run `parallax plan`.",
        },
        "cuts": [
            "Narration-driven hard cuts (no start_s/end_s in the brief): the incoming scene starts on its first aligned word; the outgoing shot holds through the pause.",
            "Captions keep absolute audio timestamps.",
            "Check the encoded frame before and after representative cuts, including late in the video, to catch accumulated frame rounding.",
            "Explicit duration_s / start_offset_s and overlapping transitions intentionally depart from word-synchronous timing; inspect them before adding a compensating offset.",
        ],
        "captions": {
            "presets": "caption_style presets: bangers, impact, bebas, anton, clean, lyric (music_video default: 2-4 words, white caps, purple box on the sung word, 60% down), karaoke (white caps with a highlight box on the word being spoken; keys highlight_color, highlight_padding, highlight_text_color), soft (lowercase, no box, narrow single line, blurred shadow; keys shadow_blur, shadow_color, shadow_opacity, shadowx/shadowy). Style option `lowercase` (wins over `uppercase`). Unknown preset names are an error; inline dicts may use `base: <preset>`. `parallax cut --caption-style` also takes inline JSON.",
            "fields": "Plan fields caption_style, fontsize, words_per_chunk ('smart' or an integer), caption_shift_s, captions ('skip' disables).",
            "words_per_chunk": "Captions are always one line of 1-2 words, 3 at most, ending at sentence or phrase punctuation. Default 'smart' (also integer 3) takes 1-2 words and allows a 3rd only when at most one of the three is a content word, the rest being small function words (a, the, is, of, to, it, what, here's...): 'Here's what a' / 'Filler is a' yes, 'gel injected into' no (also within three_word_max_letters, default 14). Integer 1 or 2 caps lower; larger values clamp to the style's max_words (default 3). Inline styles may set three_word_rule ('function_words' default | 'letters' | 'any'), max_words, max_lines, three_word_max_letters. A group too wide for one line at the chosen fontsize is split into more groups (never wrapped); only a lone long word shrinks. Inline styles may override max_words / max_lines / three_word_max_letters.",
            "portrait_start": "caption_style {base: anton, y_expr: \"h*64/100-th\"}, fontsize 44. y_expr places the text bottom at 64% of frame height; fontsize is the 1080px-wide baseline and scales with output width.",
            "review": "Preserve canonical script punctuation when matching words to timestamps; stop and inspect token mismatches instead of replacing unmatched text. Keep caption boxes clear of faces, UI, and key graphics; a successful burn does not prove readability.",
        },
        "next": "export",
    },
    "export": {
        "summary": "Build a self-contained editor handoff package (Premiere Pro / DaVinci Resolve / Final Cut Pro) from a produce run's manifest.yaml. `parallax produce` does this automatically after every render, into parallax/output/vN/editor/ (opt out with --no-editor-export); `export editor` re-exports by hand, by default into <folder>/editor-handoff/.",
        "command": "parallax export editor --folder <project> [--version N] [--manifest PATH] [--out DIR] [--music FILE] [--music-db -18] [--logo FILE] [--brand brand.yaml] [--fps 30] [--fcpxml/--no-fcpxml] [--render-stills/--stills-as-is] [--json]",
        "outputs": {
            "timeline.xml": "FCP7-style XML (xmeml v4) for Premiere Pro, DaVinci Resolve, and Final Cut Pro 7.",
            "timeline.fcpxml": "FCPXML 1.10 for Final Cut Pro X and DaVinci Resolve (omit with --no-fcpxml).",
            "assets/": "Portable copies of the main audio (voiceover.<ext>; for music_video runs song.<ext>, labelled \"Song\" on track A1), scene clips/stills (Ken Burns MP4s when --render-stills), optional music, and optional brand logo.",
            "captions/captions.srt": "Word-aligned SubRip subtitle track built via the caption chunker.",
            "reference/": "Optional copy of the finished MP4 from the output directory.",
            "README.txt": "Import steps for Premiere Pro, DaVinci Resolve, Final Cut Pro, and CapCut.",
            "handoff.json": "Machine-readable manifest with relative file paths, frame and second timings, fps, and warnings.",
        },
        "next": "cut",
    },
    "cut": {
        "summary": "Assemble a folder of existing clips to a script (`parallax cut`): voiceover (with idempotent cache), script-token alignment, midpoint-of-gap scene plan, manifest.yaml, captioned MP4, and XML editor export from ONE manifest.",
        "design_principle": "Use the script or storyboard scene boundaries to match each Scene_NN clip to its intended unit of narration. Write a cut map in script order and check the plan before rendering.",
        "agent_workflow": [
            {"step": 1, "do": "Install uv with `command -v uv || curl -LsSf https://astral.sh/uv/install.sh | sh`, then run `export PATH=\"$HOME/.local/bin:$PATH\"` and `uv tool install --python 3.11 --force 'parallax[align] @ git+https://github.com/ianjamesburke/parallax-v0'`. Use your Google Drive connection to download the source folder, export the script doc as script.txt, and put the numbered clips in clips/."},
            {"step": 2, "do": "Write cut-map.yaml using the format below and examples/cut-map.yaml. Pass the actual supplied voiceover file to --audio in both commands. If there is no voiceover, ask the requester or use configured TTS only if its API key is set; do not substitute a random free voice."},
            {"step": 3, "do": "Run `parallax cut --script script.txt --clips clips/ --map cut-map.yaml --audio vo.mp3 --process-audio --aspect 9:16 --out final.mp4 --plan-only`. Resolve plan errors. If a model download fails with a transient network or proxy error, rerun the same command."},
            {"step": 4, "do": "Run `parallax cut --script script.txt --clips clips/ --map cut-map.yaml --audio vo.mp3 --process-audio --aspect 9:16 --out final.mp4`. This applies the default 1.15x speed, loudness normalization, alignment, and captions. For configured TTS omit `--audio vo.mp3 --process-audio` from both commands."},
            {"step": 5, "do": "Check the voiceover verification and manifest/XML consistency reports. Watch the MP4 to verify scene order, captions, audio, and 9:16 framing. `parallax check --folder PROJECT --stage media` checks a brief-based project when one exists, not a standalone cut; `parallax verify suite` runs test cases, not the finished MP4."},
            {"step": 6, "do": "Upload the finished MP4 using your Google Drive connection to the requester's named folder or a new subfolder there, then reply with the file link."},
        ],
        "mapping_format": {
            "version": 1,
            "segments": [
                {"anchor": "45 AD.", "clip": "Scene_01.mp4", "in": 0.0, "note": "optional note"},
                {"anchor": "Desperate,", "clip": "Scene_02"},
            ],
        },
        "cut_map_format": {
            "file": "`cut-map.yaml` (or `.json`), passed with `--map`. Use `version: 1` and a non-empty `segments` list, in SCRIPT ORDER.",
            "segment_fields": {
                "anchor": "required. The first words of the script line where this clip starts (2-5 words, copied from the script; punctuation and case ignored; numerals match as spelled in the script). Must appear after the previous segment's anchor.",
                "clip": "required. Clip filename or stem from `--clips` (`Scene_07.mp4` or `Scene_07`).",
                "in": "optional. Seconds into the clip to start from (default: continue where the clip last stopped, or 0). Must be < clip duration.",
                "note": "optional free text for humans; ignored.",
            },
            "rules": [
                "A segment is one on-screen interval, from its anchor to the next anchor (the last one to the end of the audio). Its narration unit can be part of a sentence, a sentence, or more. Use script or storyboard scene boundaries to match Scene_NN clips to units.",
                "Duplicate takes such as Scene_10_ed994ad0.mp4 and Scene_10.mp4 represent the same scene: choose one and name it exactly. Leave spare clips out of the map. See examples/cut-map.yaml for a minimal example.",
                "The same clip may appear several times; later uses continue from where the previous one ended, and restart at 0 with a warning when the remainder is too short. Use `in` to pick a specific moment.",
                "A clip shorter than its slot is an overrun: `--plan-only` exits 2 and names the segment. Add a segment (another anchor inside that line) or map a longer clip. `--allow-hold` freezes the last frame instead.",
                "Bad maps exit 2 with every error at once (unknown clip, anchor not found plus closest script sentences, anchors out of order); fix them all, then re-run `--plan-only` (free).",
                "With no `--map`, `parallax cut --plan-only` writes `<project>/cut-map.template.yaml` with one empty `clip:` per sentence: fill in the clips and rename it.",
            ],
            "example": "version: 1\nsegments:\n  - anchor: \"45 AD.\"\n    clip: Scene_01.mp4\n  - anchor: \"Why deer antlers?\"\n    clip: Scene_07\n    in: 1.5\n  - anchor: \"Case closed?\"\n    clip: Scene_09.mp4\n    note: payoff beat",
        },
        "voice_defaults": "Narration defaults to `--voice-model tts-gemini --voice Charon` (reads long scripts verbatim). `tts-mini` is an audio chat model that can answer the delivery instructions instead of reading, so choose it only for short lines. Pick any other Gemini voice with `--voice` (Kore, Puck, Fenrir, Aoede...).",
        "mapping_resolution_order": [
            "1. `--map FILE` (YAML or JSON): validates all segments at once (unknown clip, missing anchor with closest candidate sentences, non-monotonic anchors).",
            "2. Name inference (when `--map` is omitted): (i) inline script markers (`[Scene_03]`, `[scene 3]`, `Scene 3:`), stripped from spoken/caption text; (ii) numbered clips (`Scene_01`, `clip2`, ...) when paragraph count == clip count; (iii) numbered clips when sentence count == clip count.",
            "3. Otherwise exits 2 with a `MAPPING NEEDED` report and writes `<project>/cut-map.template.yaml`.",
        ],
        "commands": [
            "parallax cut --script script.txt --clips clips/ --map cut-map.yaml --out out.mp4 --plan-only",
            "parallax cut --script script.txt --clips clips/ --map cut-map.yaml --out out.mp4",
            "parallax cut --script script.txt --clips clips/ --map cut-map.yaml --audio vo.mp3 --words words.json --out out.mp4",
            "parallax cut --from-manifest out.cut/manifest.yaml --out out.mp4",
        ],
        "voiceover_cache": "Idempotent two-tier + per-chunk cache under `<project>/cache/vo/` and `<project>/cache/vo/chunks/`: `--vo-chunk-seconds` (default 60; 0 disables chunking) splits scripts at paragraph/sentence boundaries with `--vo-gap` (default 0.25s) silence between chunks. Editing one sentence re-synthesizes only that chunk; changing `--speed` (default 1.15), `--max-sentence-silence` (default 0.25), or `--vo-lufs` (default -16) re-processes cached raw chunks locally with zero TTS calls. Pass `--force` to bypass.",
        "voiceover_hygiene": {
            "energy_pause_trim": "Cuts only at the midpoint of ffmpeg `silencedetect` intervals (-35dB, >=0.12s) inside alignment gaps, keeping >=0.15s lead-in/lead-out (2x margin around tokens aligned >0.6s) and expanding numerals (e.g. `97%` -> `ninety seven percent`) for alignment matching while preserving script text in captions.",
            "loudness": "`--vo-normalize/--no-vo-normalize` (default on) runs per-chunk two-pass EBU R128 `loudnorm` to `--vo-lufs` (default -16 LUFS, TP -1.5, LRA 11), measures integrated LUFS per chunk and on the final concatenated voiceover, writes `<project>/voiceover.loudness.json`, and warns if any chunk deviates from the mean chunk LUFS by more than `--vo-lufs-tolerance` (default 1.5 LU).",
            "verification": "To cap TTS spend, pass `--vo-retries 0` and keep verification on: it fails closed without extra spend; do not use `--no-vo-verify` or `--vo-chunk-seconds 0`. `--vo-verify/--no-vo-verify` (default on) transcribes raw and trimmed audio to verify no script words were dropped: a failed chunk is transcribed once more before provider omissions trigger up to `--vo-retries` (default 2) per-chunk regenerations (saving `.rejected` takes), and trim-induced losses escalate pause-trim margins (`0.15s -> 0.30s -> 0.50s -> untrimmed`). If both transcripts still fail, `cut` exits 1, names the failed chunks, evicts them from the cache and renders nothing (`--strict-vo` is the default; `--no-strict-vo` renders anyway with a warning). With `--audio` + `--words`, words.json is the verification source (script diff plus timing/coverage checks, no whisper); a mismatch is `vo_verify_failed` (reason `script_mismatch` or `words_timing_invalid`). When whisper cannot cover the audio after retries the status is `vo_transcription_incomplete`: the audio was not checked, the script did not fail; strict mode still blocks, and supplying `--words` avoids it.",
        },
        "encode_preset": "`--encode-preset drive-safe|source` (default `drive-safe`): H.264 High@L4.0, yuv420p, CFR, `-bf 2 -g 48`, even dimensions, stereo 48kHz AAC-LC (`+faststart`, stripped encoder tags) for Google Drive, QuickTime, and iOS preview compatibility.",
        "next": None,
    },
}
