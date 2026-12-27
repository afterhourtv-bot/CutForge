"""Render and remeasure five AUI masters. Run with a fresh destination directory."""
import json
from pathlib import Path
import re
import subprocess
import sys
import wave

import numpy as np

from cutforge import media, trust
from cutforge.commands import execute


RATE = 48000
PRESETS = {
    # Expected reference, tolerance and peak ceiling are independent of audio._PRESETS.
    "broadcast": ("EBU R128", -23, 1, -1, "LUFS"),
    "atsc": ("ATSC A/85", -24, 2, -1, "LKFS"),
    "netflix": ("Netflix dialogue gate", -27, 2, -2, "LKFS"),
    "streaming": ("Streaming", -14, 1, -1, "LUFS"),
    "podcasts": ("Podcasts", -16, 1, -1, "LUFS"),
}


def calibration(path):
    """Stereo line-up signal. The louder second is outside the dialogue test gate."""
    phase = np.arange(2 * RATE) * (2 * np.pi * 1000 / RATE)
    pcm = np.rint(3000 * np.sin(phase)).astype("<i2")
    pcm[RATE:] *= 3
    with wave.open(str(path), "wb") as out:
        out.setparams((2, 2, RATE, 0, "NONE", ""))
        out.writeframes(np.repeat(pcm, 2).tobytes())


def slate(name, target, unit):
    return [
        dict(id="header", text="C U T F O R G E    /    A U D I O", size=11,
             color="#80dec3", y=.15, duration=48),
        dict(id="name", text=name, size=23, color="#ecf5f6", y=.34, duration=48),
        dict(id="target", text=f"Target    {target} {unit}", size=17,
             color="#afbccc", y=.51, duration=48),
        dict(id="a", solid="#2e766c", width=151, height=8, x=.3, y=.72, duration=48),
        dict(id="b", solid="#8c6142", width=151, height=24, x=.7, y=.72, duration=48),
        dict(id="cursor", solid="#ecf5f6", width=4, height=34,
             x=[[0, .1], [47, .9]], y=.72, duration=48),
        dict(id="source", text="1 kHz    /    48 kHz stereo    /    +9.54 dB at 1 s",
             size=12, color="#afbccc", y=.89, duration=48),
    ]


def reference_meter(path, gated=False):
    """Read FFmpeg's own EBU summary including its true-peak filter, to 0.1 dB."""
    graph = ("atrim=end_sample=48000," if gated else "") + "ebur128=peak=true"
    result = subprocess.run(
        [media.ffmpeg(), "-hide_banner", "-nostats", "-nostdin", "-xerror",
         "-i", str(path), "-map", "0:a:0", "-af", graph, "-f", "null", "-"],
        check=True, capture_output=True, text=True)
    summary = result.stderr.rsplit("Summary:", 1)[-1]
    loudness = re.search(r"I:\s+(-?[0-9.]+) LUFS", summary)
    peak = re.search(r"Peak:\s+(-?[0-9.]+) dBFS", summary)
    if not loudness or not peak:
        raise ValueError(f"Missing independent EBU summary for {path.name}: {summary[-400:]}")
    return float(loudness[1]), float(peak[1])


def prove(root):
    root.mkdir(parents=True)

    def call(command, **kw):
        return execute(root, dict(command=command, **kw))

    source = root / "Calibration.wav"
    calibration(source)
    base = dict(version=1, width=384, height=216, frames=48, fps="24",
                assets={"tone": source.name}, background="#121e29",
                layers=slate("Calibration", -23, "LUFS"),
                audio=[dict(id="stereo", source="tone", duration=48)],
                delivery={"preset": "prores_422_hq"})
    created = call("create", data=base, out="base.json")
    report = {
        "source": {"file": source.name, "sha256": trust.content(source),
                   "signal": "Stereo 1 kHz sine at 48 kHz. Integer amplitudes 3000 then 9000 at 1 s.",
                   "sample_count_per_channel": 96000, "frames": 48, "fps": 24},
        "method": "Each MOV is decoded after submission. Compare the 4x oversampled peak and "
                  "integrated loudness against a separate FFmpeg ebur128=peak=true summary.",
        "limits": "Synthetic calibration only. The Netflix check uses full-mix samples [0,48000) "
                  "as a marked dialogue interval, with true peak over both seconds. It tests "
                  "gate selection, not speech detection or platform certification. The ATSC peak "
                  "ceiling and the streaming and podcasts tolerances and peak ceilings are "
                  "CutForge defaults.",
        "ffmpeg": subprocess.check_output([media.ffmpeg(), "-version"], text=True).splitlines()[0],
        "exports": {},
    }
    for preset, (label, target, tolerance, ceiling, unit) in PRESETS.items():
        gated = preset == "netflix"
        mix = {"preset": preset}
        if gated:
            mix["dialogue_intervals"] = [[0, RATE]]
        op = dict(op="configure", values=dict(mix=mix, layers=slate(label, target, unit)))
        plan = preset + ".json"
        movie = "CutForge-" + preset + ".mov"
        preflight = call("dry_run", project="base.json", operations=[op])
        assert preflight["valid"], preflight
        call("edit", project="base.json", operations=[op], out=plan)
        stored = call("read", project=plan)
        assert stored["project"]["mix"] == mix and stored["operations"] == [op]
        undone = call("undo", project=plan, out=preset + "-undone.json")
        assert undone["plan_hash"] == created["plan_hash"]
        exported = call("submit", project=plan, out=movie)
        assert exported["plan_hash"] == stored["plan_hash"]
        assert exported["sha256"] == trust.content(root / movie)
        check = exported["audio_check"]
        assert (check["target_lufs"], check["tolerance_lu"], check["peak_db"],
                check["loudness_unit"]) == (target, tolerance, ceiling, unit)
        qc = call("feedback", path=movie)
        audio = qc["audio"]
        assert qc["frames"] == 48 and audio["samples"] == 96000
        assert audio["lufs"] == check["programme_integrated_lufs"]
        assert audio["true_peak_dbtp"] == check["true_peak_db"]
        programme, peak = reference_meter(root / movie)
        selected = reference_meter(root / movie, gated=True)[0] if gated else programme
        if gated:
            assert check["dialogue_gate"]["intervals"] == [[0, RATE]]
            assert not check["dialogue_gate"]["certified"]
            assert programme - selected > 5
        assert abs(programme - audio["lufs"]) <= .1
        assert abs(selected - check["integrated_lufs"]) <= .1
        assert abs(peak - check["true_peak_db"]) <= .1
        assert check["target_met"] and abs(selected - target) <= .1 and peak <= ceiling
        report["exports"][preset] = {
            "file": movie, "sha256": exported["sha256"], "manifest": exported["manifest"],
            "manifest_sha256": exported["manifest_sha256"], "plan_hash": stored["plan_hash"],
            "operation": op, "read_and_undo_verified": True,
            "decoded": check, "programme": audio, "frame_hashes": qc["frame_hashes"],
            "reference": {"programme_lufs": programme, "selected_lufs": selected,
                          "true_peak_dbtp": peak},
        }
        print(movie, selected, unit, peak, "dBTP", flush=True)
    (root / "CutForge-Loudness.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    prove(Path(sys.argv[1]))
