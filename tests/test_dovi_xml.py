"""Exercise CutForge's DVMD writer through an independent native dovi_tool."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

from cutforge import dovi_native, dovi_xml, trust


_BUNDLED = Path(dovi_xml.__file__).with_name('_native') / 'dovi_tool'
_CLI = os.environ.get('CUTFORGE_DOVI_TOOL') or (_BUNDLED if _BUNDLED.is_file() else shutil.which('dovi_tool'))


def _config(cm, explicit=True):
    def l1(minimum, mean, maximum):
        return {'Level1': dict(min_pq=minimum, avg_pq=mean, max_pq=maximum)}

    config = dict(cm_version=cm, length=5, profile='8.1',
                  level6=dict(max_display_mastering_luminance=1000, min_display_mastering_luminance=50,
                              max_content_light_level=650, max_frame_average_light_level=42),
                  level5=dict(active_area_left_offset=0, active_area_right_offset=0,
                              active_area_top_offset=10, active_area_bottom_offset=11),
                  shots=[dict(start=0, duration=3, metadata_blocks=[l1(3, 1347, 2240)],
                              frame_edits=[dict(edit_offset=1, metadata_blocks=[l1(8, 1782, 3066)])]),
                         dict(start=3, duration=2, metadata_blocks=[l1(2, 1311, 2437)])])
    if cm == 'V40' and explicit:
        config['default_metadata_blocks'] = [
            dict(Level9=dict(length=1, source_primary_index=0)),
            dict(Level11=dict(content_type=2, whitepoint=0, reference_mode_flag=False,
                              reserved_byte2=0, reserved_byte3=0))]
        config['shots'][1]['metadata_blocks'].append(dict(Level3=dict(
            min_pq_offset=2051, avg_pq_offset=2027, max_pq_offset=2195)))
    return config


@unittest.skipUnless(_CLI, 'Install dovi_tool to exercise native XML reimport')
class XmlRoundTrip(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name)

    def _generate(self, stem, *options):
        def cli(*args):
            subprocess.run([_CLI, *args], check=True, cwd=self.path, stdout=subprocess.PIPE)

        cli('generate', *options, '-o', stem + '.bin')
        cli('export', '-i', stem + '.bin', '-d', 'all=' + stem + '.json')
        return json.loads((self.path / (stem + '.json')).read_text())

    def _original(self, version, explicit=True):
        (self.path / 'config.json').write_text(json.dumps(_config(version, explicit)))
        return self._generate('source', '-j', 'config.json')

    def _roundtrip(self, version, explicit=True):
        original = self._original(version, explicit)
        options = dict(width=320, height=180, fps='24000/1001',
                       title='A & B <1>', mastering_primary_index=0)
        xml, report = dovi_xml.export(original, **options)
        self.assertEqual((xml, report), dovi_xml.export(original, **options))
        self.assertEqual(report['cm_version'], version)
        self.assertEqual(report['shot_starts'], [0, 3])
        self.assertEqual(report['frame_edits'], 1)
        root = ET.fromstring(xml)
        self.assertEqual(root.findtext('.//{*}Frame/{*}EditOffset'), '1')
        self.assertEqual(root.findtext('.//{*}Level6/{*}MaxCLL'), '650')
        if version == 'V40':
            self.assertEqual(root.findtext('.//{*}EditRate'), '24000 1001')
            self.assertEqual(root.findtext('.//{*}ColorEncoding/{*}Primaries/{*}Red'), '0.708 0.292')
            self.assertEqual(root.findtext('.//{*}MasteringDisplay/{*}Primaries/{*}Red'), '0.68 0.32')
        else:
            self.assertEqual(root.findtext('.//Rate/d'), '1001')
            self.assertEqual(root.findtext('.//MasteringDisplay/Primaries/Red'), '0.68,0.32')
        (self.path / 'out.xml').write_bytes(xml)
        spec = dovi_xml.validate_input(self.path / 'out.xml', dict(options, frames=5))
        self.assertEqual(spec, dict(xml=str(self.path / 'out.xml'), width=320, height=180, frames=5))
        fresh = self._generate('fresh', '--xml', 'out.xml', '--canvas-width', '320', '--canvas-height', '180')
        comparison = dovi_xml.compare(original, fresh)
        self.assertTrue(comparison['metadata_equal'], comparison)
        return comparison

    def test_v29_and_v40_identical_binary(self):
        for cm in ('V29', 'V40'):
            with self.subTest(cm=cm):
                report = self._roundtrip(cm)
                self.assertTrue(report['equal'], report)
                self.assertEqual((self.path / 'source.bin').read_bytes(), (self.path / 'fresh.bin').read_bytes())

    def test_default_v40_block_order_and_crc_visible(self):
        report = self._roundtrip('V40', explicit=False)
        self.assertFalse(report['equal'])
        self.assertTrue(any('rpu_data_crc32' in c['path'] for c in report['changes']))

    @unittest.skipUnless(dovi_native.LIB.is_file(), 'Build the libdovi bridge for native parity')
    def test_native_generation_and_reimport(self):
        for cm in ('V40', 'V29'):
            with self.subTest(cm=cm):
                source = self.path / (cm + '.bin')
                dovi_native.generate(dict(config=_config(cm), frames=5), source)
                original = dovi_native.verify(source, self.path, 'dovi_xml', expected=5)
                xml, _ = dovi_xml.export(original, 320, 180, '24000/1001', mastering_primary_index=0)
                path = source.with_suffix('.xml')
                path.write_bytes(xml)
                imported = self.path / (cm + '-import.bin')
                dovi_native.generate(dict(xml=str(path), width=320, height=180, frames=5), imported)
                fresh = dovi_native.verify(imported, self.path, 'dovi_xml', expected=5)
                self.assertTrue(dovi_xml.compare(original, fresh)['equal'])
                self.assertEqual(source.read_bytes(), imported.read_bytes())

    def test_lost_frame_or_single_value_fails_comparison(self):
        data = self._original('V40')
        damaged = deepcopy(data)
        damaged[1]['vdr_dm_data']['cmv29_metadata']['ext_metadata_blocks'][0]['Level1']['avg_pq'] += 1
        report = dovi_xml.compare(data, damaged)
        self.assertFalse(report['metadata_equal'])
        self.assertEqual(report['changes'][0]['path'][-2:], ['Level1', 'avg_pq'])
        self.assertFalse(dovi_xml.compare(data, data[:-1])['metadata_equal'])

    def test_lossy_metadata_refused(self):
        data = self._original('V40')
        for level, field, value in [('Level1', 'min_pq', 13), ('Level5', 'active_area_left_offset', 3),
                                    ('Level6', 'max_content_light_level', 5),
                                    ('Level11', 'reference_mode_flag', True)]:
            with self.subTest(level=level):
                changed = deepcopy(data)
                dm = changed[2]['vdr_dm_data']
                for key in ('cmv29_metadata', 'cmv40_metadata'):
                    for block in dm[key]['ext_metadata_blocks']:
                        if level in block:
                            block[level][field] = value
                with self.assertRaises(trust.Failure) as failure:
                    dovi_xml.export(changed, 320, 180, 24)
                self.assertEqual(failure.exception.detail['operation'], 'dovi_xml')
                self.assertEqual(failure.exception.detail['code'], 'DOVI_XML_UNREPRESENTABLE')
                self.assertEqual(failure.exception.detail['frame'], 2)

    def test_invalid_title_and_mismatched_display(self):
        data = self._original('V40')
        for opts in (dict(title='bad\x01title'), dict(mastering_primary_index=2)):
            with self.assertRaises(trust.Failure) as failure:
                dovi_xml.export(data, 320, 180, 24, **opts)
            self.assertEqual(failure.exception.detail['operation'], 'dovi_xml')

    def _input(self, cm='V40'):
        xml, _ = dovi_xml.export(self._original(cm), 320, 180, '24000/1001')
        return xml.decode()

    def _preflight(self, xml, **updates):
        path = self.path / 'input.xml'
        path.write_text(xml)
        project = dict(width=320, height=180, fps='24000/1001', frames=5)
        project.update(updates)
        return dovi_xml.validate_input(path, project)

    def _fails(self, xml, code, **updates):
        with self.assertRaises(trust.Failure) as caught:
            self._preflight(xml, **updates)
        detail = caught.exception.detail
        self.assertEqual(detail['operation'], 'dovi_generate')
        self.assertEqual(detail['code'], code)
        return detail

    def test_preflight_rejects_unsafe_and_ignored_xml(self):
        xml = self._input()
        for declaration in ('<!DOCTYPE DolbyLabsMDF>', '<!ENTITY e "test">',
                            '<?xml-stylesheet type="text/xsl" href="file.xsl"?>'):
            self._fails(xml.replace('<DolbyLabsMDF', declaration + '<DolbyLabsMDF'), 'DOVI_XML_INVALID')
        self._fails(xml.replace("encoding='utf-8'", "encoding='iso-8859-1'"), 'DOVI_XML_INVALID')
        self._fails(xml.replace('<Output>', '<Output/><Output>'), 'DOVI_XML_INVALID')
        for level in (2, 8, 4, 10, 255):
            extra = f'<Level{level} level="{level}"/>'
            code = 'DOLBY_TRIM_HOST_UNAVAILABLE' if level in (2, 8) else 'DOVI_XML_LEVEL'
            result = self._fails(xml.replace('<DVDynamicData>', '<DVDynamicData>' + extra), code)
            self.assertIn(f'Level{level}', result['message'])
        self._fails(xml.replace('level="1"', 'level="3"'), 'DOVI_XML_LEVEL')
        self._fails(xml.replace('<ImageCharacter>', '<ImageCharacter>NaN '), 'DOVI_XML_INVALID')
        legacy = self._input('V29')
        self._fails(legacy.replace('DolbyEDR level="1"', 'DolbyEDR level="2"'),
                    'DOLBY_TRIM_HOST_UNAVAILABLE')

    def test_preflight_timecode_and_edit_offsets(self):
        for version in ('V29', 'V40'):
            xml = self._input(version)
            self._fails(xml, 'DOVI_RATE', fps=24)
            self._fails(xml, 'DOVI_FRAME_COUNT', frames=6)
            self._fails(xml.replace('<In>3</In>', '<In>4</In>'), 'DOVI_FRAME_RANGE')
            self._fails(xml.replace('<EditOffset>1</EditOffset>', '<EditOffset>3</EditOffset>'),
                        'DOVI_FRAME_RANGE')

    @unittest.skipUnless(dovi_native.LIB.is_file(), 'Build libdovi for L1 import readback')
    def test_nonzero_record_origin_and_l1_adjustment_evidence(self):
        xml = self._input().replace('<In>0</In>', '<In>86400</In>').replace('<In>3</In>', '<In>86403</In>')
        root = ET.fromstring(xml)
        root.find('.//{*}ImageCharacter').text = '0.1 0.2 0.5'
        spec = self._preflight(ET.tostring(root, encoding='unicode'))
        change, = spec['xml_adjustments']
        self.assertEqual(change['frame'], 0)
        self.assertEqual(change['input'], dict(min_pq=410, avg_pq=819, max_pq=2048))
        self.assertEqual(change['effective'], dict(min_pq=12, avg_pq=1229, max_pq=2081))
        binary = self.path / 'adjusted.bin'
        dovi_native.generate(spec, binary)
        first = dovi_native.verify(binary, self.path, 'dovi_generate', 5)[0]
        self.assertEqual(first['vdr_dm_data']['cmv29_metadata']['ext_metadata_blocks'][0]['Level1'],
                         change['effective'])
