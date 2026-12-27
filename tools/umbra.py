"""Prepare a reproducible ten-second CutForge timeline, including original sound effects.

Run from the repository with python3 tools/umbra.py myjob --scenes to generate all
sources. Omit --scenes to use three existing image sequences inside myjob.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SHOTS = {"detail": 72, "tide": 48, "wide": 120}


def project(foley: dict) -> dict:
    grade = {"op": "grade", "contrast": 1.04, "saturation": .94, "shadows": .013}
    return {
        "version": 1,
        "width": 1280, "height": 720, "fps": 24, "frames": 240,
        "assets": {"A": "detail", "B": "tide", "C": "wide", **foley["assets"]},
        "layers": [
            {"id": "mineral", "source": "A", "start": 0, "duration": 72,
             "opacity": [[0, 0], [12, 1]], "ease": "smooth",
             "effects": [{**grade, "warmth": -.025, "highlights": -.015}]},
            {"id": "undertow", "source": "B", "start": 72, "duration": 48,
             "effects": [{**grade, "contrast": 1.03, "warmth": .015}]},
            {"id": "eclipse", "source": "C", "start": 120, "duration": 120,
             "opacity": [[0, 1], [95, 1], [118, 0]], "ease": "smooth",
             "effects": [
                 {**grade, "exposure": [[0, .23], [10, 0]]},
                 {"op": "grade", "gain": [[0, 1], [48, 1], [72, .38]],
                  "mask": {"shape": "ellipse", "x": .5, "y": .883,
                           "width": .29, "height": .145, "feather": .91}},
             ]},
            {"id": "title", "text": "UMBRA", "start": 168, "duration": 70,
             "size": 39, "tracking": 19, "color": "#f7e4cc", "x": .5, "y": .883,
             "scale": [[0, .96], [69, 1.055]], "ease": "smooth",
             "opacity": [[0, 0], [19, 1], [52, 1], [69, 0]]},
        ],
        "effects": [{"op": "vignette", "amount": .26}, {"op": "grain", "amount": .006}],
        "audio": foley["audio"], "mix": foley["mix"],
    }


def _save_json(path: Path, data: dict):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def build(out: Path, *, scenes=False) -> Path:
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    destination = out / "umbra.json"
    if destination.exists():
        raise ValueError("Use a fresh project folder. umbra.json already exists.")
    for name, count in SHOTS.items():
        sequence = out / name
        if scenes and not sequence.exists():
            from cutforge.scene import render_scene
            scene_path = ROOT / "examples" / f"scene-{name}.json"
            spec = json.loads(scene_path.read_text(encoding="utf-8"))
            render_scene(spec, scene_path.parent, sequence)
        expected = [f"{i:06d}.png" for i in range(count)]
        if sorted(path.name for path in sequence.glob("*.png") if path.is_file()) != expected:
            raise ValueError(f"Expected {count} PNGs in {sequence}. Use --scenes for a fresh render.")
    stem_file = out / "foley.json"
    if stem_file.exists():
        foley = json.loads(stem_file.read_text(encoding="utf-8"))
    else:
        from tools.foley import build as sound_effects
        foley = sound_effects(out)
        _save_json(stem_file, foley)
    for asset in foley["assets"].values():
        path = (out / asset).resolve()
        if not path.is_relative_to(out) or not path.is_file():
            raise ValueError(f"Missing sound effect: {asset}")
    _save_json(destination, project(foley))
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--scenes", action="store_true", help="Render missing 3D shots on CPU")
    arguments = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    print(build(arguments.out, scenes=arguments.scenes))
