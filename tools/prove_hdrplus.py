"""Render two 24-frame ACES 2.0 edits and inspect each decoded picture.

From the repository root with CutForge, FFmpeg/FFprobe and OCIO 2.5+ available:
    PYTHONPATH=. python tools/prove_hdrplus.py fresh-output-directory
To check existing samples again without rendering:
    PYTHONPATH=. python tools/prove_hdrplus.py fresh-output-directory --verify
"""
from fractions import Fraction
from hashlib import sha256
import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess

import numpy as np

from cutforge import engine, media
from cutforge.commands import execute


DISPLAY = dict(red_x='34000/50000',red_y='16000/50000',green_x='13250/50000',
               green_y='34500/50000',blue_x='7500/50000',blue_y='3000/50000',
               white_point_x='15635/50000',white_point_y='16450/50000',
               max_luminance=1000,min_luminance='50/10000')


def project(transfer, preset):
    layers=[dict(id=f'cut{i}',source='source',start=i*12,duration=12,**{'in':pos})
            for i,pos in enumerate((60,156))]
    audio=[dict(clip,id='audio'+str(i)) for i,clip in enumerate(layers)]
    return dict(version=1,width=320,height=180,fps=24,frames=24,timecode='01:00:00:00',
                assets={'source':'umbra.mp4'},layers=layers,audio=audio,
                color=dict(mode='aces',version='2.0',output=transfer+'1000',input='Camera Rec.709'),
                delivery=dict(preset=preset,hdr=dict(transfer=transfer)))


def derive(p, root):
    # Estimate scene metadata from the actual float output, before compression.
    # The ST 2086 monitor values above describe a reference fixture only.
    scenes=[]
    peak=fall=0
    with engine.Timeline(p,root) as tl:
        for start in (0,12):
            rgb=[]
            for i in range(start,start+12):
                code=tl.get(i).astype(float).clip(0,1)**(32/2523)
                nits=10000*(np.maximum(code-3424/4096,0)/(2413/128-2392/128*code))**(16384/2610)
                rgb.append(nits)
                peak=max(peak,nits.max())
                fall=max(fall,nits.max(axis=2).mean())
            vals=np.array(rgb)*10
            distribution=vals.max(axis=3)
            stats=np.percentile(distribution,[1,25,50,75,90,95,99.98]).round().astype(int).tolist()
            scenes.append(dict(start=start,duration=12,
                               maxscl=vals.max(axis=(0,1,2)).round().astype(int).tolist(),
                               average_maxrgb=round(distribution.mean()),
                               percentiles=[stats[0],0,255,*stats[1:]]))
    p['delivery']['hdr10plus']=scenes
    p['delivery']['hdr'].update(mastering_display=DISPLAY,max_cll=math.ceil(peak),
                                max_fall=math.ceil(fall))


def grouped(pairs):
    # FFprobe emits repeated keys for primaries and percentile arrays.
    data={}
    for key,value in pairs:
        if key in ('maxscl','distribution_maxrgb_percentage','distribution_maxrgb_percentile'):
            data.setdefault(key,[]).append(value)
        else:
            data[key]=value
    return data


def inspect(movie, report, transfer):
    """A separate ffprobe JSON decoder. Do not call the metadata writer or its verifier."""
    assert sha256(movie.read_bytes()).hexdigest()==report['export']['sha256']
    probe=json.loads(subprocess.check_output([media.ffprobe(),'-v','error','-protocol_whitelist','file',
        '-select_streams','v:0','-show_frames','-show_entries',
        'frame=pts,pix_fmt,color_space,color_primaries,color_transfer:frame_side_data',
        '-of','json',str(movie)]),object_pairs_hook=grouped)
    frames=probe['frames']
    assert len(frames)==24
    assert len(set(f['pts'] for f in frames))==24
    pq=transfer=='pq'
    expected=report['plan']['delivery']
    averages=[]
    for i,frame in enumerate(frames):
        assert frame['pix_fmt']==('yuv420p10le' if pq else 'yuv422p10le')
        assert frame['color_space']=='bt2020nc' and frame['color_primaries']=='bt2020'
        assert frame['color_transfer']==('smpte2084' if pq else 'arib-std-b67')
        side={e['side_data_type']:e for e in frame.get('side_data_list',[])}
        dynamic=[entry for name,entry in side.items() if '2094-40' in name]
        if not pq:
            assert not dynamic
            assert not {'Content light level metadata','Mastering display metadata'} & side.keys()
            continue
        monitor=side['Mastering display metadata']
        assert all(Fraction(monitor[k])==Fraction(v) for k,v in DISPLAY.items())
        light=side['Content light level metadata']
        assert light['max_content']==expected['hdr']['max_cll']
        assert light['max_average']==expected['hdr']['max_fall']
        assert len(dynamic)==1
        entry=dynamic[0]
        scene=expected['hdr10plus'][i//12]
        assert entry['num_windows']==entry['application version']==1
        assert entry['distribution_maxrgb_percentage']==[1,5,10,25,50,75,90,95,99]
        assert [Fraction(v)*100000 for v in entry['maxscl']]==scene['maxscl']
        assert [Fraction(v)*100000 for v in entry['distribution_maxrgb_percentile']]==scene['percentiles']
        level=Fraction(entry['average_maxrgb'])*100000
        assert level==scene['average_maxrgb']
        averages.append(int(level))
    if pq:
        assert len(set(averages))==2 and averages[11]!=averages[12]
    return dict(independent_decoder='ffprobe JSON',decoded_frames=len(frames),
                dynamic_frames=len(averages),average_maxrgb_tenths_of_nit=averages,
                transfer=frames[0]['color_transfer'],primaries=frames[0]['color_primaries'],
                matrix=frames[0]['color_space'],format=frames[0]['pix_fmt'],
                calculation=('Scene statistics measured on the uncompressed PQ signal after ACES 2.0 '
                    'using the ST 2084 EOTF and maxRGB. The mastering monitor is an explicit fixture. '
                    'This verifies encoded metadata and does not certify the display.' if pq else
                    'HLG signal with no supplied static or dynamic metadata.'))


def prove(root, verify=False):
    if not verify:
        root.mkdir(parents=True)
        shutil.copyfile(Path(__file__).parents[1]/'extension/demo.mp4',root/'umbra.mp4')
    for transfer,preset,stem,suffix in [('pq','hevc10','CutForge-HDR10Plus','.mp4'),
                                        ('hlg','prores_422_hq','CutForge-HLG-Master','.mov')]:
        if not verify:
            p=project(transfer,preset)
            if transfer=='pq':
                derive(p,root)
            execute(root,dict(command='create',data=p,out=transfer+'.json'))
            execute(root,dict(command='submit',project=transfer+'.json',out=stem+suffix))
        report=json.loads((root/(stem+suffix+'.manifest.json')).read_text())
        checks=inspect(root/(stem+suffix),report,transfer)
        print(stem,checks)
        if not verify:
            report['checks']=checks
            (root/(stem+'.json')).write_text(json.dumps(report,indent=2,allow_nan=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--verify',action='store_true')
    options=parser.parse_args()
    prove(options.directory,options.verify)
