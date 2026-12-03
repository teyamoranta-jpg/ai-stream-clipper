"""Hand finished clips to a phone (iPhone) from a Claude Code cloud session.

`deliver JOB` builds <job>/deliver/:
  - NN_name.mp4   iPhone-ready copies (H.264 High / yuv420p / AAC / faststart), each under --max-mb
                  (re-encoded to a lower bitrate only when the rendered file is larger)
  - NN_name.jpg   poster frame
  - index.html    one page: video players, a Download button per clip and the post texts with Copy buttons

Claude then sends the mp4 files to the Claude app (SendUserFile) and/or publishes the deliver folder as a
private artifact page (publish_files). Both open on an iPhone: tap the video -> Share -> Save Video,
or Download -> Files.
"""
from __future__ import annotations

import html
import json
import shutil
from pathlib import Path

from cl_common import ffmpeg, log, media_duration, read_json, run, video_stream, write_text

UI = {
    "ru": {"title": "Готовые клипы", "download": "Скачать MP4", "copy": "Копировать", "copied": "Скопировано",
           "help": "На iPhone: нажми «Скачать MP4» → «Загрузить», файл окажется в «Файлах» (Загрузки). "
                   "Или открой видео на весь экран → «Поделиться» → «Сохранить видео», чтобы оно попало в «Фото».",
           "warn": "Публикуй только клипы стримеров, которые разрешают нарезки, и пересмотри каждый клип перед постом.",
           "saving": "Готовлю файл…", "saved": "Готово", "fail": "Не вышло, попробуй ещё раз", "len": "сек"},
    "en": {"title": "Your clips", "download": "Download MP4", "copy": "Copy", "copied": "Copied",
           "help": "On iPhone: tap “Download MP4” → “Download”, the file lands in Files (Downloads). "
                   "Or open the video full screen → Share → Save Video to put it in Photos.",
           "warn": "Only post clips of streamers who allow clipping, and watch every clip before you post it.",
           "saving": "Preparing…", "saved": "Done", "fail": "Didn't work, try again", "len": "s"},
}


def _is_iphone_ready(mp4: Path) -> bool:
    vs = video_stream(mp4)
    return vs.get("codec_name") == "h264" and vs.get("pix_fmt") == "yuv420p"


def _shrink(src: Path, dst: Path, max_mb: float) -> None:
    """Re-encode to fit max_mb (two-pass-free: capped VBR at the bitrate that fits)."""
    dur = max(1.0, media_duration(src))
    total_kbps = max_mb * 8 * 1024 * 0.94 / dur  # 6 % container overhead
    v_kbps = int(max(600, total_kbps - 160))
    log(f"    shrinking to ~{v_kbps} kb/s video so it fits {max_mb:.0f} MB")
    run([ffmpeg(), "-v", "error", "-y", "-i", str(src), "-c:v", "libx264", "-preset", "veryfast",
         "-b:v", f"{v_kbps}k", "-maxrate", f"{int(v_kbps * 1.2)}k", "-bufsize", f"{v_kbps * 2}k",
         "-profile:v", "high", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
         "-movflags", "+faststart", str(dst)])


def _copy(src: Path, dst: Path) -> None:
    """A real copy, not a hard link: artifact publishing refuses files with more than one link."""
    if dst.exists():
        dst.unlink()
    shutil.copy2(src, dst)


def _page(meta: dict, items: list, lang: str) -> str:
    t = UI.get(lang) or UI["en"]
    esc = html.escape
    cards = []
    for it in items:
        posts = []
        for label, text in it["posts"]:
            posts.append(f'<details><summary>{esc(label)}</summary><pre>{esc(text)}</pre>'
                         f'<button class="copy" data-text="{esc(text, quote=True)}">{t["copy"]}</button></details>')
        cards.append(f"""
<section class="card">
  <h2>{it['order']}. {esc(it['hook'] or it['name'])}</h2>
  <video controls playsinline preload="metadata" poster="{esc(it['poster'])}" src="{esc(it['file'])}"></video>
  <a class="dl" href="{esc(it['file'])}" download="{esc(it['file'])}" data-file="{esc(it['file'])}">⬇ {t['download']} · {it['mb']:.1f} MB</a>
  <p class="meta">{it['duration']:.0f} {t['len']} · {esc(it['layout'])} · score {esc(str(it['score']))}</p>
  {''.join(posts)}
</section>""")
    return f"""<!DOCTYPE html>
<html lang="{esc(lang)}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{esc(t['title'])}: {esc(meta.get('title') or '')}</title>
<style>
:root {{ color-scheme: light dark; --bg:light-dark(#f6f7f9,#0f1115); --fg:light-dark(#14171c,#eef0f3);
        --mut:light-dark(#5d6670,#9aa3ae); --card:light-dark(#fff,#191c22); --acc:#2f6fed; }}
:root[data-theme=light] {{ color-scheme:light; }} :root[data-theme=dark] {{ color-scheme:dark; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:max(16px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right))
       max(40px, env(safe-area-inset-bottom)) max(16px, env(safe-area-inset-left)); background:var(--bg); color:var(--fg);
       font:16px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
main {{ max-width:520px; margin:0 auto; }}
h1 {{ font-size:22px; margin:4px 0 2px; }} .sub {{ color:var(--mut); margin:0 0 12px; font-size:14px; }}
.help {{ background:var(--card); border-radius:12px; padding:12px 14px; font-size:14px; color:var(--mut); }}
.card {{ background:var(--card); border-radius:16px; padding:14px; margin:16px 0; }}
.card h2 {{ font-size:18px; margin:0 0 10px; }}
video {{ width:100%; aspect-ratio:9/16; background:#000; border-radius:12px; display:block; }}
a.dl {{ display:block; text-align:center; margin:12px 0 4px; padding:14px; border-radius:12px; background:var(--acc);
        color:#fff; font-weight:600; text-decoration:none; font-size:17px; }}
.meta {{ color:var(--mut); font-size:13px; margin:6px 0 8px; text-align:center; }}
details {{ border-top:1px solid rgba(127,127,127,.25); padding:8px 0; }} summary {{ cursor:pointer; font-weight:600; }}
pre {{ white-space:pre-wrap; word-break:break-word; font:14px/1.4 inherit; margin:8px 0; }}
button.copy {{ padding:8px 14px; border-radius:10px; border:0; background:rgba(127,127,127,.2); color:var(--fg); font-size:15px; }}
.warn {{ color:var(--mut); font-size:13px; text-align:center; }}
</style></head><body><main>
<h1>{esc(t['title'])}</h1>
<p class="sub">{esc(meta.get('title') or '')}{' · ' + esc(meta.get('channel')) if meta.get('channel') else ''}</p>
<p class="help">{esc(t['help'])}</p>
{''.join(cards)}
<p class="warn">{esc(t['warn'])}</p>
</main>
<script>
{{
const T = {json.dumps({k: t[k] for k in ("download", "saving", "saved", "fail")}, ensure_ascii=False)};
// Inside a claude.ai artifact the sandbox blocks <a download>: use the platform's `downloads` capability
// (iPhone app: native share sheet -> Save Video). Opened as a plain file/page, the link works as is.
let dl = null;
if (window.claude && window.claude.use) window.claude.use('downloads').then(d => {{ dl = d; }}).catch(() => {{}});
document.querySelectorAll('a.dl').forEach(a => a.addEventListener('click', async ev => {{
  if (!dl) return;
  ev.preventDefault();
  const label = a.textContent;
  a.textContent = T.saving;
  try {{
    const blob = await (await fetch(a.dataset.file)).blob();
    await dl.save({{ filename: a.dataset.file, data: blob }});
    a.textContent = T.saved;
  }} catch (e) {{
    a.textContent = (e && e.code === 'declined') ? label : T.fail;
  }}
  setTimeout(() => {{ a.textContent = label; }}, 2500);
}}));
}}
document.querySelectorAll('button.copy').forEach(b => b.addEventListener('click', async () => {{
  try {{ await navigator.clipboard.writeText(b.dataset.text); b.textContent = {json.dumps(t['copied'])}; }}
  catch (e) {{ const r = document.createRange(); r.selectNodeContents(b.previousElementSibling);
              const s = getSelection(); s.removeAllRanges(); s.addRange(r); }}
}}));
</script></body></html>
"""


def deliver(job: Path, max_mb: float = 30.0) -> Path:
    meta = read_json(job / "job.json") or {}
    clips = [c for c in meta.get("clips", []) if c.get("mp4")]
    if not clips:
        raise SystemExit("No rendered clips in this job. Run render first.")
    lang = meta.get("language") or "en"
    out = job / "deliver"
    out.mkdir(exist_ok=True)
    items = []
    for c in sorted(clips, key=lambda x: x["order"]):
        src = Path(c["mp4"])
        if not src.exists():
            log(f"  clip {c['order']}: file missing ({src}), skipped")
            continue
        dst = out / src.name
        size_mb = src.stat().st_size / 1048576
        if size_mb > max_mb or not _is_iphone_ready(src):
            _shrink(src, dst, max_mb)
        else:
            _copy(src, dst)
        poster = dst.with_suffix(".jpg")
        run([ffmpeg(), "-v", "error", "-y", "-ss", str(min(3.0, c.get("duration", 4) / 2)), "-i", str(dst),
             "-frames:v", "1", "-vf", "scale=540:-2", "-q:v", "4", str(poster)])
        pt = read_json(src.parent / "post.json", {}) or {}
        posts = []
        if pt.get("youtube_shorts"):
            posts.append(("YouTube Shorts", pt["youtube_shorts"]["title"] + "\n\n" + pt["youtube_shorts"]["description"]))
        if pt.get("tiktok"):
            posts.append(("TikTok", pt["tiktok"]["caption"]))
        if pt.get("instagram_reels"):
            posts.append(("Instagram Reels", pt["instagram_reels"]["caption"]))
        if pt.get("x"):
            posts.append(("X", pt["x"]["post"]))
        items.append({"order": c["order"], "name": c["name"], "hook": c.get("hook"), "file": dst.name,
                      "poster": poster.name, "mb": dst.stat().st_size / 1048576, "duration": c.get("duration", 0),
                      "layout": c.get("layout", ""), "score": c.get("score"), "posts": posts})
        log(f"  clip {c['order']}: {dst.name} ({items[-1]['mb']:.1f} MB)")
    write_text(out / "index.html", _page(meta, items, lang))
    write_text(out / "files.json", json.dumps([str(out / i["file"]) for i in items], ensure_ascii=False, indent=1))
    return out
