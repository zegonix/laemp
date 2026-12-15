import _paths  # noqa: F401
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
import geom  # noqa: E402
import inter  # noqa: E402
from inter import BlockGeom  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import KeepApart, Source  # noqa: E402

SRC = Source("heuristic", "test")


def poly(points):
    ps = pn.SHAPE_POLY_SET()
    ol = pn.SHAPE_LINE_CHAIN()
    for x, y in points:
        ol.Append(testing._vec(x, y))
    ol.SetClosed(True)
    ps.AddOutline(ol)
    return ps


def rect_poly(x0, y0, x1, y1):
    return poly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def geoms():
    return [BlockGeom("U1", geom.Rect(-5, -4, 5, 4), False, (0.0, 0.0, 0.0)),
            BlockGeom("U2", geom.Rect(-4, -4, 4, 4), False, (0.0, 0.0, 0.0)),
            BlockGeom("U3", geom.Rect(-3, -3, 3, 3), False, (0.0, 0.0, 0.0)),
            BlockGeom("U4", geom.Rect(-3, -3, 3, 3), False, (0.0, 0.0, 0.0))]


FLOW = ["U1", "U2", "U3", "U4"]
NETS = {("U1", "U2"): 6, ("U2", "U3"): 2, ("U3", "U4"): 4, ("U1", "U4"): 1}
AREA = rect_poly(0, 0, 40, 30)
APART = [KeepApart("U1", "U2", 5.0, SRC)]


def block_rect(poses, geoms_, bid):
    g = next(b for b in geoms_ if b.id == bid)
    x, y, rot = poses[bid]
    r = inter.rotate_rect(g.rect, rot).moved(x, y)
    return (r.x0, r.y0, r.x1, r.y1)


def block_gap(poses, bid_a, bid_b, geoms_=None):
    g = geoms_ or geoms()
    return inter.rect_gap(block_rect(poses, g, bid_a), block_rect(poses, g, bid_b))


def all_inside(poses, area_rect, geoms_=None):
    g = geoms_ or geoms()
    x0, y0, x1, y1 = area_rect
    for bid in poses:
        r = block_rect(poses, g, bid)
        if r[0] < x0 - 1e-6 or r[1] < y0 - 1e-6 or r[2] > x1 + 1e-6 or r[3] > y1 + 1e-6:
            return False
    return True


def no_overlap(poses, geoms_=None, extra=()):
    g = geoms_ or geoms()
    rects = [block_rect(poses, g, b) for b in poses] + list(extra)
    return not any(inter._ov(rects[i], rects[j]) for i in range(len(rects)) for j in range(i))


class HardApartTest(unittest.TestCase):                                   # ruling R26 (laemp U1 block next to A1)
    # a switcher block SW (its inductor L at the block's right edge) and a pinned MCU block; 80 shared nets pull SW
    # towards the MCU harder than 50 x the keep-apart shortfall pushes it away
    SWB = BlockGeom("SW", geom.Rect(-4, -3, 4, 3), False, (0.0, 0.0, 0.0))
    MCU = BlockGeom("MCU", geom.Rect(24, 10, 36, 20), True, (30.0, 15.0, 0.0))
    L_LOCAL = geom.Rect(1.5, -1.5, 3.5, 1.5)                               # the inductor's courtyard in the block
    MCU_PART = geom.Rect(25, 11, 35, 19)                                   # the module's courtyard (fixed)
    NETS = {("SW", "MCU"): 80}

    def _gap(self, poses):
        x, y, rot = poses["SW"]
        r = inter.rotate_rect(self.L_LOCAL, rot).moved(x, y)
        return inter.rect_gap((r.x0, r.y0, r.x1, r.y1), (self.MCU_PART.x0, self.MCU_PART.y0, self.MCU_PART.x1,
                                                         self.MCU_PART.y1))

    def test_switcher_stays_out_against_a_strong_pull(self):
        soft = [KeepApart("SW", "MCU", 3.0, SRC)]                          # the old block-level cost rule
        old = inter.place_blocks([self.SWB, self.MCU], ["SW", "MCU"], AREA, [], soft, self.NETS)
        self.assertLess(self._gap(old), 5.0)                               # the pull wins: L within the minimum
        hard = [inter.HardApart("SW", [self.L_LOCAL], None, [self.MCU_PART], 5.0, "L1 ~ A1")]
        new = inter.place_blocks([self.SWB, self.MCU], ["SW", "MCU"], AREA, [], soft, self.NETS, hard=hard)
        self.assertGreaterEqual(self._gap(new), 5.0 - 1e-6)
        self.assertLess(self._gap(new), 7.0)                                # still pulled as close as allowed

    def test_no_legal_start_names_the_pair(self):
        hard = [inter.HardApart("SW", [self.L_LOCAL], None, [geom.Rect(-5, -5, 45, 35)], 1.0, "L1 ~ A1")]
        with self.assertRaises(inter.NoFit) as cm:
            inter.place_blocks([self.SWB], ["SW"], AREA, [], [], {}, hard=hard)
        self.assertEqual(cm.exception.args[:2], ("SW", "keep-apart L1 ~ A1 (min 1 mm)"))


class InterTest(unittest.TestCase):
    def test_blocks_inside_and_apart(self):
        poses = inter.place_blocks(geoms(), FLOW, AREA, [], APART, NETS)
        self.assertEqual(set(poses), {"U1", "U2", "U3", "U4"})
        self.assertTrue(all_inside(poses, (0, 0, 40, 30)))
        self.assertGreaterEqual(block_gap(poses, "U1", "U2"), 5.0 - 1e-6)
        self.assertTrue(no_overlap(poses))
        for x, y, rot in poses.values():
            self.assertEqual((x / 0.5) % 1, 0)
            self.assertIn(rot, (0.0, 90.0, 180.0, 270.0))

    def test_deterministic_for_seed(self):
        args = (geoms(), FLOW, AREA, [], APART, NETS)
        self.assertEqual(inter.place_blocks(*args, seed=7), inter.place_blocks(*args, seed=7))

    def test_annealing_beats_initial_layout(self):
        # strongly connected blocks end up close: centre distance U3-U4 well below the board diagonal
        poses = inter.place_blocks(geoms(), FLOW, AREA, [], [], {("U3", "U4"): 10})
        a, b = (block_rect(poses, geoms(), k) for k in ("U3", "U4"))
        d = ((a[0] + a[2]) / 2 - (b[0] + b[2]) / 2) ** 2 + ((a[1] + a[3]) / 2 - (b[1] + b[3]) / 2) ** 2
        self.assertLessEqual(d ** 0.5, 6.0 + 1e-6)          # touching blocks: centres 6 mm apart

    def test_obstacle_and_pinned_block_are_respected(self):
        obst = rect_poly(10, 5, 20, 25)
        g = geoms() + [BlockGeom("P1", geom.Rect(25, 0, 40, 8), True, (0.0, 0.0, 0.0))]
        nets = dict(NETS)
        nets[("U1", "P1")] = 3
        poses = inter.place_blocks(g, FLOW + ["P1"], AREA, [obst], APART, nets)
        self.assertNotIn("P1", poses)
        extra = [(10, 5, 20, 25), (25, 0, 40, 8)]
        self.assertTrue(no_overlap(poses, g, extra))
        self.assertTrue(all_inside(poses, (0, 0, 40, 30), g))

    def test_non_rectangular_area(self):
        l_shape = poly([(0, 0), (30, 0), (30, 12), (14, 12), (14, 30), (0, 30)])
        small = [BlockGeom("U1", geom.Rect(-5, -4, 5, 4), False, (0.0, 0.0, 0.0)),
                 BlockGeom("U2", geom.Rect(-4, -4, 4, 4), False, (0.0, 0.0, 0.0))]
        poses = inter.place_blocks(small, ["U1", "U2"], l_shape, [], [], {("U1", "U2"): 1})
        for bid in poses:
            r = block_rect(poses, small, bid)
            self.assertFalse(r[2] > 14 and r[3] > 12, bid)        # nothing in the cut-out corner
            self.assertLessEqual(r[2], 30 + 1e-6)

    def test_no_fit_names_block(self):                              # Review Focus 4
        too_big = [BlockGeom("U1", geom.Rect(-30, -30, 30, 30), False, (0.0, 0.0, 0.0)),
                   BlockGeom("U2", geom.Rect(-2, -2, 2, 2), False, (0.0, 0.0, 0.0))]
        with self.assertRaises(inter.NoFit) as cm:
            inter.place_blocks(too_big, ["U1", "U2"], rect_poly(0, 0, 20, 20), [], [], {})
        self.assertEqual(cm.exception.args[0], "U1")

    def test_no_fit_when_board_too_full(self):
        crowd = [BlockGeom("B%d" % i, geom.Rect(-5, -5, 5, 5), False, (0.0, 0.0, 0.0)) for i in range(5)]
        with self.assertRaises(inter.NoFit) as cm:
            inter.place_blocks(crowd, [], rect_poly(0, 0, 20, 20), [], [], {})   # room for 4 of 5
        self.assertEqual(cm.exception.args[0], "B4")

    def test_obstacles_and_blocks_collide_only_on_shared_sides(self):  # final review I6
        cover = rect_poly(0, 0, 40, 30)                                  # a top-side part over the whole board
        bottom = [BlockGeom("U1", geom.Rect(-5, -4, 5, 4), False, (0.0, 0.0, 0.0), frozenset(("B",)))]
        poses = inter.place_blocks(bottom, ["U1"], AREA, [(cover, frozenset(("F",)))], [], {})
        self.assertIn("U1", poses)
        with self.assertRaises(inter.NoFit):
            inter.place_blocks(bottom, ["U1"], AREA, [(cover, frozenset(("B",)))], [], {})
        both = [BlockGeom("U1", geom.Rect(-5, -4, 5, 4), False, (0.0, 0.0, 0.0))]      # default: THT, both sides
        with self.assertRaises(inter.NoFit):
            inter.place_blocks(both, ["U1"], AREA, [(cover, frozenset(("F",)))], [], {})
        # two big blocks on opposite sides share the area; on the same side they cannot both fit
        big = [BlockGeom("A", geom.Rect(-15, -12, 15, 12), False, (0.0, 0.0, 0.0), frozenset(("F",))),
               BlockGeom("B", geom.Rect(-15, -12, 15, 12), False, (0.0, 0.0, 0.0), frozenset(("B",)))]
        self.assertEqual(set(inter.place_blocks(big, ["A", "B"], AREA, [], [], {})), {"A", "B"})
        big[1].sides = frozenset(("F",))
        with self.assertRaises(inter.NoFit):
            inter.place_blocks(big, ["A", "B"], AREA, [], [], {})

    def test_only_pinned_blocks(self):
        g = [BlockGeom("P1", geom.Rect(0, 0, 5, 5), True, (0.0, 0.0, 0.0))]
        self.assertEqual(inter.place_blocks(g, ["P1"], AREA, [], [], {}), {})

    def test_rotate_rect_matches_kicad_rotation(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path, _ = testing.boost_fixture(tmp.name)
        b = pn.LoadBoard(str(path))
        fp = next(f for f in b.GetFootprints() if f.GetReference() == "U2")
        r0 = geom.local_model(fp, 0)[0]
        for rot in (90, 180, 270):
            want = geom.local_model(fp, rot)[0]
            got = inter.rotate_rect(r0, rot)
            for a, c in zip((got.x0, got.y0, got.x1, got.y1), (want.x0, want.y0, want.x1, want.y1)):
                self.assertAlmostEqual(a, c, places=3)


if __name__ == "__main__":
    unittest.main()
