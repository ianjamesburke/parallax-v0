"""music_video format: format inference, lyric timing, and song-clock segmentation.

A music video is cut on the song, not on narration. `parallax lyrics` writes
`parallax/lyrics.json` (lines + words with times) from a local transcription, using a
supplied `lyrics.txt` as the text truth. `parallax segment` turns lyric lines and
instrumental gaps into time-based scenes of about 2.5s (1.2-4.5s).
"""
from __future__ import annotations

import difflib
import json
import math
import re
from pathlib import Path
from typing import Any

import yaml

from .pacing import MUSIC_MAX_S, MUSIC_MIN_S, MUSIC_TARGET_S, suggested_scene_count

AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus")
SONG_STEMS = ("song", "music", "track")
LYRICS_JSON = Path("parallax") / "lyrics.json"
SEGMENTS_YAML = Path("parallax") / "segments.yaml"
DEFAULT_LYRICS_MODEL = "small"
_TAIL_S = 0.2  # sung last words decay; keep them on the lyric shot before an instrumental cut


# ----------------------------------------------------------------- format


def _load_brief_data(root: Path) -> dict:
    p = root / "brief.yaml"
    if not p.is_file():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def find_song(folder: str | Path, brief_data: dict | None = None) -> Path | None:
    """The project's song: brief song_path, else song.*/music.*/track.* audio in the folder."""
    root = Path(folder).expanduser().resolve()
    data = _load_brief_data(root) if brief_data is None else brief_data
    for key in ("song_path",) + (("audio_path",) if data.get("format") == "music_video" else ()):
        if data.get(key):
            p = Path(str(data[key])).expanduser()
            return p if p.is_absolute() else root / p
    if root.is_dir():
        for p in sorted(root.iterdir()):
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS and p.stem.lower() in SONG_STEMS:
                return p
    return None


def infer_format(folder: str | Path) -> dict[str, Any]:
    """Resolve the project format and say why.

    Explicit brief `format` wins. Otherwise music_video when a song is supplied
    (brief song_path, a song.*/music.* file, or brief audio_path) and nothing needs
    narration (no script.txt, no scene vo_text). Otherwise voiceover_ad.
    """
    root = Path(folder).expanduser().resolve()
    data = _load_brief_data(root)
    if data.get("format") in ("voiceover_ad", "music_video"):
        return {"format": data["format"], "explicit": True, "reason": "set in brief.yaml"}
    scenes = ((data.get("script") or {}).get("scenes") or []) if isinstance(data.get("script"), dict) else []
    has_vo = any(isinstance(s, dict) and str(s.get("vo_text") or "").strip() for s in scenes)
    has_script = (root / "script.txt").is_file()
    if data.get("song_path"):
        return {"format": "music_video", "explicit": False, "reason": f"brief song_path {data['song_path']} supplied"}
    song = find_song(root, data)
    if song is not None and not has_script and not has_vo:
        return {"format": "music_video", "explicit": False, "reason": f"{song.name} supplied, no script"}
    audio = data.get("audio_path")
    if audio and str(audio).lower().endswith(AUDIO_EXTS) and not has_script and not has_vo and scenes:
        return {"format": "music_video", "explicit": False, "reason": f"audio_path {audio} supplied, no script or vo_text"}
    if song is not None:
        why = "script.txt" if has_script else "scene vo_text"
        return {"format": "voiceover_ad", "explicit": False, "reason": f"{song.name} supplied but {why} needs narration"}
    return {"format": "voiceover_ad", "explicit": False, "reason": "default: no song supplied"}


def format_line(info: dict[str, Any]) -> str:
    if info["explicit"]:
        return f"format: {info['format']} (set in brief.yaml)"
    return f"format: {info['format']} (inferred: {info['reason']}) — set format: in brief.yaml to override"


# ----------------------------------------------------------------- words


def _norm(token: str) -> str:
    return re.sub(r"[^a-z0-9]", "", token.lower())


def load_words(path: str | Path) -> tuple[list[dict], list[dict] | None]:
    """Read word timings. Accepts [{word,start,end}], {"words": [...]}, a lyrics.json, or
    transcript segments [{start,end,text,words:[{w,s,e}]}]. Returns (words, segment lines or None)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        if data.get("lines"):
            return [dict(w) for w in data.get("words", [])], [dict(l) for l in data["lines"]]
        data = data.get("words", [])
    if not isinstance(data, list):
        raise ValueError(f"{path}: unrecognized word timing format")
    if data and isinstance(data[0], dict) and "words" in data[0]:
        lines, words = [], []
        for seg in data:
            seg_words = [_word(w) for w in seg.get("words", [])]
            seg_words = [w for w in seg_words if w["word"]]
            if seg_words:
                lines.append({"text": " ".join(w["word"] for w in seg_words), "start": seg_words[0]["start"], "end": seg_words[-1]["end"], "words": seg_words})
                words.extend(seg_words)
        return words, lines
    return [w for w in (_word(w) for w in data) if w["word"]], None


def _word(w: dict) -> dict:
    return {"word": str(w.get("word", w.get("w", ""))).strip(),
            "start": round(float(w.get("start", w.get("s", 0.0))), 3),
            "end": round(float(w.get("end", w.get("e", 0.0))), 3)}


def transcribe_song(audio: str | Path, model: str = DEFAULT_LYRICS_MODEL, language: str | None = None, prompt: str | None = None) -> tuple[list[dict], list[dict]]:
    """Local faster-whisper transcription with word timestamps (installed with the `align` extra).
    No network beyond a one-time model download; no paid API."""
    try:
        from faster_whisper import WhisperModel  # type: ignore[import-not-found]
    except ImportError as exc:
        from .whisper_backend import ALIGN_INSTALL_MESSAGE
        raise RuntimeError(ALIGN_INSTALL_MESSAGE) from exc
    import os
    whisper = WhisperModel(model, device=os.environ.get("PARALLAX_WHISPER_DEVICE", "cpu"),
                           compute_type=os.environ.get("PARALLAX_WHISPER_COMPUTE", "int8"))
    segments, _info = whisper.transcribe(str(audio), word_timestamps=True, language=language,
                                         initial_prompt=(prompt[:800] if prompt else None), condition_on_previous_text=False,
                                         temperature=0.0)  # deterministic: no random temperature fallback
    lines, words = [], []
    for seg in segments:
        seg_words = [{"word": w.word.strip(), "start": round(float(w.start), 3), "end": round(float(w.end), 3)} for w in (seg.words or []) if w.word.strip()]
        if seg_words:
            lines.append({"text": " ".join(w["word"] for w in seg_words), "start": seg_words[0]["start"], "end": seg_words[-1]["end"], "words": seg_words})
            words.extend(seg_words)
    return words, lines


def align_lyrics(lyric_lines: list[str], words: list[dict]) -> tuple[list[dict], float]:
    """Map supplied lyric lines onto transcribed word timings (fuzzy, by word sequence).

    Matched words take the transcript timing; replaced runs share the transcript span;
    words the transcript missed are interpolated between their timed neighbours.
    Returns (lines, match ratio of lyric words matched exactly).
    """
    lyric: list[tuple[int, str]] = [(li, tok) for li, line in enumerate(lyric_lines) for tok in line.split()]
    a = [_norm(t) for _, t in lyric]
    b = [_norm(w["word"]) for w in words]
    times: list[tuple[float, float] | None] = [None] * len(lyric)
    matched = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                times[i1 + k] = (words[j1 + k]["start"], words[j1 + k]["end"])
            matched += i2 - i1
        elif tag == "replace":
            start, end = words[j1]["start"], words[j2 - 1]["end"]
            weights = [max(1, len(a[i])) for i in range(i1, i2)]
            total, cursor = sum(weights), start
            for i, wgt in zip(range(i1, i2), weights):
                step = (end - start) * wgt / total
                times[i] = (round(cursor, 3), round(cursor + step, 3))
                cursor += step
    # Interpolate words the transcript did not hear.
    n = len(times)
    i = 0
    while i < n:
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < n and times[j] is None:
            j += 1
        left = times[i - 1][1] if i > 0 and times[i - 1] else (times[j][0] if j < n and times[j] else 0.0)  # type: ignore[index]
        right = times[j][0] if j < n and times[j] else left + 0.3 * (j - i)  # type: ignore[index]
        right = max(right, left)
        step = (right - left) / (j - i)
        for k in range(i, j):
            times[k] = (round(left + step * (k - i), 3), round(left + step * (k - i + 1), 3))
        i = j
    # Enforce monotonic time.
    last = 0.0
    for k, t in enumerate(times):
        s, e = t  # type: ignore[misc]
        s = max(s, last)
        e = max(e, s)
        times[k] = (round(s, 3), round(e, 3))
        last = s
    lines: list[dict] = []
    for li, text in enumerate(lyric_lines):
        ws = [{"word": tok, "start": times[k][0], "end": times[k][1]} for k, (l, tok) in enumerate(lyric) if l == li]  # type: ignore[index]
        if ws:
            lines.append({"text": text, "start": ws[0]["start"], "end": ws[-1]["end"], "words": ws})
    _unsquash(lines)
    return lines, (matched / len(lyric) if lyric else 0.0)


def _unsquash(lines: list[dict]) -> None:
    """A line the transcript missed collapses to ~0s between its neighbours (whisper folds it
    into a long garbled word nearby). Re-spread it and its neighbour over their shared span."""
    for i, line in enumerate(lines):
        if len(lines) < 2 or line["end"] - line["start"] >= 0.1 * len(line["words"]):
            continue
        a, b = (i, i + 1) if i + 1 < len(lines) else (i - 1, i)
        words = lines[a]["words"] + lines[b]["words"]
        start, end = lines[a]["start"], lines[b]["end"]
        weights = [len(_norm(w["word"])) + 1 for w in words]
        total, cursor = sum(weights), start
        for w, wgt in zip(words, weights):
            step = (end - start) * wgt / total
            w["start"], w["end"] = round(cursor, 3), round(cursor + step * 0.9, 3)
            cursor += step
        for k in (a, b):
            lines[k]["start"], lines[k]["end"] = lines[k]["words"][0]["start"], lines[k]["words"][-1]["end"]


def _duration(audio: Path) -> float:
    import subprocess
    proc = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(audio)],
                          capture_output=True, text=True)
    try:
        return float(proc.stdout.strip())
    except ValueError as exc:
        raise ValueError(f"cannot read the duration of {audio}") from exc


def build_lyrics(folder: str | Path, *, audio: str | None = None, lyrics: str | None = None, words: str | None = None,
                 model: str = DEFAULT_LYRICS_MODEL, language: str | None = None) -> dict[str, Any]:
    """Write <folder>/parallax/lyrics.json and return it."""
    root = Path(folder).expanduser().resolve()
    song = Path(audio).expanduser() if audio else find_song(root)
    if song is not None and not song.is_absolute():
        song = root / song
    if song is None or not song.is_file():
        raise FileNotFoundError(f"no song found in {root}: put it at song.mp3 (or pass --audio)")
    lyrics_path = Path(lyrics).expanduser() if lyrics else root / "lyrics.txt"
    if lyrics and not lyrics_path.is_absolute():
        lyrics_path = root / lyrics_path
    lyric_lines = [l.strip() for l in lyrics_path.read_text(encoding="utf-8").splitlines() if l.strip()] if lyrics_path.is_file() else None
    if lyrics and lyric_lines is None:
        raise FileNotFoundError(f"lyrics file not found: {lyrics_path}")
    if words:
        timed, segments = load_words(words if Path(words).is_absolute() else root / words)
        engine = f"imported word timings ({Path(words).name})"
    else:
        timed, segments = transcribe_song(song, model=model, language=language, prompt=" ".join(lyric_lines) if lyric_lines else None)
        engine = f"faster-whisper {model} (local)"
    if not timed:
        raise RuntimeError(f"no sung words found in {song.name}; supply word timings with --words")
    duration = _duration(song)
    if lyric_lines:
        lines, ratio = align_lyrics(lyric_lines, timed)
        source = f"{lyrics_path.name} aligned to {engine}"
    else:
        lines = segments or [{"text": " ".join(w["word"] for w in timed), "start": timed[0]["start"], "end": timed[-1]["end"], "words": timed}]
        ratio = None
        source = engine
    for i, line in enumerate(lines):
        line["index"] = i
    # line_end makes captions break at lyric line ends even without punctuation.
    flat = [{**w, **({"line_end": True} if k == len(line["words"]) - 1 else {})} for line in lines for k, w in enumerate(line["words"])]
    rel = song.relative_to(root) if song.is_relative_to(root) else song
    result = {"lyrics_version": 1, "audio": str(rel), "duration_s": round(duration, 3), "source": source,
              **({"match_ratio": round(ratio, 3)} if ratio is not None else {}),
              "lines": [{"index": l["index"], "text": l["text"], "start": l["start"], "end": l["end"], "words": l["words"]} for l in lines],
              "words": flat, "total_duration_s": round(duration, 3)}
    out = root / LYRICS_JSON
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    result["path"] = str(out)
    return result


# ----------------------------------------------------------------- segmentation


def _split_line(line: dict, target: float, max_s: float) -> list[dict]:
    words = line["words"]
    dur = line["end"] - line["start"]
    n = max(1, round(dur / target))
    while n < len(words) and dur / n > max_s:
        n += 1
    n = min(n, len(words))
    if n <= 1:
        return [line]
    cuts: list[int] = []
    for k in range(1, n):
        t = line["start"] + k * dur / n
        best, best_score = None, math.inf
        for j in range(max(1, (cuts[-1] + 1) if cuts else 1), len(words)):
            score = abs(words[j]["start"] - t)
            if re.search(r"[,.;:!?]$", words[j - 1]["word"]):
                score -= 0.8  # prefer a phrase boundary
            if score < best_score:
                best, best_score = j, score
        if best is not None and best not in cuts:
            cuts.append(best)
    edges = [0, *sorted(cuts), len(words)]
    return [{"text": " ".join(w["word"] for w in words[a:b]), "start": words[a]["start"], "end": words[b - 1]["end"], "words": words[a:b]}
            for a, b in zip(edges, edges[1:]) if b > a]


def _pieces(start: float, end: float, target: float) -> list[tuple[float, float]]:
    n = max(1, round((end - start) / target))
    step = (end - start) / n
    return [(start + k * step, start + (k + 1) * step) for k in range(n)]


def segment_song(lines: list[dict], duration: float, target: float = MUSIC_TARGET_S,
                 min_s: float = MUSIC_MIN_S, max_s: float = MUSIC_MAX_S) -> list[dict]:
    """Time-based scenes tiling [0, duration]: lyric chunks cut at word onsets, long lines
    split at word boundaries, instrumental intro/gaps/outro as their own scenes, too-short
    scenes merged. Returns [{start_s, end_s, lyric|None, words}]."""
    chunks = [c for line in lines if line.get("words") for c in _split_line(line, target, max_s)]
    scenes: list[dict] = []

    def instrumental(a: float, b: float) -> None:
        for s, e in _pieces(a, b, target):
            scenes.append({"start": s, "end": e, "lyric": None, "words": []})

    cursor = 0.0
    for i, ch in enumerate(chunks):
        onset = max(ch["start"], cursor)
        if scenes and scenes[-1]["lyric"] is not None:
            prev_end = scenes[-1]["words"][-1]["end"] + _TAIL_S
            if onset - prev_end >= min_s:
                scenes[-1]["end"] = prev_end
                instrumental(prev_end, onset)
            else:
                scenes[-1]["end"] = onset
        elif not scenes and onset >= min_s:
            instrumental(0.0, onset)
        elif not scenes:
            onset = 0.0
        scenes.append({"start": onset, "end": max(ch["end"], onset), "lyric": ch["text"], "words": list(ch["words"])})
        cursor = onset
    if not scenes:
        instrumental(0.0, duration)
    else:
        last = scenes[-1]
        tail = (last["words"][-1]["end"] + _TAIL_S) if last["words"] else last["end"]
        if duration - tail >= min_s:
            last["end"] = tail
            instrumental(tail, duration)
        else:
            last["end"] = duration

    # Merge scenes shorter than min_s into the shorter neighbour.
    changed = True
    while changed and len(scenes) > 1:
        changed = False
        for i, sc in enumerate(scenes):
            if sc["end"] - sc["start"] >= min_s - 1e-6:
                continue
            if i == 0:
                j = 1
            elif i == len(scenes) - 1:
                j = i - 1
            else:
                left, right = scenes[i - 1], scenes[i + 1]
                j = i - 1 if (left["end"] - left["start"]) <= (right["end"] - right["start"]) else i + 1
            a, b = sorted((i, j))
            x, y = scenes[a], scenes[b]
            lyric = " / ".join(t for t in (x["lyric"], y["lyric"]) if t) or None
            scenes[a:b + 1] = [{"start": x["start"], "end": y["end"], "lyric": lyric, "words": x["words"] + y["words"]}]
            changed = True
            break

    # Split anything still over max_s (merges can create one).
    out: list[dict] = []
    pending = list(reversed(scenes))
    while pending:
        sc = pending.pop()
        if sc["end"] - sc["start"] <= max_s + 1e-6:
            out.append(sc)
            continue
        inner = [w for w in sc["words"][1:] if sc["start"] + min_s <= w["start"] <= sc["end"] - min_s]
        if sc["words"] and inner:
            mid = (sc["start"] + sc["end"]) / 2
            cut = min(inner, key=lambda w: abs(w["start"] - mid))
            k = sc["words"].index(cut)
            first, second = sc["words"][:k], sc["words"][k:]
            pending.append({"start": cut["start"], "end": sc["end"], "lyric": " ".join(w["word"] for w in second), "words": second})
            pending.append({"start": sc["start"], "end": cut["start"], "lyric": " ".join(w["word"] for w in first) or None, "words": first})
        else:
            for s, e in _pieces(sc["start"], sc["end"], target):
                out.append({"start": s, "end": e, "lyric": sc["lyric"] if s == sc["start"] else None, "words": []})
    # Quantize shared edges so scenes tile exactly.
    edges = [round(sc["start"], 2) for sc in out] + [round(duration, 3)]
    edges[0] = 0.0
    return [{"start_s": edges[i], "end_s": edges[i + 1], "lyric": sc["lyric"]} for i, sc in enumerate(out) if edges[i + 1] > edges[i]]


def segment_project(folder: str | Path, target: float = MUSIC_TARGET_S, *, force: bool = False) -> dict[str, Any]:
    """Segment the song from parallax/lyrics.json; write parallax/segments.yaml and, when the
    brief has no authored scenes yet (or force), brief.yaml scenes."""
    root = Path(folder).expanduser().resolve()
    lyrics_path = root / LYRICS_JSON
    if not lyrics_path.is_file():
        raise FileNotFoundError(f"{lyrics_path} not found: run `parallax lyrics --folder {root}` first")
    lyrics = json.loads(lyrics_path.read_text(encoding="utf-8"))
    duration = float(lyrics["duration_s"])
    segs = segment_song(lyrics["lines"], duration, target)
    width = max(2, len(str(len(segs))))
    scenes = []
    for i, sg in enumerate(segs):
        scene = {"index": i, "scene_id": f"Shot_{i + 1:0{width}d}", "start_s": sg["start_s"], "end_s": sg["end_s"]}
        if sg["lyric"]:
            scene["lyric"] = sg["lyric"]
        scene["prompt"] = ""
        scenes.append(scene)
    suggested = suggested_scene_count(duration, target)
    (root / SEGMENTS_YAML).write_text(yaml.safe_dump({"target_s": target, "song_s": duration, "suggested_scene_count": suggested,
                                                       "scenes": scenes}, sort_keys=False, allow_unicode=True, width=10000), encoding="utf-8")
    brief_path = root / "brief.yaml"
    data = _load_brief_data(root)
    existing = ((data.get("script") or {}).get("scenes") or []) if isinstance(data.get("script"), dict) else []
    authored = any(isinstance(s, dict) and (s.get("prompt") or s.get("clip_path") or s.get("still_path")) for s in existing)
    wrote_brief = False
    if not authored or force:
        song = find_song(root, data)
        rel_song = str(song.relative_to(root)) if song and song.is_relative_to(root) else (str(song) if song else lyrics.get("audio"))
        brief = dict(data) if data else {"goal": f"Music video for {rel_song}"}
        brief["format"] = "music_video"
        brief.setdefault("song_path", rel_song)
        brief.pop("audio_path", None) if brief.get("audio_path") == brief.get("song_path") else None
        brief.setdefault("words_path", str(LYRICS_JSON))
        brief.setdefault("aspect", "9:16")
        brief["script"] = {"scenes": scenes}
        ordered = {k: brief[k] for k in ("goal", "format", "song_path", "words_path", "aspect") if k in brief}
        ordered.update({k: v for k, v in brief.items() if k not in ordered})
        brief_path.write_text(yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, width=10000), encoding="utf-8")
        for d in ("references", "storyboard-package"):
            (root / d).mkdir(exist_ok=True)
        wrote_brief = True
    durs = [s["end_s"] - s["start_s"] for s in scenes]
    return {"song_s": duration, "target_s": target, "suggested_scene_count": suggested, "scene_count": len(scenes),
            "min_s": round(min(durs), 2), "max_s": round(max(durs), 2), "mean_s": round(sum(durs) / len(durs), 2),
            "segments": str(root / SEGMENTS_YAML), "brief": str(brief_path) if wrote_brief else None, "scenes": scenes}
