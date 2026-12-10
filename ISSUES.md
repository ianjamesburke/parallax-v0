All these issues should be processed, parsed, and actually added as issues in Github. Once they are, remove them from this file so that we don't get confused. But this file contains unprocessed brain dump on potential issues with Parallax. 

---

## Roadmap: 2026-12-10 (priority order)

Sources: Ian's 2026-12-10 chat (per-shot cache, `parallax studio`), the Rise blind Ken Burns test (`bluesky/FINDINGS.md`) and Codex's 10,000-foot assessment (`assessment/ASSESSMENT.md`), both run on 0.8.1. Listed in priority order; item 1 is recommended first.

### 1. Per-shot render cache with incremental background re-renders

**Problem.** Every render re-encodes the whole video, even when one shot changed. That makes each iteration slow for both the agent and the human waiting on it, and it gets worse with long music videos.

**Evidence.**
- Rise blind test: one `parallax produce` call took 1098 s (about 18 min) to render 192 s of 1080x1920 stills at 30 fps (`bluesky/FINDINGS.md`, Cost). Render spend itself was $0; the cost is wall time.
- `assembly.py` already has a stream-copy concat path for hard cuts when all clips share codec/fps/resolution, so stitching finished pieces is cheap; the expensive part is re-rendering unchanged shots.

**Proposed approach.**
- Render each shot to its own normalized segment file and cache it, keyed by a hash of that shot's inputs (source file content, in-point, duration, Ken Burns/motion params, captions that fall inside the shot, resolution, fps, encoder settings). Store under a project cache dir (e.g. `parallax/cache/segments/<hash>.mp4`) with a small manifest.
- On produce, hash every shot, reuse cached segments, and re-render only the changed shots, several at a time with parallel FFmpeg workers.
- Final export becomes a fast concat of the segments plus the song/audio and any global overlays. The editor XML package (0.8.1) should point at the same segment/source assets.
- Background optimization: when a plan changes, kick off re-renders of the dirty shots in the background so the export is ready when the human/agent asks for it. This is the base for item 2.
- Python first. Consider Rust only if profiling shows Python orchestration overhead; FFmpeg is already native and multithreaded.

**Done when.**
- [ ] Changing one shot in a 75-shot, 192 s project and re-running produce re-encodes only that shot, and the export is a concat.
- [ ] Segment cache keys invalidate on any input or param change that affects the shot's pixels or timing, and on nothing else (covered by tests).
- [ ] Parallel segment renders produce output identical (or frame-equivalent) to the current single-pass render.
- [ ] A second produce with no plan changes does no re-encoding.
- [ ] Measured wall time for a one-shot edit is reported against the 18-minute baseline.

### 2. `parallax studio`: local server and localhost dashboard

**Problem.** Iterating on a creative piece means editing YAML and waiting for full renders, with no single good-looking view of the storyboard and timeline that a human and an agent can share. Parallax should stay a portable, agent-first CLI, but a human reviewing with an agent needs a visual surface over the local project files.

**Evidence.**
- Ian, 2026-12-10: wants something like Remotion Studio, where `parallax studio` starts a local server over the project folder and opens a dashboard on localhost that works with local files, and shuts itself down after being inactive for a while. Build it from real use: a human iterating on a creative piece with an agent.
- Related: GitHub #174 (Plexi app: interactive video editor with plan.yaml as the edit surface) covers a similar editing surface in Plexi; this item is the local web server shipped with Parallax itself.

**Proposed approach.**
- `parallax studio` starts a local server bound to localhost, serving a dashboard for the current project folder. The agent keeps driving everything through the CLI; the CLI stays the main interface.
- Dashboard shows a consistent storyboard/timeline view (shot thumbnails, durations, lyric/caption text, source used, advisories) that looks good by default.
- Auto-shutdown after N minutes idle (configurable).
- Background optimization renders on top of item 1, so changed shots are re-rendered while the human looks.
- Later: click a clip and replace it with a plain-text request; drag/move cuts around. Writes go back to `plan.yaml`.
- Later: optional connection to the cloud server/API-key idea in `daily_log/ideas/261209-1-parallax-trace-sync-server.md` (its "Web editor" section), for trace/usage sync and agent evals.

**Done when.**
- [ ] `parallax studio` opens a localhost dashboard showing the project's storyboard/timeline with thumbnails and timings read from local files.
- [ ] The server exits on its own after the idle timeout, and stays up while requests or background renders are active.
- [ ] Depends on item 1: edits made in the dashboard trigger background re-renders of only the changed shots.
- [ ] All dashboard edits round-trip through `plan.yaml`, and the CLI sees the same state.

### 3. Pre-spend ingest coverage check (song, characters, logo, style refs)

**Problem.** Nothing in Parallax checks, before paid generation, whether the project actually has the assets the request needs: the song, character references, logo/brand UI and style references. All coverage thinking in the blind test came from the agent, not the tool.

**Evidence.**
- The only Parallax check run at ingest was structural (`parallax check`: "Missing brief.yaml / references / storyboard-package"). It did not flag the requested Rise logo or character coverage (`bluesky/trace.jsonl:40`).
- The agent inventoried files itself (ffprobe, viewed five character sheets, a contact grid of the stills) and noticed no logo existed (`bluesky/trace.jsonl:49-102`). The only logo signal from Parallax was a late `brand_assets_missing` plan warning (`bluesky/trace.jsonl:296`).
- Assessment rank 1: "Format-aware coverage before generation"; proposed for the 0.8.2 ship.

**Proposed approach.**
- New `src/parallax/coverage.py`: a local, deterministic coverage report comparing declared requirements against files on disk (path exists, readable, audio/video probes to positive duration).
- Declared requirements in `brief.py`: id, kind (song, character, logo/brand/UI, style ref), required/optional, linked scenes, source paths, status (`supplied`, `missing`, `not_applicable`, `explicitly_waived` with reason).
- Run at intake and again right before any paid still/video call (including standalone generation when a project context exists). Block paid generation on missing explicit required inputs; warn on unresolved optional or creative items. Zero-cost recuts of supplied media and local review stay available.
- Standalone commands without project context report that project coverage was not checked, rather than claiming enforcement.
- Guide text: inventory song, story, cast, brand/UI, style refs and supplied media against the request before generating anything paid.

**Done when.**
- [ ] A music-video project missing its song, or a required declared character/logo/style asset, is blocked before a mocked provider is called.
- [ ] Declared valid assets pass; unknown/optional assets warn; a waiver requires a reason and cannot silently erase an explicit request.
- [ ] Human and JSON output both list each requirement, linked scenes, path/probe result, severity and remedy.
- [ ] Verified on a copy of the Rise recut with provider credentials unset and zero spend.

### 4. Failed reference lookups stop spend; pilot image at final aspect

**Problem.** When a reference lookup fails, generation keeps going, so money can be spent on images that never saw the intended identity. There is also no required pilot step to catch framing problems (solid bars, wrong aspect) before a batch.

**Evidence.**
- Reference description returned HTTP 404, yet image generation continued (`bluesky/trace.jsonl:215,226,237,243`).
- Six images were regenerated after padded portrait references were reviewed on a contact sheet and replaced with edge-to-edge crops (`bluesky/trace.jsonl:226,250-257`). 32 image calls total, $1.09 (`bluesky/SPEND.md`).
- Standalone `image generate` ran before any brief or project-level coverage report existed.

**Proposed approach.**
- In the reference adapter/provider path (`openrouter.py`, image CLI), record whether each reference was actually attached, only described, or failed/empty. Never report success from a path alone.
- If an explicitly required identity reference has no successfully delivered representation, block that paid request before the provider call. A failed optional description warns and records what was sent.
- Guide: inspect the first generated still at the delivery aspect before batching; crop/isolate the character without adding solid bars or stretching; check full-bleed composition, identity and logo fidelity on a contact sheet; composite the official logo rather than trusting generated lettering.
- Warn on framing/aspect mismatch from dimensions vs declared target.

**Done when.**
- [ ] A mocked 404 on a required reference blocks the image call; an optional reference 404 warns and proceeds.
- [ ] Generation output/logs state which references were delivered.
- [ ] The music-video guide includes the pilot-image-at-final-aspect step.

### 5. Visual treatment as a local preferences file; generated varied Ken Burns motion

**Problem.** Ken Burns stills are a valid finished treatment, but the guide treats stills as a staging step on the way to animation. There is no place to record the chosen treatment, and Parallax's generated plan has no varied pan/zoom directions, so the agent had to hand-patch them.

**Evidence.**
- `guide_topics.py:40-41` directs animation after stills (`assessment/ASSESSMENT.md` item 3).
- Blind test: all 68 stills move (61 with explicit `zoom_direction`: 27 in, 11 left, 11 right, 8 up, 4 down; constant `zoom_amount 1.12`). The direction variety was hand-injected by the agent from its own `/tmp/kb_map.json` (`bluesky/trace.jsonl:295`).
- Ian: no hard gate on Ken Burns; local preferences instead.

**Proposed approach.**
- Optional per-user and per-project preferences file with e.g. `visual_treatment: stills_motion | generated_video | mixed | supplied_footage`. Precedence: explicit request/brief > project > user > format default. Snapshot resolved values and their source into the plan.
- `plan` generates varied Ken Burns directions (and optionally varied amounts) for still shots under `stills_motion`, avoiding the same direction on adjacent shots.
- No hard gate: warn, don't block, if treatment is unspecified or supplied assets contradict it. Choose and document the preferences path during implementation.
- Guide: stills with deliberate pan/zoom, moving footage, or a purposeful mix are all valid treatments.

**Done when.**
- [ ] A Ken Burns request renders with motion on every still and varied directions without hand-editing `plan.yaml`.
- [ ] Preferences resolve in the documented precedence order and are recorded in the plan with provenance.
- [ ] A deliberate Ken Burns request never triggers animation or provider calls.

### 6. Bug: `parallax plan` drops the brief's `brand` block

**Problem.** A `brand:` block in `brief.yaml` is not carried into the generated `plan.yaml`, so brand assets and logo instructions are lost and the late `brand_assets_missing` warning fires.

**Evidence.**
- Blind test: the agent put the Rise logo in a `brand:` block in `brief.yaml`; `plan` dropped it, and the agent patched `plan.yaml` by hand with Python to carry `brand` through (`bluesky/trace.jsonl:300`; `FINDINGS.md` answer 3).
- Code note to verify: `planner.py:51` lists `brand` among plan keys and `brief.py:487` emits `brand` from the brief's plan-dict conversion, so the drop may be specific to the music-video plan path.

**Proposed approach.** Reproduce with a music-video brief containing `brand:`, trace where it is filtered out, and carry it through unchanged.

**Done when.**
- [ ] A regression test: brief with `brand:` -> `parallax plan` -> `plan.yaml` contains the same `brand` block, for music_video and at least one other format.
- [ ] `brand_assets_missing` no longer fires when the brief declared brand assets.

### 7. Shot-purpose guidance

**Problem.** The guide teaches one concrete visual per lyric and some shot-size variety, but gives little direction on what each shot should contribute (reactions, specific inserts, setting, emotional change), readability or continuity. Timing checks cannot judge whether a shot is interesting.

**Evidence.**
- Assessment item 4; reference shot types include reaction close-ups, inserts, wides and science VFX.
- Blind test opening (first 9 s instrumental): snowy-house establishing shot, couch shot, close-up, dad/stepmom shot, with no hook text or big visual (`FINDINGS.md` answer 4).

**Proposed approach.**
- Guide text for music video: give each shot a job (reveal desire/reaction, show a specific action/object, establish place, explain a concept, change the emotional beat); alternate shot sizes; specify subject, action, location, shot size, viewpoint, focal object and motion; open on an immediately legible visual hook; ask what changes at each cut.
- Optional structured shot metadata in `brief.py`; warnings only: shots missing purpose/scale/motion; 5+ consecutive shots at the same scale; 3+ consecutive shots repeating source and framing (reuse `invisible_cut`).
- Allow a requested hook/CTA in Rise-style work; the categorical "no hook/proof/CTA" in `guide_topics.py:49` conflicts with the reference.

**Done when.**
- [ ] `parallax guide music_video` includes shot-purpose guidance and an opening visual hook.
- [ ] Advisory warnings report the repetition/same-scale patterns without blocking.

### 8. Opening-first pacing curve

**Problem.** Pacing is a flat target for the whole piece. There is no shape that hooks hard at the open and lets shots run longer later, and the existing opening warning is advisory and was ignored.

**Evidence.**
- Blind test by 30 s segment, median shot: 2.38, 2.73, 2.91, 2.72, 2.20, 2.20 s; overall median 2.46 s. Flat, with the hook slower than the end. Only 2 cuts before 6 s; Parallax warned `opening_few_cuts` and the agent ignored it (`bluesky/trace.jsonl:296`).
- Mean shot duration by start quartile: 2.54, 2.89, 2.54, 2.34 s; no growing curve.
- `pacing.py:79-118` uses a fixed 2.5 s target and 4 s mean error for all durations.

**Proposed approach.**
- Default curve (assessment item 5), D = total duration, t = shot start: B = min(3.5, 2.5 + 0.5 x max(0, D - 180) / 420); T(t) = 2.0 s for t < min(12, D), else B x (0.9 + 0.2 x min(1, t / D)). Planning centers, not forced intervals; honor phrasing, holds and instrumental passages.
- Per 30 s window advisories: mean shot duration over 1.5 x the local curve; a shot over max(4.5 s, 2 x local T); fewer than 3 cuts in the first 6 s. Make an ignored opening warning harder to miss (repeated in storyboard and produce summaries), without blocking.
- Separate reference-match profile when requested: median about 2.4 s, mean 2.8-3.5 s, 17-21 cuts/min.
- Count editorial cuts separately from unique sources and paid generations.

**Done when.**
- [ ] `segment` proposes boundaries that follow the opening-first curve, and pacing review prints per-window counts, mean, median and profile.
- [ ] The blind-test plan (flat ~2.4 s, 2 cuts in first 6 s) gets an opening advisory that is surfaced prominently.
- [ ] Deliberate long takes are advisory, not blocking.

### 9. Prefer free existing clips

**Problem.** When the project already contains usable motion clips, nothing nudges the agent to use them before generating new material.

**Evidence.**
- The blind-test `material/` folder had 24 Veo mp4 clips; none were used. The agent chose stills-only without being asked to (`FINDINGS.md` answer 6).

**Proposed approach.**
- Coverage/media report lists supplied video clips and their durations; the guide says to consider supplied clips for motion before generating new stills or clips, and to record why they were skipped.
- Cost estimates count new stills and new clips separately from editorial cuts.

**Done when.**
- [ ] A project with supplied clips reports them in check/coverage output with a "use supplied clips first" note.
- [ ] The guide states the preference and the reason-recording step.

### 10. Logo placement in the hook, not only end cards

**Problem.** When a brand logo is required, it can end up only in the closing seconds, and two end cards can repeat it back to back. There is no guidance to put the brand in the opening hook or as a persistent mark.

**Evidence.**
- Blind test: the Rise logo appears only in the last ~12 s (181.8 s quiz end card, 189.9 s "Try RISE free" outro, app screen at 177.5 s); two end cards show it twice in 8 s and never at the start.
- The agent sourced the logo from the web (risescience.com, iTunes API) without asking, a client-approval concern.

**Proposed approach.**
- Coverage (item 3) records the logo asset and its provenance; warn if a logo was fetched from the web rather than supplied.
- Guide and plan advisories: when a logo/brand is required, place it in the opening hook (or as a subtle persistent mark) as well as the CTA; avoid back-to-back duplicate end cards. Composite the official logo rather than generated lettering.

**Done when.**
- [ ] A plan with a required logo only in the final seconds gets an advisory.
- [ ] Back-to-back end cards with the same logo are flagged.

### 11. Agent self-review of the final render

**Problem.** A run can finish and deliver without anyone (agent or tool) watching the final video, so caption, logo, pacing and hook problems go unnoticed.

**Evidence.**
- Blind test: the agent hit its quota while `produce` was still running; the render finished on its own, but the agent never watched the video, so no self-QA happened (`bluesky/trace.jsonl:307-310`). The storyboard reported no open gates but was not approved (`bluesky/trace.jsonl:291`).

**Proposed approach.**
- After produce, emit a review checklist plus sampled frames/contact sheets (opening 6 s, middle, ending, logo shots, caption samples) and ask the agent to watch or inspect them before calling the video done.
- Record a self-review status in the output/handoff so a missing review is visible.

**Done when.**
- [ ] `produce` output points to a review sheet of sampled frames and lists the checks to make.
- [ ] The handoff records whether self-review was done.

### 12. 2-minute default pytest per-test timeout

**Problem.** A hung test can run for a long time without naming itself, which cost about 30 minutes during the 0.8.0 work (WhisperX alignment made a network call).

**Evidence.**
- 0.8.0 fixed the hang (stub alignment, block requests in conftest, `HF_HUB_OFFLINE=1`), but there is still no default per-test timeout: `pytest-timeout` is in the dev extras (`pyproject.toml:20`) and `[tool.pytest.ini_options]` sets no `timeout`.

**Proposed approach.**
- Set `timeout = 120` (and a method, e.g. `timeout_method = thread`) in `[tool.pytest.ini_options]`; live tests (`PARALLAX_LIVE_TESTS=1`) can override per test.

**Done when.**
- [ ] A deliberately hanging test fails within about 2 minutes and names the test.
- [ ] The full suite still passes (1372 passed, 9 skipped baseline on 0.8.1).
