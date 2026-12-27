"""Bundle the self-contained CutForge browser editor into one HTML file."""
from __future__ import annotations

import argparse
from base64 import b64encode
import json
from pathlib import Path
import re

SITE = Path(__file__).resolve().parents[1] / "extension"
EXPORTS = {
    "native-core.js": ("boot",),
    "native-codec.js": ("openClip", "joinClips", "exportCut"),
    "native-space.js": ("draw3d",),
}
IMPORT = re.compile(
    r"""^[ \t]*import\s*\{([^}\n]+)\}\s*from\s*["'](?:\./)?([^"']+)["'][ \t]*;?[ \t]*$""",
    re.MULTILINE,
)
STYLE = re.compile(r"""<link\b[^>]*\bhref=["'](?:\./)?native\.css["'][^>]*>""", re.I)
SCRIPT = re.compile(r"""<script\b[^>]*\bsrc=["'](?:\./)?native\.js["'][^>]*>\s*</script>""", re.I)
BRIDGE = re.compile(r"""<a\b[^>]*\bid=["']bridgeLink["'][^>]*>.*?</a>""", re.I | re.S)


def _module() -> str:
    """Inline this project's named imports, with a separate scope per dependency."""
    seen = set()

    def inline(match: re.Match) -> str:
        bindings, filename = match.groups()
        if filename not in EXPORTS or filename in seen:
            raise ValueError(f"Unexpected module import {filename}")
        seen.add(filename)
        known = EXPORTS[filename]
        aliases = []
        for binding in bindings.split(","):
            if not binding.strip():
                continue
            parts = re.split(r"\s+as\s+", binding.strip())
            if parts[0] not in known or len(parts) > 2:
                raise ValueError(f"Unexpected binding {binding} in {filename}")
            aliases.append(": ".join(parts))
        raw = (SITE / filename).read_text(encoding="utf-8")
        body, count = re.subn(r"^export\s+(?=(?:async\s+)?function\s+)", "", raw, flags=re.M)
        if count != len(known):
            raise ValueError(f"Check exported functions in {filename}")
        return ("const {" + ", ".join(aliases) + "} = (() => {\n" + body +
                "\nreturn {" + ", ".join(known) + "};\n})();")

    source = (SITE / "native.js").read_text(encoding="utf-8")
    js = IMPORT.sub(inline, source)
    if seen != set(EXPORTS) or re.search(r"^\s*(import|export)\b", js, re.M):
        raise ValueError("Standalone bundle has unresolved module declarations")
    return re.sub(r"</script", lambda _: r"<\/script", js, flags=re.I)


def build(dest: Path) -> Path:
    """Produce a new, offline HTML document, preserving the extension sources."""
    if Path(dest).is_symlink():
        raise ValueError('Use a destination without a symlink')
    dest = Path(dest).resolve()
    if dest.suffix.lower() != ".html":
        raise ValueError("Choose a destination with the .html extension")
    page = (SITE / "native.html").read_text(encoding="utf-8")
    page = BRIDGE.sub("", page)
    wasm = (SITE / "core.wasm").read_bytes()
    demo = (SITE / "demo.mp4").read_bytes()
    if not wasm.startswith(b"\0asm\x01\0\0\0") or demo[4:8] != b"ftyp":
        raise ValueError("Missing or invalid local WASM or MP4 assets")
    if "bridgeLink" in page:
        raise ValueError("Unresolved local bridge link")
    css = (SITE / "native.css").read_text(encoding="utf-8")
    if "</style" in css.lower():
        raise ValueError("Unexpected closing style tag")
    page, styles = STYLE.subn(lambda _: f"<style>\n{css}\n</style>", page)
    assets = {
        "core.wasm": b64encode(wasm).decode("ascii"),
        "demo.mp4": b64encode(demo).decode("ascii")
    }
    code = '<script>globalThis.CF_EMBED=' + json.dumps(assets, separators=(",", ":")) + ';</script>\n'
    code += '<script type="module">\n' + _module() + '\n</script>'
    page, scripts = SCRIPT.subn(lambda _: code, page)
    if styles != 1 or scripts != 1:
        raise ValueError("Expected one native.css link and one native.js script")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as handle:
        handle.write(page)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    print(build(parser.parse_args().destination))
