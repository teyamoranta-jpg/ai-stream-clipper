"""Source probing and downloads: audio only and short video sections.
Everything downloaded goes into <job>/media/ and is treated as untrusted data (never executed)."""
from __future__ import annotations

import re
import time
from pathlib import Path

from cl_common import Timer, ffmpeg, log, media_duration, run, slug, ytdlp_call


def is_url(src: str) -> bool:
    return bool(re.match(r"^https?://", src.strip(), re.I))


def platform_of(url: str) -> str:
    u = url.lower()
    if "twitch.tv" in u:
        return "twitch"
    if "kick.com" in u:
        return "kick"
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    return "other"


# ---------- streams that are still live (Twitch "EVENT" playlists) ----------

def _fetch_text(url: str) -> str:
    import urllib.request
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _hls_segments(url: str):
    """[(duration, absolute segment url)] of an HLS media playlist as it is right now."""
    from urllib.parse import urljoin
    segs, dur = [], None
    for line in _fetch_text(url).splitlines():
        line = line.strip()
        if line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            segs.append((dur, urljoin(url, line)))
            dur = None
    if not segs:
        raise RuntimeError("The live recording's playlist has no segments yet")
    return segs


def _write_vod_playlist(segs, path: Path) -> None:
    """A finished (ENDLIST) copy of a growing live playlist: ffmpeg can seek in it and stops at its end."""
    top = int(max(d for d, _ in segs)) + 1
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{top}", "#EXT-X-PLAYLIST-TYPE:VOD",
             "#EXT-X-MEDIA-SEQUENCE:0"]
    for d, u in segs:
        lines += [f"#EXTINF:{d:.3f},", u]
    lines.append("#EXT-X-ENDLIST")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


HLS_IN = ["-protocol_whitelist", "file,http,https,httpproxy,tcp,tls,crypto"]


def _live_formats(info: dict, max_height: int = 1440):
    fmts = [f for f in info.get("formats") or [] if (f.get("protocol") or "").startswith("m3u8")]
    audio = next((f for f in fmts if f.get("vcodec") == "none"), None)
    vids = [f for f in fmts if f.get("vcodec") not in (None, "none") and (f.get("height") or 0) <= max_height]
    video = max(vids, key=lambda f: ((f.get("height") or 0), f.get("tbr") or 0), default=None)
    if not video:
        raise SystemExit("No video format found for this live recording.")
    return (audio or video)["url"], video["url"]


def probe_source(src: str, cookies=None, cookies_file=None, allow_live: bool = False) -> dict:
    """Metadata for a URL (via yt-dlp) or a local file (via ffprobe)."""
    if not is_url(src):
        p = Path(src).expanduser().resolve()
        if not p.exists():
            raise SystemExit(f"File not found: {p}")
        return {"kind": "file", "path": str(p), "id": slug(p.stem, 30), "title": p.stem,
                "channel": "", "url": "", "platform": "file", "duration": media_duration(p)}
    import yt_dlp

    def act(opts):
        opts["skip_download"] = True
        with yt_dlp.YoutubeDL(opts) as y:
            return y.extract_info(src, download=False)
    info = ytdlp_call(act, cookies, cookies_file)
    if info.get("_type") == "playlist" and info.get("entries"):
        info = next(e for e in info["entries"] if e)
    plat = platform_of(info.get("webpage_url") or src)
    live = {}
    if info.get("live_status") == "is_live":
        if not allow_live:
            raise SystemExit("This stream is still live. Wait until it ends and the VOD is available, "
                             "or run prepare with --allow-live to clip what is recorded so far.")
        if plat != "twitch":
            raise SystemExit("--allow-live works with Twitch VODs of a stream in progress only.")
        a_url, v_url = _live_formats(info)
        recorded = sum(d for d, _ in _hls_segments(a_url))
        live = {"live_snapshot": True, "hls_audio": a_url, "hls_video": v_url, "duration": recorded}
        log(f"  live stream: clipping the first {recorded / 3600:.1f} h recorded so far")
    meta = {
        "kind": "url", "url": info.get("webpage_url") or src, "platform": plat,
        "id": info.get("id") or slug(src, 30), "title": info.get("title") or "",
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": float(info.get("duration") or 0), "upload_date": info.get("upload_date"),
        "height": info.get("height"), "fps": info.get("fps"), "age_limit": info.get("age_limit"),
        "was_live": info.get("was_live"), "language": info.get("language"),
    }
    meta.update(live)
    return meta


def _find_downloaded(folder: Path, stem: str):
    for p in sorted(folder.glob(stem + ".*")):
        if p.suffix not in (".part", ".ytdl", ".json") and p.stat().st_size > 0:
            return p
    return None


def download_audio(job: Path, meta: dict, cookies=None, cookies_file=None) -> Path:
    """Audio only -> media/audio16k.wav (mono 16 kHz, used by whisper, loudness and sync)."""
    media = job / "media"
    media.mkdir(parents=True, exist_ok=True)
    wav = media / "audio16k.wav"
    if wav.exists() and wav.stat().st_size > 1000:
        log("  audio: already downloaded")
        return wav
    if meta["kind"] == "file":
        src = Path(meta["path"])
    elif meta.get("live_snapshot"):
        t = Timer()
        segs = _hls_segments(meta["hls_audio"])
        total = meta.get("duration") or sum(d for d, _ in segs)
        keep, acc = [], 0.0
        for d, u in segs:  # only what was recorded when prepare started
            if acc >= total:
                break
            keep.append((d, u))
            acc += d
        pl = media / "audio_live.m3u8"
        _write_vod_playlist(keep, pl)
        log(f"  audio: downloading {len(keep)} segments of the live recording...")
        run([ffmpeg(), "-v", "error", "-y"] + HLS_IN + ["-i", str(pl), "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(wav)])
        log(f"  audio: done in {t():.0f} s")
        return wav
    else:
        src = _find_downloaded(media, "audio")
        if not src:
            import yt_dlp

            def act(opts):
                opts.update({"format": "bestaudio[ext=m4a]/bestaudio/best[height<=480]/best",
                             "outtmpl": str(media / "audio.%(ext)s"), "http_chunk_size": 10485760})
                with yt_dlp.YoutubeDL(opts) as y:
                    y.download([meta["url"]])
            t = Timer()
            ytdlp_call(act, cookies, cookies_file)
            src = _find_downloaded(media, "audio")
            if not src:
                raise RuntimeError("Audio download produced no file")
            log(f"  audio: downloaded {src.stat().st_size / 1e6:.0f} MB in {t():.0f} s")
    run([ffmpeg(), "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
         "-c:a", "pcm_s16le", str(wav)])
    return wav


# ---------- video sections ----------

def download_section(job: Path, meta: dict, start: float, end: float, out_stem: Path,
                     cookies=None, cookies_file=None, max_height: int = 1440) -> Path:
    """Download only [start, end] of the stream video (good quality). Returns file path."""
    existing = _find_downloaded(out_stem.parent, out_stem.name)
    if existing:
        return existing
    if meta.get("live_snapshot"):
        return _live_section(meta, start, end, out_stem)
    import yt_dlp
    from yt_dlp.utils import download_range_func
    extra = {
        "format": f"bv*[height<={max_height}]+ba/b[height<={max_height}]/bv*+ba/b",
        "format_sort": [f"res:{max_height}", "fps"],
        "download_ranges": download_range_func(None, [(max(0, start), end)]),
        "force_keyframes_at_cuts": False,
        "merge_output_format": "mkv",
        "outtmpl": str(out_stem) + ".%(ext)s",
    }

    def act(opts):
        opts.update(extra)
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([meta["url"]])
    last = None
    for attempt in range(3):
        try:
            ytdlp_call(act, cookies, cookies_file)
            break
        except Exception as e:  # network hiccups are common on long VODs
            last = e
            if "asks to sign in" in str(e):
                break
            time.sleep(3)
    p = _find_downloaded(out_stem.parent, out_stem.name)
    if not p:
        raise RuntimeError(f"Section download failed: {last}")
    return p


def _live_section(meta: dict, start: float, end: float, out_stem: Path) -> Path:
    """[start, end] of a stream that is still live: only the segments that cover it."""
    start = max(0.0, start)
    segs, keep, t0, acc = _hls_segments(meta["hls_video"]), [], None, 0.0
    for d, u in segs:
        if acc + d > start and acc < end:
            if t0 is None:
                t0 = acc
            keep.append((d, u))
        acc += d
    if not keep:
        raise RuntimeError(f"Section {start:.0f}-{end:.0f} s is not in the live recording yet")
    pl = out_stem.with_name(out_stem.name + "_live.m3u8")  # not 'stem.*': _find_downloaded must not pick it
    _write_vod_playlist(keep, pl)
    out = Path(str(out_stem) + ".mkv")
    last = None
    for _ in range(3):
        try:
            run([ffmpeg(), "-v", "error", "-y"] + HLS_IN + ["-ss", f"{start - t0:.3f}", "-i", str(pl),
                 "-t", f"{end - start:.3f}", "-c", "copy", str(out)])
            pl.unlink(missing_ok=True)
            return out
        except RuntimeError as e:  # network hiccups
            last = e
            time.sleep(3)
    raise RuntimeError(f"Section download failed: {last}")
