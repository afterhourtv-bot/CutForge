"""Analytic color fixtures, with an optional independent OpenColorIO comparison."""
from importlib.util import find_spec
import itertools
import os
import subprocess
from pathlib import Path
import tempfile
import unittest

import numpy as np

from cutforge.floatgrade import (
    CDL, apply_cdl, apply_cube, load_cdl, load_cube, validate_cdl, validate_lut,
)


def correction(name, slope="1 1 1", offset="0 0 0", power="1 1 1", saturation="1"):
    ident = f' id="{name}"' if name else ""
    return (f"<ColorCorrection{ident}><SOPNode><Slope>{slope}</Slope>"
            f"<Offset>{offset}</Offset><Power>{power}</Power></SOPNode>"
            f"<SatNode><Saturation>{saturation}</Saturation></SatNode></ColorCorrection>")


def lattice(fn=lambda r, g, b: (r, g, b)):
    # Explicit .cube ordering, red changes fastest.
    return "\n".join(" ".join(map(str, fn(r, g, b)))
                     for b in (0, 1) for g in (0, 1) for r in (0, 1)) + "\n"


class ColorFixtures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, text, suffix=".cube"):
        path = self.root / ("fixture" + suffix)
        path.write_text(text, encoding="utf-8")
        return path


class ForwardCDL(ColorFixtures):
    def test_unclamped_negatives_and_extended_highlights(self):
        rgb = np.array([-.25, .0625, 2.0], np.float32)
        params = dict(slope=[3, 2, .5], offset=[.25, .125, .5], power=[.5, .5, 2])
        extended = validate_cdl(dict(params, op="cdl", style="no_clamp"), {})
        np.testing.assert_allclose(apply_cdl(rgb, extended), [-.5, .5, 2.25])
        np.testing.assert_allclose(apply_cdl(rgb, CDL(**params)), [0, .5, 1])
        np.testing.assert_array_equal(rgb, [-.25, .0625, 2.0])

    def test_clamp_before_luma_and_after_saturation(self):
        rgb = np.array([[-1, 2, .25]], np.float32)
        luma = .7152 + .25 * .0722
        np.testing.assert_allclose(apply_cdl(rgb, CDL(saturation=0)), luma, atol=1e-7)
        np.testing.assert_allclose(apply_cdl(rgb, CDL(saturation=2)), [[0, 1, 0]])
        original = -.2126 + 2 * .7152 + .25 * .0722
        actual = apply_cdl(rgb, CDL(saturation=.4, style="no_clamp"))
        np.testing.assert_allclose(actual, original + .4 * (rgb - original), atol=2e-7)

    def test_iso_luma_and_zero_slope(self):
        rgb = np.eye(3, dtype=np.float32)
        expected = np.array([.2126, .7152, .0722])[:, None].repeat(3, axis=1)
        np.testing.assert_allclose(apply_cdl(rgb, CDL(saturation=0)), expected, atol=1e-7)
        actual = apply_cdl(rgb, CDL(slope=[0]*3, offset=[.1]*3))
        np.testing.assert_allclose(actual, .1)

    def test_identity_on_strided_superwhite(self):
        rng = np.random.default_rng(3201)
        rgba = rng.uniform(-.25, 1.8, (199, 366, 4)).astype(np.float32)
        rgb = rgba[:, :, :3]
        out = apply_cdl(rgb, CDL(style="no_clamp"))
        self.assertEqual(out.dtype, np.float32)
        self.assertFalse(np.shares_memory(rgba, out))
        np.testing.assert_array_equal(out, rgb)

    def test_single_cc_and_namespace_collection(self):
        amber = correction("amber", slope="1.2  1.0\t.9", offset="0 -.03 2e-3", saturation=".7")
        expected = CDL([1.2, 1, .9], [0, -.03, .002], saturation=.7)
        self.assertEqual(load_cdl(self.write(amber, ".cc")), expected)
        xml = ('<ColorCorrectionCollection xmlns="urn:ASC:CDL:v1.2">'
               + correction("neutral") + amber + "</ColorCorrectionCollection>")
        path = self.write(xml, ".ccc")
        with self.assertRaises(ValueError):
            load_cdl(path)
        with self.assertRaises(ValueError):
            load_cdl(path, "missing")
        node = {"op": "cdl", "asset": "grade", "id": "amber"}
        self.assertEqual(validate_cdl(node, {"grade": path}), expected)
        self.assertEqual(load_cdl(path, "neutral", "no_clamp"), CDL(style="no_clamp"))

    def test_color_decision_list(self):
        xml = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<ColorDecisionList xmlns="urn:ASC:CDL:v1.2"><ColorDecision>'
               + correction("shot_1", power="2 .5 1") + "</ColorDecision></ColorDecisionList>")
        path = self.write(xml, ".cdl")
        self.assertEqual(load_cdl(path), CDL(power=[2, .5, 1]))

    def test_invalid_corrections(self):
        cases = [
            {"power": [0, 1, 1]}, {"slope": [-1, 0, 1]}, {"offset": [1, 2]},
            {"saturation": -1}, {"slope": True}, {"power": [True, 1, 1]},
            {"style": "inverse"}, {"slope": [1, float("inf"), 1]},
            {"offset": [1, 2, float("nan")]}, {"power": [1e-50, 1, 1]},
            {"offset": [1, 2, 10**80]}, {"asset": "x", "saturation": .2},
            {"id": "without_asset"}, {"sat": 1}, {"asset": "not_available"},
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                validate_cdl(case, {})
        with self.assertRaises(ValueError):
            apply_cdl(np.array([1., 1., 4.]), CDL(power=[1, 1, 1000], style="no_clamp"))

    def test_unsafe_or_incomplete_xml(self):
        cc = correction("a")
        invalid = [
            "<broken/>", "<ColorCorrection>", cc.replace("Slope", "Bogus"),
            correction("a", slope="1 2 inf"), correction("a", power="1 2 0"),
            correction("a", saturation="1 1"), correction("a", offset=".2 -0.1 NaN"),
            "<ColorCorrectionCollection>" + cc + cc + "</ColorCorrectionCollection>",
            "<ColorDecisionList><ColorDecision><ColorCorrectionRef ref='x'/>"
            "</ColorDecision></ColorDecisionList>",
            '<!DOCTYPE test [<!ENTITY x "1">]>' + cc,
            cc.replace("</SOPNode>", "<Slope>1 1 1</Slope></SOPNode>"),
        ]
        for xml in invalid:
            with self.subTest(xml=xml), self.assertRaises(ValueError):
                load_cdl(self.write(xml, ".cc"))


class CubeInterpolation(ColorFixtures):
    def test_six_tetrahedra_edges_diagonal_and_all_vertices(self):
        path = self.write('TITLE "Pairwise products"\nLUT_3D_SIZE 2\n'
                          + lattice(lambda r, g, b: (r*g, g*b, b*r)))
        lut = validate_lut({"op": "lut", "asset": "x"}, {"x": path})
        samples = list(itertools.permutations((.125, .5, .875)))
        samples.extend(itertools.product((0, .25, .5, 1), repeat=3))
        rgb = np.array(samples, np.float32)
        # On this lattice, tetrahedral interpolation of each binary product
        # equals the smaller of its two inputs. Trilinear gives their product.
        paired = np.roll(rgb, -1, axis=1)
        np.testing.assert_allclose(apply_cube(rgb, lut), np.minimum(rgb, paired), atol=1e-7)
        np.testing.assert_allclose(apply_cube(rgb, lut, "trilinear"), rgb * paired, atol=1e-7)

    def test_domain_axis_order_and_unclipped_values(self):
        path = self.write("LUT_3D_SIZE 2\nDOMAIN_MIN -1 0 -2\nDOMAIN_MAX 3 2 4\n"
                          + lattice(lambda r, g, b: (b - .5, 2*r, 3*g)))
        rgb = np.array([[-1, 1, 1], [4, -1, 10], [0, 2, -2]], np.float32)
        expected = [[0, 0, 1.5], [.5, 2, 0], [-.5, .5, 3]]
        for method in ("tetrahedral", "trilinear"):
            np.testing.assert_allclose(apply_cube(rgb, load_cube(path), method), expected)

    def test_combined_shaper_uses_each_channel_independently(self):
        path = self.write("# leading 1D shaper\nLUT_1D_SIZE 3\nLUT_1D_INPUT_RANGE -1 1\n"
                          "LUT_3D_SIZE 2\nLUT_3D_INPUT_RANGE 0 2\n"
                          "0 0 0\n.2 1 1.8\n2 2 2 # white\n" + lattice())
        rgb = np.array([[-.5, 0., .5], [2., -2., 0.]])
        expected = [[.05, .5, .95], [1, 0, .9]]
        np.testing.assert_allclose(apply_cube(rgb, load_cube(path)), expected, atol=1e-7)

    def test_precision_and_block_boundaries(self):
        rng = np.random.default_rng(866)
        rgba = rng.uniform(size=(290, 310, 4)).astype(np.float32)
        rgb = rgba[..., :3]
        path = self.root / "identity.cube"
        entries = [(r/4, g/4, b/4) for b, g, r in itertools.product(range(5), repeat=3)]
        np.savetxt(path, entries, header="LUT_3D_SIZE 5", comments="")
        actual = apply_cube(rgb, load_cube(path))
        self.assertEqual(actual.dtype, np.float32)
        self.assertFalse(np.shares_memory(actual, rgb))
        np.testing.assert_array_equal(actual, rgb)

    def test_cache_invalidation_and_readonly_tables(self):
        path = self.write("LUT_3D_SIZE 2\n" + lattice())
        old = load_cube(path)
        self.assertIs(old, load_cube(path))
        with self.assertRaises(ValueError):
            old.data[1, 0] = 9
        path.write_text("# edited\nLUT_3D_SIZE 2\n" + lattice(lambda r, g, b: (b, g, r)))
        self.assertIsNot(old, load_cube(path))
        np.testing.assert_allclose(apply_cube(np.array([1., 0., 0.]), load_cube(path)), [0, 0, 1])

    def test_invalid_cube_headers_values_and_samples(self):
        valid = "LUT_3D_SIZE 2\n" + lattice()
        invalid = [
            "LUT_3D_SIZE 1\n0 0 0", "LUT_3D_SIZE 513\n0 0 0", "LUT_1D_SIZE 2\n0 0 0\n1 1 1",
            "LUT_3D_SIZE 2\n" + valid, "DOMAIN_MIN 1 1 1\n" + valid,
            "LUT_3D_INPUT_RANGE 0 0\n" + valid, "LUT_1D_INPUT_RANGE 0 1\n" + valid,
            "DOMAIN_MIN 0 0 0\nLUT_3D_INPUT_RANGE -1 1\n" + valid,
            valid.replace("0 0 0", "NaN 0 0"), valid.replace("0 0 0", "1e44 0 0"),
            valid.replace("0 0 0", "0 0"), valid + "1 0 1\n", valid[:-7],
        ]
        for text in invalid:
            with self.subTest(data=text), self.assertRaises(ValueError):
                load_cube(self.write(text))
        path = self.write(valid)
        with self.assertRaises(ValueError):
            validate_lut({"asset": "a", "interpolation": "linear"}, {"a": path})
        for array in (np.zeros((2, 4)), np.array([0, 0, 0]), np.array([0., 1., np.nan])):
            with self.assertRaises(ValueError):
                apply_cube(array, load_cube(path))

    @unittest.skipUnless(find_spec("PyOpenColorIO") or os.getenv("CUTFORGE_OCIO_PYTHON"), "Optional OpenColorIO reference unavailable")
    def test_opencolorio_reference(self):
        if not find_spec("PyOpenColorIO"):
            # Run the same assertion in the isolated Python selected for the OCIO worker.
            cmd = "import sys,runpy; sys.path.insert(0,sys.argv[1]); sys.argv=sys.argv[2:]; runpy.run_path(sys.argv[0],run_name='__main__')"
            binary = os.environ["CUTFORGE_OCIO_PYTHON"]
            subprocess.run([binary, "-I", "-c", cmd, str(Path(__file__).resolve().parents[1]),
                            str(Path(__file__).resolve()), "CubeInterpolation.test_opencolorio_reference"],
                           check=True, env={k:v for k,v in os.environ.items() if k!="CUTFORGE_OCIO_PYTHON"})
            return
        import PyOpenColorIO as ocio
        raw = ocio.Config.CreateRaw()
        rng = np.random.default_rng(78102)
        rgb = rng.uniform(-1, 2, (2048, 3)).astype(np.float32)
        grid = rng.uniform(-.1, 1.5, (6, 6, 6, 3)).astype(np.float32)
        path = self.root / "random.cube"
        np.savetxt(path, grid.reshape(-1, 3), header="LUT_3D_SIZE 6", comments="")
        for mode, style in (("v1.2", ocio.CDL_ASC), ("no_clamp", ocio.CDL_NO_CLAMP)):
            cdl = CDL([1.05, .92, 1.25], [-.1, .3, -.05], [1.2, .8, 1.1], 1.3, mode)
            ref = ocio.CDLTransform()
            ref.setStyle(style)
            ref.setSlope(cdl.slope)
            ref.setOffset(cdl.offset)
            ref.setPower(cdl.power)
            ref.setSat(cdl.saturation)
            processor = raw.getProcessor(ref).getDefaultCPUProcessor()
            expected = np.array([processor.applyRGB(p) for p in rgb.tolist()])
            np.testing.assert_allclose(apply_cdl(rgb, cdl), expected, rtol=0, atol=5e-5)
        for method, interpolation in (("tetrahedral", ocio.INTERP_TETRAHEDRAL),
                                      ("trilinear", ocio.INTERP_LINEAR)):
            ref = ocio.Lut3DTransform(6)
            ref.setInterpolation(interpolation)
            for b, g, r in itertools.product(range(6), repeat=3):
                ref.setValue(r, g, b, *grid[b, g, r].tolist())
            processor = raw.getProcessor(ref).getDefaultCPUProcessor()
            expected = np.array([processor.applyRGB(p) for p in rgb.tolist()])
            np.testing.assert_allclose(apply_cube(rgb, load_cube(path), method), expected,
                                       rtol=0, atol=1e-6)


if __name__ == "__main__":
    unittest.main()
