"""parallax lyrics / parallax segment — music_video timing from the song."""
from __future__ import annotations

import json
from typing import Optional

import typer


def register_music(app: typer.Typer) -> None:
    app.command("lyrics")(_lyrics_cmd)
    app.command("segment")(_segment_cmd)


def _clock(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:05.2f}"


def _lyrics_cmd(
    folder: str = typer.Option(..., "--folder", help="Project folder holding the song (song.mp3) and optional lyrics.txt."),
    audio: Optional[str] = typer.Option(None, "--audio", help="Song file (default: brief song_path, else song.*/music.* in the folder)."),
    lyrics: Optional[str] = typer.Option(None, "--lyrics", help="Lyrics text, one sung line per line (default: <folder>/lyrics.txt when present). Its text is the truth; timing comes from the transcript."),
    words: Optional[str] = typer.Option(None, "--words", help="Existing word timings JSON to use instead of transcribing (canonical words, lyrics.json, or whisper segments)."),
    model: str = typer.Option("small", "--model", help="Local faster-whisper model for transcription (default: small)."),
    language: Optional[str] = typer.Option(None, "--language", help="Sung language code, e.g. en (default: detect)."),
    as_json: bool = typer.Option(False, "--json", help="Print the full lyrics.json."),
) -> int:
    """music_video: time the sung words locally (no paid API) and write <folder>/parallax/lyrics.json."""
    from ..music_video import build_lyrics
    try:
        result = build_lyrics(folder, audio=audio, lyrics=lyrics, words=words, model=model, language=language)
    except (OSError, ValueError, RuntimeError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1)
    if as_json:
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    typer.echo(f"✓ {len(result['lines'])} lyric lines, {len(result['words'])} words, song {result['duration_s']:.1f}s → {result['path']}")
    typer.echo(f"  source: {result['source']}" + (f" (match {result['match_ratio']:.0%})" if "match_ratio" in result else ""))
    for line in result["lines"]:
        typer.echo(f"  {_clock(line['start'])}–{_clock(line['end'])}  {line['text']}")
    if "match_ratio" not in result:
        typer.echo("Proofread these lines against the song: whisper mishears brand names and numbers. "
                   "Put the correct lyrics in <folder>/lyrics.txt (one sung line per line) and re-run to keep the timings with the right words.")
    elif result["match_ratio"] < 0.7:
        typer.echo(f"WARNING: only {result['match_ratio']:.0%} of lyric words matched the transcript; check the timings above against the song.")
    typer.echo(f"Next: parallax segment --folder {folder}")
    return 0


def _segment_cmd(
    folder: str = typer.Option(..., "--folder", help="Project folder with parallax/lyrics.json."),
    target: float = typer.Option(2.5, "--target", help="Target shot length in seconds (allowed range 1.2-4.5s)."),
    force: bool = typer.Option(False, "--force", help="Overwrite brief.yaml scenes even when they already have prompts or media."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> int:
    """music_video: cut the song into time-based scenes (lyric lines, split long lines, instrumental gaps). Writes parallax/segments.yaml and brief.yaml scenes."""
    from ..music_video import segment_project
    if not 1.2 <= target <= 4.5:
        typer.echo("Error: --target must be between 1.2 and 4.5 seconds", err=True)
        raise typer.Exit(code=2)
    try:
        result = segment_project(folder, target, force=force)
    except (OSError, ValueError, KeyError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1)
    if as_json:
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    typer.echo(f"song {result['song_s']:.1f}s / target {result['target_s']:g}s → suggested scene count {result['suggested_scene_count']}")
    typer.echo(f"✓ {result['scene_count']} scenes (min {result['min_s']}s, mean {result['mean_s']}s, max {result['max_s']}s) → {result['segments']}")
    for s in result["scenes"]:
        typer.echo(f"  {s['scene_id']}  {_clock(s['start_s'])}–{_clock(s['end_s'])} ({s['end_s'] - s['start_s']:.2f}s)  {s.get('lyric') or '[instrumental]'}")
    if result["brief"]:
        typer.echo(f"✓ wrote scenes into {result['brief']} (format: music_video). Fill each scene's prompt with one concrete visual, then map footage (clip_path + clip_in_s, or still_path).")
    else:
        typer.echo("brief.yaml already has authored scenes; left it unchanged. Copy from segments.yaml, or re-run with --force to replace them.")
    typer.echo(f"Next: parallax guide music_video (storyboard step), then parallax check --folder {folder}")
    return 0
