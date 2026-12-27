"""Export a real CutForge IMF, decode the CPL, verify hashes and reject a modified copy."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import subprocess
import sys

from cutforge.commands import execute
from cutforge import imf, media, trust


def prove(root):
    root.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1]/'extension/demo.mp4', root/'demo.mp4')
    plan = dict(version=1, width=1920, height=1080, fps='24', frames=24, assets={'A': 'demo.mp4'},
                layers=[{'id': 'left', 'start': 0, 'duration': 12, 'in': 50, 'source': 'A'},
                        {'id': 'right', 'start': 12, 'duration': 12, 'in': 145, 'source': 'A'}],
                transitions=[dict(type='cross_dissolve', left='left', right='right', duration=4)],
                audio=[{'id': 'bed', 'source': 'A', 'in': 50, 'duration': 24}],
                mix=dict(preset='broadcast'), delivery=dict(preset='imf'))
    execute(root, dict(command='create', out='timeline.json', data=plan))
    request = dict(command='submit', project='timeline.json', out='CutForge-IMF')
    result = execute(root, request)
    folder = root/result['out']
    report = result['imf']
    assert execute(root, request)['job_id'] == result['job_id']
    via_agent = execute(root, dict(command='imf_verify', path=request['out']))
    assert all(report[k] == v for k, v in via_agent.items())
    qc = execute(root, dict(command='qc', path=result['manifest']))
    assert qc['frames'] == report['matched_frames'] == 24
    assert qc['audio']['samples'] == report['samples'] == 48000
    assert result['audio_check']['target_met']
    assert len(report['photon']['checked']) == 5 and not report['photon']['findings']
    assert report['pcm_matches'] and report['pkl_verified']
    # An independent IMF demux/decode goes through the composition, including
    # the packing map, instead of opening each track by its known path.
    decode = subprocess.run([media.ffmpeg(), '-nostdin', '-v', 'error', '-xerror', '-protocol_whitelist',
                             'file', '-f', 'imf', '-i', str(folder/report['cpl']), '-map', '0:v',
                             '-map', '0:a', '-pix_fmt', 'yuv422p10le', '-c:a', 'pcm_s24le',
                             '-f', 'framehash', '-hash', 'sha256', 'pipe:1'],
                            check=True, text=True, capture_output=True)
    video = [line.split(',')[-1].strip() for line in decode.stdout.splitlines() if line.startswith('0,')]
    audio = [int(line.split(',')[4]) for line in decode.stdout.splitlines() if line.startswith('1,')]
    assert video == qc['frame_hashes'] and sum(audio) == 6*48000
    with TemporaryDirectory() as tmp:
        altered = Path(tmp)/'test'
        shutil.copytree(folder, altered)
        with (altered/'audio.mxf').open('r+b') as f:
            f.seek(17000)
            value = f.read(1)[0]
            f.seek(17000)
            f.write(bytes([value ^ 1]))
        try:
            imf.verify(altered)
        except trust.Failure as exc:
            rejected = exc.detail
            assert 'PKL hash mismatch' in str(exc)
        else:
            raise AssertionError('Corrupt audio was accepted')
    evidence = dict(artistic_trims='PENDING LICENSE',package_sha256=result['sha256'], verification=report, audio=result['audio_check'],
                    redecoded_cpl=dict(matched_frames=len(video), pcm_samples=sum(audio)//6),
                    corruption_rejected=rejected, agent_imf_verify_matches=True, manifest=result['manifest'])
    (root/'IMF-verification.json').write_bytes(trust.encode(evidence))
    print(json.dumps(evidence, indent=2))


if __name__ == '__main__':
    prove(Path(sys.argv[1]).resolve())
