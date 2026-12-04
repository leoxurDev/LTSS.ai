"""Permanent Mermaid-to-PNG chart renderer for PDF & DOCX exports.

Uses local Google Chrome headless + self-hosted `static/js/mermaid.min.js`
with Pillow bounding-box cropping and SHA-256 disk caching so exported
Word and PDF documents always display crisp, permanent rendered diagrams.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional

from PIL import Image, ImageChops, ImageDraw

from app.services.mermaid_service import sanitize_markdown_mermaid

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHART_CACHE_DIR = os.path.join(BASE_DIR, "tmp_media", "charts")
MERMAID_JS_PATH = os.path.join(BASE_DIR, "static", "js", "mermaid.min.js")


def _resolve_chrome_bin() -> Optional[str]:
    """Locate Chrome/Chromium binary across macOS, Linux Docker containers, and custom env."""
    env_bin = (os.environ.get("CHROME_BIN") or "").strip()
    if env_bin and os.path.exists(env_bin):
        return env_bin
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    for cmd in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


CHROME_BIN = _resolve_chrome_bin() or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

os.makedirs(CHART_CACHE_DIR, exist_ok=True)


def _normalize_mermaid(code: str) -> str:
    cleaned = sanitize_markdown_mermaid(f"```mermaid\n{code.strip()}\n```")
    m = re.search(r"```mermaid\s*\n(.*?)```", cleaned, re.DOTALL)
    return m.group(1).strip() if m else code.strip()


def _render_via_chrome_batch(items: List[tuple]) -> Dict[str, str]:
    """Render uncached [(digest, mmd_code), ...] via one headless Chrome invocation."""
    rendered: Dict[str, str] = {}
    chrome_bin = _resolve_chrome_bin()
    if not items or not chrome_bin or not os.path.exists(MERMAID_JS_PATH):
        return rendered

    try:
        mmd_js = open(MERMAID_JS_PATH, "r", encoding="utf-8").read()
    except Exception:
        return rendered

    with tempfile.TemporaryDirectory(prefix="ltss_mmd_") as td:
        ud = os.path.join(td, "ud")
        for idx, (digest, code) in enumerate(items):
            html_path = os.path.join(td, f"chart_{idx}.html")
            raw_png = os.path.join(td, f"raw_{idx}.png")
            out_png = os.path.join(CHART_CACHE_DIR, f"{digest}.png")

            html = f"""<!doctype html><html><body style="margin:0;padding:28px;background:#ffffff;">
<div id="chart" style="display:inline-block;"></div>
<script>{mmd_js}</script>
<script>
mermaid.initialize({{startOnLoad:false, theme:'default', securityLevel:'loose'}});
(async () => {{
  try {{
    const res = await mermaid.render('mmd_{idx}', {json.dumps(code)});
    if (res && res.svg && !res.svg.includes('Syntax error in text')) {{
      document.getElementById('chart').innerHTML = res.svg;
    }}
  }} catch (e) {{}}
}})();
</script></body></html>"""

            with open(html_path, "w", encoding="utf-8") as f:
                f.write(html)

            try:
                proc = subprocess.run(
                    [
                        chrome_bin,
                        "--headless=new",
                        "--no-sandbox",
                        f"--user-data-dir={ud}",
                        "--disable-gpu",
                        "--window-size=1800,2200",
                        "--force-device-scale-factor=2",
                        "--virtual-time-budget=2500",
                        f"--screenshot={raw_png}",
                        f"file://{html_path}",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=20,
                    check=False,
                )
                if proc.returncode == 0 and os.path.exists(raw_png):
                    with Image.open(raw_png) as im_raw:
                        im = im_raw.convert("RGB")
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    bbox = ImageChops.difference(im, bg).getbbox()
                    if bbox:
                        pad = 24
                        cropped = im.crop(
                            (
                                max(0, bbox[0] - pad),
                                max(0, bbox[1] - pad),
                                min(im.width, bbox[2] + pad),
                                min(im.height, bbox[3] + pad),
                            )
                        )
                        cropped.save(out_png, "PNG", optimize=True)
                        rendered[digest] = out_png
            except Exception as exc:
                print(f"[Chart Renderer] Chrome batch error: {exc}")

    return rendered


def _fallback_pillow_flowchart(code: str, out_png: str) -> Optional[str]:
    """Deterministic local fallback diagram image if Chrome fails."""
    try:
        labels = []
        for line in code.splitlines():
            for m in re.finditer(r'\["([^"]+)"\]|\{"([^"]+)"\}|\("([^"]+)"\)', line):
                lbl = m.group(1) or m.group(2) or m.group(3)
                if lbl and lbl not in labels:
                    labels.append(lbl[:48])
        if not labels:
            labels = [ln.strip()[:52] for ln in code.splitlines() if ln.strip()][:8]
        if not labels:
            return None

        w = 960
        box_h = 54
        gap = 34
        margin = 36
        h = margin * 2 + len(labels) * box_h + max(0, len(labels) - 1) * gap
        im = Image.new("RGB", (w, h), (255, 255, 255))
        draw = ImageDraw.Draw(im)

        for idx, lbl in enumerate(labels):
            y0 = margin + idx * (box_h + gap)
            x0, x1, y1 = 120, w - 120, y0 + box_h
            draw.rounded_rectangle([x0, y0, x1, y1], radius=12, fill=(238, 242, 255), outline=(79, 70, 229), width=2)
            draw.text((x0 + 24, y0 + 18), lbl, fill=(15, 23, 42))
            if idx < len(labels) - 1:
                cx = w // 2
                draw.line([cx, y1, cx, y1 + gap - 6], fill=(79, 70, 229), width=3)
                draw.polygon([(cx - 6, y1 + gap - 10), (cx + 6, y1 + gap - 10), (cx, y1 + gap - 2)], fill=(79, 70, 229))

        im.save(out_png, "PNG")
        return out_png
    except Exception:
        return None


def render_mermaid_blocks_batch(codes: List[str]) -> Dict[str, str]:
    """Maps raw Mermaid source strings -> rendered permanent PNG file paths."""
    result: Dict[str, str] = {}
    uncached: List[tuple] = []
    seen_digests = set()
    norm_by_raw: Dict[str, tuple] = {}

    for raw in codes:
        norm = _normalize_mermaid(raw)
        digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]
        norm_by_raw[raw] = (digest, norm)
        cached_png = os.path.join(CHART_CACHE_DIR, f"{digest}.png")
        if os.path.exists(cached_png) and os.path.getsize(cached_png) > 200:
            result[raw] = cached_png
        elif digest not in seen_digests:
            seen_digests.add(digest)
            uncached.append((digest, norm))

    if uncached:
        chrome_map = _render_via_chrome_batch(uncached)
        for digest, norm in uncached:
            if digest not in chrome_map:
                fb_path = os.path.join(CHART_CACHE_DIR, f"{digest}.png")
                if _fallback_pillow_flowchart(norm, fb_path):
                    chrome_map[digest] = fb_path
        for raw, (digest, _) in norm_by_raw.items():
            if raw not in result and digest in chrome_map:
                result[raw] = chrome_map[digest]

    return result
