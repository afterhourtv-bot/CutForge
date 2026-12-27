"""Package the browser-only CutForge editor as a static, offline-capable web app."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import struct
import tempfile
import zlib

SITE = Path(__file__).resolve().parents[1] / "extension"
REQUIRED = ("native.html", "native.css", "native.js", "native-core.js", "native-codec.js", "native-space.js", "core.wasm")

# The same two chevrons as the editor header. Draw at 4x to antialias the diagonals.
def _brand_png(n: int) -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    bg, fg = (17, 19, 21), (255, 188, 91)
    rows = bytearray()
    # With a 56-unit tile, all vertices lie inside the maskable icon's safe circle.
    for j in range(n):
        rows.append(0)
        for i in range(n):
            hits = 0
            for sy in range(4):
                y = abs((j + (sy + .5) / 4) / n - .5) * 56
                if y > 11:
                    continue
                for sx in range(4):
                    x = ((i + (sx + .5) / 4) / n - .5) * 56 + 18
                    if (y >= 2 and 0 <= x <= 7 + y) or (11 + y <= x <= 25 + y):
                        hits += 1
            for b, f in zip(bg, fg):
                rows.append(b + ((f - b) * hits + 8) // 16)
    header = struct.pack(">2I5B", n, n, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


INSTALL = """if ('serviceWorker' in navigator && window.isSecureContext) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('./sw.js', {scope:'./'}).catch(error => {
      console.warn('CutForge sigue disponible en línea. No se pudo preparar el modo sin conexión.', error);
    });
  });
}
"""

# Cache names are scoped so copies in different subdirectories cannot erase each other.
SW = """'use strict';
const prefix = 'cutforge-' + encodeURIComponent(self.registration.scope) + '@';
const name = prefix + '__VERSION__';
const files = __FILES__;
const absolute = path => new URL(path, self.registration.scope).href;
const paths = new Set(files.map(absolute));
self.addEventListener('install', e => {
  e.waitUntil(caches.open(name).then(cache => cache.addAll(files.map(file =>
    new Request(absolute(file), {cache: 'reload'})))));
});
self.addEventListener('activate', e => {
  e.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith(prefix) && key !== name) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});
async function readAsset(request, url) {
  const hit = await (await caches.open(name)).match(url);
  if (!hit) return fetch(request);
  const range = request.headers.get('Range');
  if (!range || !url.endsWith('/demo.mp4')) return hit;
  const match = /^bytes=(\\d*)-(\\d*)$/.exec(range);
  if (!match || (!match[1] && !match[2])) return hit;
  const body = await hit.arrayBuffer();
  const n = body.byteLength;
  const start = match[1] ? Number(match[1]) : Math.max(0, n - Number(match[2]));
  const end = match[1] && match[2] ? Math.min(n - 1, Number(match[2])) : n - 1;
  if (start > end) {
    return new Response(null, {status: 416, headers: {'Content-Range': 'bytes */' + n}});
  }
  return new Response(body.slice(start, end + 1), {
    status: 206, headers: {
      'Content-Type': 'video/mp4', 'Content-Length': String(end - start + 1),
      'Accept-Ranges': 'bytes', 'Content-Range': 'bytes ' + start + '-' + end + '/' + n
    }
  });
}
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  const url = new URL(e.request.url);
  url.search = '';
  url.hash = '';
  const key = url.href === self.registration.scope ? absolute('index.html') : url.href;
  if (paths.has(key)) e.respondWith(readAsset(e.request, key));
});
"""

HEAD = """
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-title" content="CutForge">
  <meta name="apple-mobile-web-app-status-bar-style" content="default">
  <link rel="apple-touch-icon" sizes="180x180" href="./icon-180.png">
  <link rel="icon" type="image/png" href="./icon-192.png">
  <link rel="manifest" href="./manifest.webmanifest">
  <script defer src="./install.js"></script>
"""


def _page(source: str, *, has_demo: bool = True) -> str:
    page = re.sub(r"""<a\b[^>]*\bid=["']bridgeLink["'][^>]*>.*?</a>""", "", source,
                  flags=re.IGNORECASE | re.DOTALL)
    if "</head>" not in page or "bridgeLink" in page:
        raise ValueError("Invalid native page or unresolved local bridge link")
    if not has_demo:
        page = page.replace('id="demo"', 'id="demo" hidden')
        page = page.replace('id="filename">UMBRA', 'id="filename">CutForge')
        page = page.replace('id="meta">Cargando motor', 'id="meta">Sin fuente')
    head = HEAD
    if not re.search(r"""name=["']theme-color["']""", page, flags=re.IGNORECASE):
        head += '  <meta name="theme-color" content="#111315">\n'
    if not re.search(r"""name=["']viewport["']""", page, flags=re.IGNORECASE):
        head += '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
    return page.replace("</head>", head + "</head>", 1)


def build(dest: Path) -> Path:
    """Write only browser assets, refusing a nonempty destination."""
    if Path(dest).is_symlink():
        raise ValueError('Use a destination without a symlink')
    dest = Path(dest).resolve()
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise ValueError("Use a new or empty web app directory")
    missing = [name for name in REQUIRED if not (SITE / name).is_file()]
    if missing:
        raise ValueError("Missing browser files: " + ", ".join(missing))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cutforge-pwa-", dir=dest.parent) as temp:
        app = Path(temp) / "app"
        app.mkdir()
        sources = [SITE / x for x in REQUIRED if x != "native.html"]
        if (SITE / "demo.mp4").is_file():
            sources.append(SITE / "demo.mp4")
        for source in sources:
            shutil.copyfile(source, app / source.name)
        page = _page((SITE / "native.html").read_text(encoding="utf-8"), has_demo=(app / "demo.mp4").is_file())
        (app / "index.html").write_text(page, encoding="utf-8")
        (app / "install.js").write_text(INSTALL, encoding="utf-8")
        for n in [180, 192, 512]:
            (app / f"icon-{n}.png").write_bytes(_brand_png(n))
        manifest = {
            # Default app ID is the resolved start URL, unique per hosted subfolder.
            "name": "CutForge", "short_name": "CutForge",
            "lang": "es", "start_url": "./index.html", "scope": "./",
            "display": "standalone", "background_color": "#111315", "theme_color": "#111315",
            "icons": [
                {"src": f"./icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"}
                for n in (192, 512)
            ]
        }
        (app / "manifest.webmanifest").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        files = sorted(p.name for p in app.iterdir())
        checksum = sha256(SW.encode())
        for name in files:
            checksum.update(name.encode())
            checksum.update((app / name).read_bytes())
        script = SW.replace("__VERSION__", checksum.hexdigest()[:20]).replace("__FILES__", json.dumps(files))
        (app / "sw.js").write_text(script, encoding="utf-8")
        if not dest.exists():
            app.rename(dest)
        elif dest.is_dir() and not any(dest.iterdir()):
            for item in app.iterdir():
                item.rename(dest / item.name)
        else:
            raise ValueError("Web app destination changed while packaging")
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    print(build(parser.parse_args().destination))
