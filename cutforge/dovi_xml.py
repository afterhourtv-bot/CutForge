"""CutForge DVMD writer for dovi_tool 'export -d all' (Profile 8.1).

The writer maps display metadata. The RPU header, color matrices, mapping and
CRC are generated anew on XML import. Compare the *entire* parsed RPU after
reimport before reporting a lossless conversion.
"""
from ctypes import c_float
from fractions import Fraction
from hashlib import sha256
import math
from pathlib import Path
import re
from uuid import UUID, uuid5
from xml.etree import ElementTree as ET

from .trust import Failure, digest


# libdovi Level 9 predefined color spaces in source_primary_index order.
_PRIMARIES = (
    (.68, .32, .265, .69, .15, .06, .3127, .329),
    (.64, .33, .30, .60, .15, .06, .3127, .329),
    (.708, .292, .170, .797, .131, .046, .3127, .329),
    (.63, .34, .31, .595, .155, .07, .3127, .329),
    (.64, .33, .29, .60, .15, .06, .3127, .329),
    (.68, .32, .265, .69, .15, .06, .314, .351),
    (.7347, .2653, 0, 1, .0001, -.077, .32168, .33767),
    (.73, .28, .14, .855, .10, -.05, .3127, .329),
    (.766, .275, .225, .80, .089, -.087, .3127, .329),
)
_CMV29 = {'Level1', 'Level5', 'Level6'}
_CMV40 = _CMV29 | {'Level3', 'Level9', 'Level11', 'Level254'}


def _reject(reason, **context):
    raise Failure('DOVI_XML_UNREPRESENTABLE', 'dovi_xml', reason, **context)


def _blocks(frame, index, v4):
    dm = frame['vdr_dm_data']
    if frame['dovi_profile'] != 8 or not dm or dm['compressed']:
        _reject('XML export requires uncompressed Profile 8.1 display metadata', frame=index)
    curves = (frame.get('rpu_data_mapping') or {}).get('curves', [])
    if len(curves) != 3 or any(c.get('pivots') != [0, 1023] or
            c.get('poly_coef_int') != [[0, 1]] or c.get('poly_coef') != [[0, 0]]
            for c in curves):
        _reject('DVMD cannot encode custom reshaping or Profile 8.4 mapping', frame=index)
    levels = {}
    for key in ('cmv29_metadata', 'cmv40_metadata'):
        for block in (dm.get(key) or {}).get('ext_metadata_blocks', []):
            (name, value), = block.items()
            if name in levels:
                _reject('Multiple blocks for one level', frame=index, level=name)
            levels[name] = value
    expected = _CMV40 if v4 else _CMV29
    if levels.keys() != expected:
        _reject('Unsupported or missing XML metadata levels', frame=index,
                unsupported=sorted(levels.keys() - expected), missing=sorted(expected - levels.keys()))
    # libdovi clamps these triplets on XML import. Never silently alter an RPU.
    one = levels['Level1']
    if not (0 <= one['min_pq'] <= 12 and 2081 <= one['max_pq'] <= 4095
            and (1229 if v4 else 819) <= one['avg_pq'] < one['max_pq']):
        _reject('libdovi would clamp Level1 on XML import', frame=index, level1=one)
    if v4:
        eleven = levels['Level11']
        if any(eleven.get(k) for k in ('reference_mode_flag', 'reserved_byte2', 'reserved_byte3')):
            _reject('libdovi XML import drops Level11 reference mode or reserved bytes', frame=index)
    return levels


def _aspect(level5, width, height, index):
    left, right, top, bottom = (level5[f'active_area_{side}_offset']
                                for side in ('left', 'right', 'top', 'bottom'))
    if (left + right >= width or top + bottom >= height or min(left, top) < 0
            or right - left not in (0, 1) or bottom - top not in (0, 1)
            or (right and bottom)):
        _reject('Level5 needs centered letterbox or pillarbox offsets', frame=index, level5=level5)
    return (width - left - right) / (height - top - bottom)


def _primaries(level9, index):
    preset = level9['source_primary_index']
    if 0 <= preset < len(_PRIMARIES) and level9['length'] == 1:
        return _PRIMARIES[preset]
    if preset == 255 and level9['length'] == 17:
        return tuple(level9[f'source_primary_{color}_{axis}'] / 32767
                     for color in ('red', 'green', 'blue', 'white') for axis in 'xy')
    _reject('Unsupported Level9 primary preset', frame=index, primary_index=preset)


def _add(parent, tag, text=None, **attributes):
    node = ET.SubElement(parent, tag, attributes)
    if text is not None:
        node.text = str(text)
    return node


def _color(node, gamut, sep):
    primaries = _add(node, 'Primaries')
    for i, name in enumerate(('Red', 'Green', 'Blue', 'WhitePoint')):
        _add(node if i == 3 else primaries, name, sep.join(map(str, gamut[i*2:i*2+2])))


def _global(track, v4, sep, levels, dm, gamut):
    encoding = _add(track, 'ColorEncoding')
    _color(encoding, _PRIMARIES[2], sep)  # Profile 8.1 HDR10 base layer is BT.2020.
    _add(encoding, 'PeakBrightness', 10000)
    _add(encoding, 'MinimumBrightness', 0)
    _add(encoding, 'Encoding', 'pq')
    if not v4:
        _add(encoding, 'BitDepth', 16)
    _add(encoding, 'ColorSpace', 'rgb')
    if not v4:
        _add(encoding, 'ChromaFormat', '444')
    _add(encoding, 'SignalRange', 'computer')

    six = levels['Level6']
    light = _add(track, 'Level6', level='6') if v4 else _add(track, 'Level6')
    _add(light, 'MaxCLL', six['max_content_light_level'])
    _add(light, 'MaxFALL', six['max_frame_average_light_level'])
    plugin = _add(track, 'PluginNode')
    if v4:
        display = _add(_add(plugin, 'DVGlobalData', level='0'), 'MasteringDisplay')
    else:
        edr = _add(plugin, 'DolbyEDR')
        _add(edr, 'AlgorithmVersions', '2,1')
        display = _add(_add(edr, 'Characteristics', level='0'), 'MasteringDisplay', level='0')
    peak = six['max_display_mastering_luminance']
    # DVMD mastering display presets are indexed by peak and primaries.
    # For a custom display use source_max_pq as an XML-local identifier.
    preset = {1000: 20, 2000: 30, 4000: 7}.get(peak)
    name = {_PRIMARIES[0]: 'P3, D65', _PRIMARIES[2]: 'BT.2020'}.get(gamut)
    display_id = (preset + int(gamut == _PRIMARIES[2])
                  if preset and name else dm['source_max_pq'])
    _add(display, 'ID', display_id)
    if v4:
        _add(display, 'ApplicationType', 'ALL')
    _add(display, 'Name', f"{peak}-nit, {name or 'Custom'}, ST.2084, Full")
    _color(display, gamut, sep)
    _add(display, 'PeakBrightness', peak)
    _add(display, 'MinimumBrightness', six['min_display_mastering_luminance'] / 10000)
    _add(display, 'DiagonalSize', dm['source_diagonal'])
    if v4:
        content = _add(plugin, 'Level11', level='11')
        _add(content, 'ContentType', levels['Level11']['content_type'])
        _add(content, 'IntendedWhitePoint', levels['Level11']['whitepoint'])
        version = _add(plugin, 'Level254', level='254')
        _add(version, 'DMMode', levels['Level254']['dm_mode'])
        _add(version, 'DMVersion', levels['Level254']['dm_version_index'])
        _add(version, 'CMVersion', '4 0')
    else:
        _add(display, 'Encoding', 'pq')
        _add(display, 'BitDepth', 16)
        _add(display, 'ColorSpace', 'rgb')
        _add(display, 'SignalRange', 'computer')


def _dynamic(parent, v4, sep, levels, canvas, aspect, index, emit_primary):
    plugin = _add(parent, 'PluginNode')
    data = _add(plugin, 'DVDynamicData') if v4 else plugin

    def level(n):
        return _add(data, f'Level{n}' if v4 else 'DolbyEDR', level=str(n))

    order = ('min', 'avg', 'max')
    _add(level(1), 'ImageCharacter', sep.join(
        format(levels['Level1'][k + '_pq'] / 4095, '.10g') for k in order))
    if v4:
        _add(level(3), 'L1Offset', sep.join(
            str(levels['Level3'][k + '_pq_offset'] / 2048 - 1) for k in order))
    _add(level(5), 'AspectRatios', f'{canvas:.10g}{sep}{aspect:.10g}')
    if v4 and emit_primary:
        nine = level(9)
        _add(nine, 'SourceColorModel', 255)
        _add(nine, 'SourceColorPrimary', sep.join(map(str, _primaries(levels['Level9'], index))))


def export(frames, width, height, fps, *, title='CutForge', mastering_primary_index=None):
    """Serialize decoded frames, preserving edit offsets and scene refresh flags."""
    try:
        return _export(frames, width, height, Fraction(str(fps)), title, mastering_primary_index)
    except Failure:
        raise
    except (AttributeError, ArithmeticError, KeyError, IndexError, TypeError, ValueError, ET.ParseError) as exc:
        raise Failure('DOVI_XML_INVALID', 'dovi_xml', f'Invalid RPU or timing data: {exc}') from exc


def _export(frames, width, height, fps, title, primary):
    if not frames or type(width) is not int or type(height) is not int or min(width, height, fps) <= 0:
        _reject('A nonempty RPU, canvas size and positive frame rate are required')
    first_dm = frames[0]['vdr_dm_data']
    v4 = bool(first_dm.get('cmv40_metadata'))
    base = _blocks(frames[0], 0, v4)
    if primary is not None and (type(primary) is not int or not 0 <= primary < len(_PRIMARIES)):
        _reject('Invalid mastering primary index', primary_index=primary)
    if v4:
        gamut = _primaries(base['Level9'], 0)
        if primary is not None and gamut != _PRIMARIES[primary]:
            _reject('Mastering primary index disagrees with Level9', primary_index=primary)
        color_source = 'Level9'
    else:
        gamut = _PRIMARIES[primary if primary is not None else 2]
        color_source = 'mastering_primary_index' if primary is not None else 'assumed BT.2020 (no Level9)'
    canvas = width / height
    sep = ' ' if v4 else ','
    version = '5.1.0' if v4 else '2.0.5'
    identity = sha256(digest([title, width, height, str(fps), gamut]).encode())
    for frame in frames:
        identity.update(digest(frame).encode())
    namespace = UUID(bytes=identity.digest()[:16])

    def uid(role):
        return str(uuid5(namespace, role))

    root = ET.Element('DolbyLabsMDF')
    if v4:
        root.set('xmlns', 'http://www.dolby.com/schemas/dvmd/5_1_0')
        _add(root, 'Version', version)
    else:
        root.set('version', version)
        source = _add(_add(root, 'SourceList'), 'Source', type='Video')
        _add(source, 'UniqueID', uid('source'))
        _add(source, 'In', 0)
        _add(source, 'Duration', len(frames))
    output = _add(_add(root, 'Outputs'), 'Output')
    if v4:
        _add(output, 'CompositionName', title)
    else:
        output.set('name', title)
    _add(output, 'UniqueID', uid('output'))
    _add(output, 'NumberVideoTracks', 1)
    if not v4:
        _add(output, 'NumberAudioTracks', 0)
    _add(output, 'CanvasAspectRatio', format(canvas, '.10g'))
    _add(output, 'ImageAspectRatio', format(_aspect(base['Level5'], width, height, 0), '.10g'))
    track = _add(_add(output, 'Video'), 'Track')
    if v4:
        _add(track, 'TrackName', 'V1')
    else:
        track.set('name', 'V1')
    _add(track, 'UniqueID', uid('track'))
    if v4:
        _add(track, 'EditRate', f'{fps.numerator} {fps.denominator}')
    else:
        rate = _add(track, 'Rate')
        _add(rate, 'n', fps.numerator)
        _add(rate, 'd', fps.denominator)
    _global(track, v4, sep, base, first_dm, gamut)

    cuts = [i for i, frame in enumerate(frames) if frame['vdr_dm_data']['scene_refresh_flag']]
    if not cuts or cuts[0]:
        _reject('Frame zero must start a shot')
    edits = 0
    for start, end in zip(cuts, cuts[1:] + [len(frames)]):
        shot = _add(track, 'Shot')
        _add(shot, 'UniqueID', uid(f'shot-{start}'))
        if not v4:
            source = _add(shot, 'Source')
            _add(source, 'ParentID', uid('source'))
            _add(source, 'In', start)
        record = _add(shot, 'Record')
        _add(record, 'In', start)
        _add(record, 'Duration', end - start)
        for i in range(start, end):
            levels = _blocks(frames[i], i, v4)
            for name in ('Level6', 'Level11', 'Level254'):
                if levels.get(name) != base.get(name):
                    _reject('Track-global metadata changes within stream', frame=i, level=name)
            if i == start:
                defaults = levels
                node = shot
            elif levels != defaults:
                node = _add(shot, 'Frame')
                if not v4:
                    _add(node, 'UniqueID', uid(f'frame-{i}'))
                _add(node, 'EditOffset', i - start)
                edits += 1
            else:
                continue
            aspect = _aspect(levels['Level5'], width, height, i)
            _dynamic(node, v4, sep, levels, canvas, aspect, i,
                     i == start or levels.get('Level9') != defaults.get('Level9'))
    ET.indent(root)
    data = ET.tostring(root, encoding='utf-8', xml_declaration=True)
    ET.fromstring(data)  # Also reject invalid XML control characters in a title.
    return data, dict(cm_version='V40' if v4 else 'V29', xml_version=version,
                      frames=len(frames), shots=len(cuts), shot_starts=cuts, frame_edits=edits,
                      levels=sorted(int(k[5:]) for k in base), canvas=[width, height], fps=str(fps),
                      color_source=color_source, mastering_primaries=list(gamut))


def _diff(a, b, path):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys()):
            if key not in a or key not in b:
                yield dict(path=path + [key], missing='before' if key not in a else 'after')
            else:
                yield from _diff(a[key], b[key], path + [key])
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            yield dict(path=path + ['length'], before=len(a), after=len(b))
        for index, (x, y) in enumerate(zip(a, b)):
            yield from _diff(x, y, path + [index])
    elif type(a) is not type(b) or a != b:
        yield dict(path=path, before=a, after=b)


def _display_data(frame):
    # libdovi's default Level11 follows Level254. Explicitly writing any
    # CMv4.0 level sorts the blocks and changes the CRC even if all values match.
    dm = frame['vdr_dm_data'].copy()
    for name in ('cmv29_metadata', 'cmv40_metadata'):
        if dm.get(name):
            blocks = dm[name]['ext_metadata_blocks']
            dm[name] = dict(dm[name], ext_metadata_blocks=sorted(blocks, key=lambda b: next(iter(b))))
    return dm


def compare(before, after):
    """Compare every parsed field, including RPU mapping, ordering and CRC."""
    changes = []
    count = 0
    if not before or not after or any(not f.get('vdr_dm_data') for seq in (before, after) for f in seq):
        raise Failure('DOVI_XML_INVALID', 'dovi_xml', 'Comparison requires two decoded RPU sequences')
    metadata_equal = len(before) == len(after) and all(
        _display_data(a) == _display_data(b) for a, b in zip(before, after))
    for change in _diff(before, after, []):
        count += 1
        if len(changes) < 64:
            changes.append(change)
    return dict(equal=count == 0, metadata_equal=metadata_equal,
                frames=len(before), reimported_frames=len(after), change_count=count,
                changes=changes, changes_truncated=count > len(changes))


# Import preflight. libdovi intentionally reads just the first output and
# selected metadata levels, and its XML parser clamps L1 on ingest.
def _require(ok, message, code='DOVI_XML_INVALID', **context):
    if not ok:
        raise Failure(code, 'dovi_generate', message, **context)


def _text(element, name):
    nodes = element.findall(name)
    _require(len(nodes) == 1 and nodes[0].text and not len(nodes[0]),
             f'Expected one {name} in {element.tag}')
    return nodes[0].text


def _read_input(path):
    with Path(path).open('rb') as source:
        raw = source.read(16_000_001)
    _require(len(raw) <= 16_000_000, 'XML exceeds 16 MB')
    text = raw.decode('utf-8-sig')
    _require(not re.search(r'<!\s*(?:DOCTYPE|ENTITY)|<\?(?!xml\s)|\x00', text, re.I),
             'Unsafe XML declaration')
    if text.startswith('<?xml'):
        declaration = text.partition('?>')[0]
        _require(re.search(r'''version\s*=\s*["']1\.0["']''', declaration)
                 and not re.search(r'''encoding\s*=\s*["'](?!utf-8["'])''', declaration, re.I),
                 'Expected XML 1.0 encoded as UTF-8')
    root = ET.fromstring(text)
    for node in root.iter():
        node.tag = node.tag.rsplit('}', 1)[-1]
        if node.tag in ('Level2', 'Level8', 'L2Trim', 'L8Trim', 'Trim', 'TrimPass') or (
                node.get('level') in ('2', '8')):
            label = 'Level' + node.get('level') if node.get('level') in ('2', '8') else node.tag
            raise Failure('DOLBY_TRIM_HOST_UNAVAILABLE', 'dovi_generate',
                          f'{label} artistic trims (PENDING LICENSE)', level=label)
    _require(root.tag == 'DolbyLabsMDF', 'Expected DolbyLabsMDF root')
    versions = root.findall('Version')
    _require(len(versions) + int('version' in root.attrib) == 1, 'Expected one DVMD version')
    version = root.get('version') or root.findtext('Version')
    _require(version in ('2.0.5', '4.0.2', '5.0.0', '5.1.0'), f'Unsupported DVMD version {version}')
    return root, version != '2.0.5'


def _levels(root, v4):
    allowed = _CMV40 if v4 else _CMV29
    found = {}
    unsupported = set()
    for node in root.iter():
        attr = node.get('level')
        if attr == '0' and node.tag in ('DVGlobalData', 'Characteristics', 'MasteringDisplay', 'TargetDisplay'):
            continue
        if node.tag.startswith('Level'):
            name = node.tag
        elif attr is not None:
            name = 'Level' + attr
        else:
            continue
        if name not in allowed or (attr is not None and name != 'Level' + attr):
            unsupported.add(name if attr is None or name == 'Level' + attr else f'{name} level={attr}')
        elif name in ('Level1', 'Level3', 'Level5', 'Level9'):
            if not attr or node.tag != (name if v4 else 'DolbyEDR'):
                unsupported.add(f'{name} in {node.tag} level={attr}')
        elif node.tag != name:
            unsupported.add(f'{name} in {node.tag}')
        found[node] = name
    _require(not unsupported, 'Unsupported XML metadata: ' + ', '.join(sorted(unsupported)),
             'DOVI_XML_LEVEL', levels=sorted(unsupported))
    return found


def _validate_rate(track, fps):
    items = track.findall('Rate') + track.findall('EditRate')
    _require(len(items) == 1, 'Expected one edit rate on the video track', 'DOVI_RATE')
    node = items[0]
    fields = ([_text(node, 'n'), _text(node, 'd')] if len(node)
              else (node.text or '').split())
    _require(len(fields) == 2 and all(re.fullmatch('[0-9]+', x) and int(x) > 0 for x in fields),
             'Expected positive integer edit rate numerator and denominator', 'DOVI_RATE')
    rate = Fraction(*map(int, fields))
    _require(rate == Fraction(str(fps)), 'XML edit rate mismatch', 'DOVI_RATE',
             expected=str(fps), actual=str(rate))


def _numbers(node, field, count, v4):
    parts = _text(node, field).split(' ' if v4 else ',')
    _require(len(parts) == count and all(x and x == x.strip() for x in parts),
             f'Expected {count} values in {field}')
    values = [float(x) for x in parts]
    _require(all(math.isfinite(x) for x in values), f'Non-finite {field}')
    return values


def _validate_dynamic(parent, levels, v4, position, span, adjustments):
    path = 'PluginNode/DVDynamicData' if v4 else 'PluginNode'
    groups = parent.findall(path)
    _require(len(groups) == 1, f'Expected one {path} in {parent.tag}', frame=position)
    seen = set()
    for node in groups[0]:
        name = levels.pop(node, None)
        _require(name in ('Level1', 'Level3', 'Level5', 'Level9') and name not in seen,
                 f'Duplicate or unsupported {name or node.tag} in {parent.tag}',
                 'DOVI_XML_LEVEL', frame=position)
        seen.add(name)
        fields = {'Level1': {'ImageCharacter'}, 'Level3': {'L1Offset'}, 'Level5': {'AspectRatios'},
                  'Level9': {'SourceColorPrimary', 'SourceColorModel'}}[name]
        ignored = [child.tag for child in node if child.tag not in fields]
        _require(not ignored, f'Unsupported {name} fields {ignored}', 'DOVI_XML_LEVEL', frame=position)
        if name == 'Level1':
            signal = _numbers(node, 'ImageCharacter', 3, v4)
            _require(all(0 <= x <= 1 for x in signal), 'ImageCharacter must use normalized PQ', frame=position)
            # Match Rust f32 multiplication and positive half-up rounding exactly.
            lo, avg, hi = [math.floor(c_float(c_float(x).value * 4095).value + .5) for x in signal]
            peak = max(2081, hi)
            mean = min(peak - 1, max(1229 if v4 else 819, avg))
            if (lo, avg, hi) != (min(lo, 12), mean, peak):
                adjustments.append(dict(frame=position, duration=span, scope=parent.tag, level=1,
                    reason='libdovi L1 bounds', input=dict(min_pq=lo, avg_pq=avg, max_pq=hi),
                    effective=dict(min_pq=min(lo, 12), avg_pq=mean, max_pq=peak)))
        elif name == 'Level3':
            offsets = _numbers(node, 'L1Offset', 3, v4)
            _require(all(-1 <= x < 1 for x in offsets), 'Invalid L1Offset', frame=position)
        elif name == 'Level5':
            _require(min(_numbers(node, 'AspectRatios', 2, v4)) > 0, 'Invalid Level5 aspect ratios')
        elif name == 'Level9':
            _numbers(node, 'SourceColorPrimary', 8, v4)
    _require(seen and (parent.tag != 'Shot' or 'Level1' in seen),
             f'Missing dynamic metadata in {parent.tag}', frame=position)


def _validate_track(root, levels, v4, p):
    outputs = root.findall('.//Output')
    tracks = root.findall('.//Video/Track')
    _require(len(outputs) == len(root.findall('.//Video')) == len(tracks) == 1
             and outputs[0].find('Video/Track') is tracks[0],
             'Expected one output with a single video track')
    output, track = outputs[0], tracks[0]
    _require(output.findtext('NumberVideoTracks', '1') == '1', 'Expected one video track')
    _validate_rate(track, p['fps'])
    for key in ('ColorEncoding', 'MasteringDisplay'):
        _require(len(root.findall('.//' + key)) <= 1, f'Duplicate {key}')
    for display in track.iter('MasteringDisplay'):
        for field, high in [('MinimumBrightness', 6.5535), ('PeakBrightness', 10000)]:
            if display.find(field) is not None:
                value = float(_text(display, field))
                _require(0 <= value <= high, f'Invalid mastering display {field}')
    for key in ('CanvasAspectRatio', 'ImageAspectRatio'):
        if output.find(key) is not None:
            value = float(_text(output, key))
            _require(math.isfinite(value) and value > 0, f'Invalid {key}')
    for name, fields in [('Level6', ('MaxCLL', 'MaxFALL')), ('Level11', ('ContentType', 'IntendedWhitePoint')),
                         ('Level254', ('DMMode', 'DMVersion'))]:
        path = name if name == 'Level6' else 'PluginNode/' + name
        nodes = track.findall(path)
        _require(len(nodes) <= 1, f'Duplicate track-global {name}', 'DOVI_XML_LEVEL')
        if nodes:
            node = nodes[0]
            levels.pop(node)
            for field in fields:
                value = float(_text(node, field))
                _require(0 <= value <= {'Level6': 65535, 'Level11': 15, 'Level254': 255}[name]
                         and (name == 'Level6' or value.is_integer()), f'Invalid {name} {field}')
            unknown = [child.tag for child in node if child.tag not in fields
                       and not (name == 'Level254' and child.tag == 'CMVersion')]
            _require(not unknown, f'Unsupported {name} fields {unknown}', 'DOVI_XML_LEVEL')
    shots = track.findall('Shot')
    _require(shots and len(shots) == len(root.findall('.//Shot')), 'Missing or misplaced Shot')
    adjustments = []
    origin = None
    cursor = 0
    for shot in shots:
        _text(shot, 'UniqueID')
        _require(len(shot.findall('Record')) == 1, 'Expected one Record per Shot')
        start = int(_text(shot, 'Record/In'))
        duration = int(_text(shot, 'Record/Duration'))
        if origin is None:
            origin = start
        _require(start >= 0 and start == origin + cursor and duration > 0,
                 'Shot records must be contiguous and positive', 'DOVI_FRAME_RANGE', frame=cursor)
        _validate_dynamic(shot, levels, v4, cursor, duration, adjustments)
        used = set()
        for frame in shot.findall('Frame'):
            offset = int(_text(frame, 'EditOffset'))
            _require(0 <= offset < duration and offset not in used,
                     'Duplicate or out-of-shot frame edit', 'DOVI_FRAME_RANGE', frame=cursor + offset)
            used.add(offset)
            _validate_dynamic(frame, levels, v4, cursor + offset, 1, adjustments)
        cursor += duration
    _require(cursor == p['frames'], 'XML duration differs from project', 'DOVI_FRAME_COUNT',
             expected=p['frames'], actual=cursor)
    _require(not levels, 'Misplaced XML metadata: ' + ', '.join(sorted(set(levels.values()))),
             'DOVI_XML_LEVEL', levels=sorted(set(levels.values())))
    return adjustments


def validate_input(path, p):
    """Validate DVMD before native import and identify L1 values libdovi will clamp."""
    try:
        root, v4 = _read_input(path)
        changes = _validate_track(root, _levels(root, v4), v4, p)
        spec = dict(xml=str(path), width=p['width'], height=p['height'], frames=p['frames'])
        if changes:
            spec['xml_adjustments'] = changes
        return spec
    except Failure:
        raise
    except (ET.ParseError, KeyError, ValueError, TypeError, ArithmeticError, OSError) as exc:
        raise Failure('DOVI_XML_INVALID', 'dovi_generate', f'Invalid XML input: {exc}') from exc
