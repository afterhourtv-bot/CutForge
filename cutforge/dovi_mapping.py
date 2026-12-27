"""Fail closed on ambiguous Profile 8 mappings and mismatched HEVC injection."""
import subprocess
import tempfile

from . import media, trust
from .dovi_native import check


_OP = 'dovi_inject'
_TRANSFER = {'smpte2084': 1, 'arib-std-b67': 4}
_BASE = dict(pix_fmt='yuv420p10le',color_space='bt2020nc',color_range='tv',color_primaries='bt2020')

# Canonical JSON SHA-256 of the complete parsed mapping and RPU header from
# dovi_tool 2.3.5 + libdovi 3.5.0. tests/test_dovi_mapping.py regenerates both
# templates with both CM versions. Profile 8.4 specifically uses the upstream
# piecewise luma polynomial and two chroma MMRs. Other reshaping is ambiguous.
_HEADER = '64fea35fc98ed7632a482e958b47153d2d6a5e56b5efb5c0f5f65b62694e2a61'
_MAPPING = {
    1: '0826f32ad644b3fdb0e12914b972a196621c28b589b5d64dd62ddcdc2e14f9b5',
    4: '7b7c3791e2be39e51d74ff6b7779d0a3ddf24924878732514f04127a714d76c3',
}

# Shared Profile81::dm_data colorimetry. Per-shot PQ bounds, L1 and other
# display metadata remain editable and do not participate in the fingerprint.
_COLOR = dict(compressed=False,signal_eotf=65535,signal_eotf_param0=0,signal_eotf_param1=0,
              signal_eotf_param2=0,signal_bit_depth=12,signal_color_space=0,
              signal_chroma_format=0,signal_full_range_flag=1)
for _key, _values in (
    ('ycc_to_rgb_coef',(9574,0,13802,9574,-1540,-5348,9574,17610,0)),
    ('ycc_to_rgb_offset',(16777216,134217728,134217728)),
    ('rgb_to_lms_coef',(7222,8771,390,2654,12430,1300,0,422,15962)),
):
    _COLOR.update({f'{_key}{i}':v for i,v in enumerate(_values)})


def validate_mapping(frames, hdr):
    """Return the MP4 compatibility ID only for verified upstream templates."""
    transfer = hdr.get('color_transfer') if isinstance(hdr,dict) else None
    check(isinstance(transfer,str) and transfer in _TRANSFER,_OP,
          'Expected PQ or HLG transfer','DOVI_PROFILE')
    check(all(hdr.get(k,v)==v for k,v in _BASE.items()),_OP,
          'Expected limited-range BT.2020 10-bit HEVC','DOVI_PROFILE')
    check(isinstance(frames,(list,tuple)) and frames,_OP,'No parsed RPUs','DOVI_FRAME_COUNT')
    compatibility = _TRANSFER[transfer]
    for i,frame in enumerate(frames):
        check(isinstance(frame,dict) and frame.get('dovi_profile')==8 and not frame.get('el_type'),
              _OP,'Expected single-layer Profile 8','DOVI_PROFILE',frame=i)
        dm = frame.get('vdr_dm_data')
        check(isinstance(dm,dict) and all(type(dm.get(k)) is type(v) and dm[k]==v
              for k,v in _COLOR.items()),_OP,'Unsupported display color transform','DOVI_PROFILE',frame=i)
        try:
            header = trust.digest(frame.get('header'))
            mapping = trust.digest(frame.get('rpu_data_mapping'))
        except (TypeError,ValueError,RecursionError) as exc:
            raise trust.Failure('DOVI_PROFILE',_OP,'Invalid RPU serialization',frame=i) from exc
        check(header==_HEADER,_OP,'Unsupported Profile 8 header or residual layer',
              'DOVI_PROFILE',frame=i,header_sha256=header)
        check(mapping==_MAPPING[compatibility],_OP,
              f'Expected dovi_tool 2.3.5 Profile 8.{compatibility} mapping for {transfer}',
              'DOVI_PROFILE',frame=i,expected_sha256=_MAPPING[compatibility],mapping_sha256=mapping)
    return compatibility


def validate_joined(path, frames):
    """Check the actual Annex B decode in addition to dovi_tool re-extraction."""
    check(isinstance(frames,(list,tuple)) and frames,_OP,'No parsed RPUs','DOVI_FRAME_COUNT')
    try:
        return _decode(path,frames)
    except trust.Failure:
        raise
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        raise trust.Failure('DOVI_TOOL_FAILED',_OP,str(exc),tool='ffprobe') from exc


def _decode(path, frames):
    fields = 'frame=color_transfer,'+','.join(_BASE)+':frame_side_data=side_data_type'
    cmd = [media.ffprobe(),'-v','warning','-protocol_whitelist','file','-f','hevc',
           '-select_streams','v:0','-show_entries',fields,'-of','compact',str(path)]
    count = 0
    base = None
    with tempfile.TemporaryFile() as log, subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=log) as proc:
        try:
            for line in proc.stdout:
                if not line.startswith(b'frame|'):
                    continue
                row = line.decode(errors='replace').strip().split('|')
                fields = [v.split('=',1) for v in row if '=' in v]
                tags = {k:v for k,v in fields if k in _BASE or k=='color_transfer'}
                types = [v for k,v in fields if k.split(':')[-1]=='side_data_type']
                check(types.count('Dolby Vision RPU Data')==types.count('Dolby Vision Metadata')==1,
                      _OP,'Expected one decoded RPU and parsed metadata per HEVC picture',
                      'DOVI_VERIFY',frame=count)
                if base is None:
                    base = tags
                check(tags==base and all(tags.get(k)==v for k,v in _BASE.items()),_OP,
                      'Missing or inconsistent HEVC base color information','DOVI_PROFILE',frame=count)
                count += 1
            code = proc.wait()
            log.seek(0)
            diagnostics = log.read(2048).decode(errors='replace').strip()
            check(not code and not diagnostics,_OP,diagnostics or 'HEVC decode failed',
                  'DOVI_TOOL_WARNING' if not code else 'DOVI_TOOL_FAILED',tool='ffprobe',exit_code=code)
        finally:
            if proc.poll() is None:
                proc.kill()
    check(count and count==len(frames),_OP,'Decoded picture and RPU counts differ',
          'DOVI_FRAME_COUNT',found=count,expected=len(frames))
    compatibility = validate_mapping(frames,base)
    return dict(verifier='ffprobe (open source) + CutForge mapping comparison',frames=count,
                compatibility_id=compatibility,mapping_sha256=_MAPPING[compatibility],base=base)
