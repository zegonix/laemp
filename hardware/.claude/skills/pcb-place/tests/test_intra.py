import _paths  # noqa: F401
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
import geom  # noqa: E402
import gatectx  # noqa: E402
import intra  # noqa: E402
from checks import loops as gate_loops  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Block, KeepNear, Loop, Source  # noqa: E402

SRC = Source("heuristic", "test")
SHIFT = (25.0, 25.0)


def u1_block():
    return Block("U1", "boost", "U1", ["U1", "L1", "D1", "C1", "C2", "C3", "R1", "R2"], None, SRC)


def u1_loop():
    return Loop("U1.boost", "U1", [("U1", "1"), ("D1", "2"), ("D1", "1"), ("C2", "1"), ("C2", "2"), ("U1", "2")],
                30, "SW", 5, SRC)


NEAR = [KeepNear("C3", "U1", "5", 2.0, SRC)]


def apply_poses(path, poses, shift=SHIFT):
    def go(b):
        for f in b.GetFootprints():
            if f.GetReference() in poses:
                x, y, rot = poses[f.GetReference()]
                f.SetPosition(testing._vec(x + shift[0], y + shift[1]))
                f.SetOrientationDegrees(rot)
    testing._edit(path, go)


def pad_dist(b, ra, rb, pb):
    fps = {f.GetReference(): f for f in b.GetFootprints()}
    pa = [p for p in fps[ra].Pads() if p.GetNetname() == fps[rb].FindPadByNumber(pb).GetNetname()][0]
    d = pa.GetPosition() - fps[rb].FindPadByNumber(pb).GetPosition()
    return pn.ToMM(d.EuclideanNorm())


def any_courtyard_overlap(b, block):
    fps = {f.GetReference(): f for f in b.GetFootprints()}
    rects = [geom.courtyard_rect(fps[r]) for r in block.members]
    return any(geom.overlaps(rects[i], rects[j]) for i in range(len(rects)) for j in range(i))


def buck_fixture(tmp, cout_x=3.0, diode=True, boot_at=None):
    """Async buck around U1 (15, 15): loop C1-U1(VIN, SW)-D1-C1, SW = U1.1 + D1.1 + L1.1; L1.2 is VOUT, whose only
    other pad is the locked output cap C2 out at x = cout_x. diode=False: synchronous, loop C1-U1(VIN, GND)-C1 and
    SW = U1.1 + L1.1. The boost fixture cannot show a far inductor: its L1's other pad is VIN, which sits on the IC,
    so connection length already pulls it in. boot_at=(x, y): a locked bootstrap cap C3 (U1.6 BOOT to SW) there."""
    board = testing.make_board(tmp, (40.0, 30.0))
    testing.add_fp(board, "U1", "Package_TO_SOT_SMD", "SOT-23-6", (15, 15),
                   nets={"1": "SW", "2": "GND", "3": "FB", "4": "EN", "5": "VIN", "6": "BOOT" if boot_at else ""})
    if boot_at:
        testing.add_fp(board, "C3", "Capacitor_SMD", "C_0603_1608Metric", boot_at, nets={"1": "BOOT", "2": "SW"},
                       locked=True)
    testing.add_fp(board, "C1", "Capacitor_SMD", "C_0805_2012Metric", (15, 20), nets={"1": "VIN", "2": "GND"})
    if diode:
        testing.add_fp(board, "D1", "Diode_SMD", "D_SOD-123", (20, 20), nets={"1": "SW", "2": "GND"})
    testing.add_fp(board, "L1", "Inductor_SMD", "L_1210_3225Metric", (25, 20), nets={"1": "SW", "2": "VOUT"})
    testing.add_fp(board, "C2", "Capacitor_SMD", "C_1206_3216Metric", (cout_x, 15), nets={"1": "VOUT", "2": "GND"},
                   locked=True)
    if diode:
        block = Block("U1", "buck", "U1", ["U1", "C1", "D1", "L1", "C2"], None, SRC)
        pads = [("C1", "1"), ("U1", "5"), ("U1", "1"), ("D1", "1"), ("D1", "2"), ("C1", "2")]
    else:
        block = Block("U1", "buck", "U1", ["U1", "C1", "L1", "C2"], None, SRC)
        pads = [("C1", "1"), ("U1", "5"), ("U1", "2"), ("C1", "2")]
    if boot_at:
        block.members.append("C3")
    return board, block, Loop("U1.buck", "U1", pads, 30, "SW", 5, SRC)


def sw_tree(board, poses, net="SW"):
    fps = {f.GetReference(): f for f in board.GetFootprints()}
    pts = [(px + x, py + y) for r, (x, y, rot) in poses.items()
           for _n, nn, px, py in geom.local_model(fps[r], rot)[1] if nn == net]
    return gate_loops.mst_length(pts)


class SwitchNodeTest(unittest.TestCase):                                # ruling R25 (laemp L2..L6 7-12 mm out)
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)

    def test_inductor_is_placed_next_to_the_switching_node(self):
        # synchronous: only the inductor is off the loop. By connection length alone L1 drifted towards C2 (6.25 mm)
        path, block, loop = buck_fixture(self._t.name, cout_x=32.0, diode=False)
        b = pn.LoadBoard(str(path))
        poses = intra.place_block(b, block, [loop], [], (15.0, 15.0, 0.0), [])
        self.assertLessEqual(sw_tree(b, poses), loop.max_sw_len_mm)
        self.assertEqual(poses.sw_long, [])

    def test_loop_diode_and_inductor_keep_the_node_short(self):
        # async: the diode (a loop part) sat 4.5 mm out on a collinear ~0 mm2 pose and L1 beyond it: 8.0 mm
        path, block, loop = buck_fixture(self._t.name)
        b = pn.LoadBoard(str(path))
        poses = intra.place_block(b, block, [loop], [], (15.0, 15.0, 0.0), [])
        self.assertLessEqual(sw_tree(b, poses), loop.max_sw_len_mm)
        self.assertEqual(poses.sw_long, [])
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        pts = []
        for r, n in loop.pads:                                             # the loop still meets its area limit
            x, y, rot = poses[r]
            pts += [(px + x, py + y) for num, _net, px, py in geom.local_model(fps[r], rot)[1] if num == n]
        self.assertLessEqual(intra._area(pts), loop.max_area_mm2)

    def test_boot_cap_branch_does_not_count(self):                    # ruling R26 (laemp C17 on U1's SW)
        path, block, loop = buck_fixture(self._t.name, boot_at=(15.0, 25.0))   # locked, 10 mm below U1
        b = pn.LoadBoard(str(path))
        poses = intra.place_block(b, block, [loop], [], (15.0, 15.0, 0.0), [])
        self.assertEqual(poses.sw_long, [])                                 # C3 left out of the node, as the gate does
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        pts = [(px + x, py + y) for r, (x, y, rot) in poses.items() if r != "C3"
               for _n, nn, px, py in geom.local_model(fps[r], rot)[1] if nn == "SW"]
        self.assertLessEqual(gate_loops.mst_length(pts), loop.max_sw_len_mm)
        self.assertGreater(sw_tree(b, poses), loop.max_sw_len_mm)           # with C3 the tree is long

    def test_switching_node_over_its_limit_is_recorded(self):
        path, block, loop = buck_fixture(self._t.name)
        loop.max_sw_len_mm = 1.0                                           # SOT-23 pin to SOD-123 alone is longer
        b = pn.LoadBoard(str(path))
        poses = intra.place_block(b, block, [loop], [], (15.0, 15.0, 0.0), [])
        self.assertEqual(len(poses.sw_long), 1)
        lid, net, ln, mx = poses.sw_long[0]
        self.assertEqual((lid, net, mx), ("U1.buck", "SW", 1.0))
        self.assertAlmostEqual(ln, sw_tree(b, poses), places=6)
        self.assertGreater(ln, 1.0)


class IntraTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path, _ = testing.boost_fixture(cls.tmp.name)
        cls.b = pn.LoadBoard(str(cls.path))
        cls.poses = intra.place_block(cls.b, u1_block(), [u1_loop()], NEAR, None, [])
        apply_poses(cls.path, cls.poses)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_boost_block_tight_loop_and_decoupling(self):
        b = pn.LoadBoard(str(self.path))
        g = gatectx.GateCtx(self.path)
        area = abs(testing.shoelace(gate_loops.loop_polygon(g, u1_loop(), routed=False)))
        self.assertLessEqual(area, 30)
        self.assertLessEqual(pad_dist(b, "C3", "U1", "5"), 2.0)       # ruling R7: C3 decouples U1 VIN (pad 5)
        self.assertFalse(any_courtyard_overlap(b, u1_block()))

    def test_local_frame_anchor_at_origin(self):
        self.assertEqual(self.poses["U1"], (0.0, 0.0, 0.0))
        self.assertEqual(set(self.poses), set(u1_block().members))

    def test_deterministic(self):
        again = intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, None, [])
        self.assertEqual(again, self.poses)

    def test_anchor_pose_and_obstacle(self):
        b = pn.LoadBoard(str(self.path))
        obstacle = pn.SHAPE_POLY_SET()
        ol = pn.SHAPE_LINE_CHAIN()
        for x, y in ((24, 29), (27, 29), (27, 32), (24, 32)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        obstacle.AddOutline(ol)
        orect = geom.outline_rects(obstacle)[0]
        free = intra.place_block(b, u1_block(), [u1_loop()], NEAR, (30.0, 30.0, 0.0), [])
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        self.assertTrue(any(geom.overlaps(geom.local_model(fps[r], rot)[0].moved(x, y), orect)
                            for r, (x, y, rot) in free.items() if r != "U1"))     # without the obstacle the block uses that area
        poses = intra.place_block(b, u1_block(), [u1_loop()], NEAR, (30.0, 30.0, 0.0), [obstacle])
        self.assertEqual(poses["U1"], (30.0, 30.0, 0.0))
        for ref, (x, y, rot) in poses.items():
            if ref != "U1":
                r = geom.local_model(fps[ref], rot)[0].moved(x, y)
                self.assertFalse(geom.overlaps(r, orect), ref)

    def test_keep_near_unmet_is_recorded_not_raised(self):              # final review I8
        impossible = [KeepNear("C3", "U1", "5", 0.1, SRC)]
        poses = intra.place_block(self.b, u1_block(), [u1_loop()], impossible, None, [])
        self.assertEqual(set(poses), set(u1_block().members))              # every part placed anyway
        self.assertEqual(len(poses.unmet), 1)
        ref, to_ref, pad, d, mx = poses.unmet[0]
        self.assertEqual((ref, to_ref, pad, mx), ("C3", "U1", "5", 0.1))
        self.assertGreater(d, 0.1)
        self.assertEqual(self.poses.unmet, [])

    def test_tightest_keep_near_rule_is_placed_first(self):             # ruling R22 (laemp R7/R8 vs bulk caps)
        # C1 (loose, 5 mm) comes before C3 (tight, 2 mm) in member order; both want the spot next to U1.5. Placed in
        # member order C3 ends 2.7 mm away (unmet); tightest first it gets the spot and C1 still meets its 5 mm
        near = [KeepNear("C1", "U1", "5", 5.0, SRC), KeepNear("C3", "U1", "5", 2.0, SRC)]
        poses = intra.place_block(self.b, u1_block(), [u1_loop()], near, None, [])
        self.assertEqual(poses.unmet, [])

    def test_loop_part_meets_its_own_keep_near_rule(self):             # ruling R23 (laemp C13 in U1_loop)
        near = [KeepNear("C2", "U1", "2", 3.0, SRC)]                       # C2 (a loop pad) near U1 GND
        weights = intra.SHORTFALL_WEIGHT, intra.PERIMETER_WEIGHT
        try:
            intra.SHORTFALL_WEIGHT, intra.PERIMETER_WEIGHT = 0.0, 0.0       # area only: the old step-2 cost
            old = intra.place_block(self.b, u1_block(), [u1_loop()], near, None, [])
        finally:
            intra.SHORTFALL_WEIGHT, intra.PERIMETER_WEIGHT = weights
        self.assertEqual([u[0] for u in old.unmet], ["C2"])                # collinear pose ~7.5 mm out, area ~0
        self.assertGreater(old.unmet[0][3], 3.0)
        poses = intra.place_block(self.b, u1_block(), [u1_loop()], near, None, [])
        self.assertEqual(poses.unmet, [])
        fps = {f.GetReference(): f for f in self.b.GetFootprints()}
        pts = []
        for r, n in u1_loop().pads:                                        # the loop still meets its area limit
            x, y, rot = poses[r]
            pts += [(px + x, py + y) for num, _net, px, py in geom.local_model(fps[r], rot)[1] if num == n]
        self.assertLessEqual(intra._area(pts), u1_loop().max_area_mm2)

    def test_keep_near_pad_set(self):                                   # R21 follow-up
        one = intra.place_block(self.b, u1_block(), [u1_loop()], [KeepNear("C3", "U1", "5", 2.0, SRC, ["5"])], None, [])
        self.assertEqual(one, self.poses)                                  # a one-pad set is the old single-pad rule
        poses = intra.place_block(self.b, u1_block(), [u1_loop()], [KeepNear("C3", "U1", "5", 0.1, SRC, ["5", "4"])],
                                  None, [])
        self.assertEqual(len(poses.unmet), 1)
        ref, to_ref, pad, d, mx = poses.unmet[0]
        self.assertEqual((ref, to_ref, mx), ("C3", "U1", 0.1))
        self.assertIn(pad, ("5", "4"))                                     # the nearest pad of the set is named

    def test_loop_area_counts_both_lobes_of_a_figure_eight(self):        # final review I1
        eight = [(0, 0), (2, 2), (2, 0), (0, 2)]                           # two 1 mm2 triangles, signed sum 0
        self.assertAlmostEqual(abs(testing.shoelace(eight)), 0.0, places=6)
        self.assertAlmostEqual(intra._area(eight), 2.0, places=3)
        self.assertAlmostEqual(intra._area([(0, 0), (4, 0), (4, 3)]), 6.0, places=3)

    def test_wall_on_the_other_side_does_not_block(self):              # final review I6
        wall = pn.SHAPE_POLY_SET()
        ol = pn.SHAPE_LINE_CHAIN()
        for x, y in ((-30, -30), (30, -30), (30, 30), (-30, 30)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        wall.AddOutline(ol)
        poses = intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, (0.0, 0.0, 0.0),
                                  [(wall, frozenset(("B",)))])            # the boost parts are all on F
        self.assertEqual(set(poses), set(u1_block().members))
        with self.assertRaisesRegex(intra.PlacementError, "no room"):
            intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, (0.0, 0.0, 0.0), [(wall, frozenset(("F",)))])

    def test_drilled_footprints_block_both_sides(self):                 # residual fix 2
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        board = testing.make_board(d.name, (30.0, 30.0))
        testing.add_fp(board, "H1", "MountingHole", "MountingHole_3.2mm_M3", (5, 5))           # NPTH only
        testing.add_fp(board, "J1", "Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical", (15, 5))
        testing.add_fp(board, "R1", "Resistor_SMD", "R_0603_1608Metric", (25, 5))
        testing.add_fp(board, "R2", "Resistor_SMD", "R_0603_1608Metric", (25, 15), side="B")
        fps = {f.GetReference(): f for f in pn.LoadBoard(str(board)).GetFootprints()}
        self.assertTrue(all(p.GetAttribute() == pn.PAD_ATTRIB_NPTH for p in fps["H1"].Pads()))
        self.assertEqual(geom.fp_sides(fps["H1"]), geom.BOTH)
        self.assertEqual(geom.fp_sides(fps["J1"]), geom.BOTH)
        self.assertEqual(geom.fp_sides(fps["R1"]), frozenset(("F",)))
        self.assertEqual(geom.fp_sides(fps["R2"]), frozenset(("B",)))

    def test_pinned_block_stays_inside_the_area(self):                 # final review I7
        b = pn.LoadBoard(str(self.path))
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        x0 = 30.0 - 3.2                         # the anchor's left courtyard edge on the area's left edge
        area = pn.SHAPE_POLY_SET()
        ol = pn.SHAPE_LINE_CHAIN()
        for x, y in ((x0, 10), (60, 10), (60, 50), (x0, 50)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        area.AddOutline(ol)
        near = [KeepNear("C3", "U1", "5", 2.0, SRC), KeepNear("R1", "U1", "1", 2.0, SRC)]
        free = intra.place_block(b, u1_block(), [u1_loop()], near, (30.0, 30.0, 0.0), [])
        lefts = {r: geom.local_model(fps[r], rot)[0].moved(x, y).x0 for r, (x, y, rot) in free.items() if r != "U1"}
        self.assertLess(min(lefts.values()), x0)                           # without the area some part pokes out
        poses = intra.place_block(b, u1_block(), [u1_loop()], near, (30.0, 30.0, 0.0), [], area)
        for r, (x, y, rot) in poses.items():
            if r != "U1":
                self.assertGreaterEqual(geom.local_model(fps[r], rot)[0].moved(x, y).x0, x0 - 1e-6, r)

    def test_no_room_names_part(self):
        wall = pn.SHAPE_POLY_SET()
        ol = pn.SHAPE_LINE_CHAIN()
        for x, y in ((-30, -30), (30, -30), (30, 30), (-30, 30)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        wall.AddOutline(ol)
        # anchor placed inside the obstacle is allowed (caller's pose); everything else has no room
        with self.assertRaisesRegex(intra.PlacementError, "no room for .* in block U1"):
            intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, (0.0, 0.0, 0.0), [wall])

    # widened search (laemp: D18 of the J2 block only fits ~13 mm from its net-sharing pad)
    @staticmethod
    def square(half, cx=25.0, cy=25.0):
        poly = pn.SHAPE_POLY_SET()
        ol = pn.SHAPE_LINE_CHAIN()
        for x, y in ((cx - half, cy - half), (cx + half, cy - half), (cx + half, cy + half), (cx - half, cy + half)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        poly.AddOutline(ol)
        return poly

    def pair(self):
        return Block("P", "other", "U1", ["U1", "R1"], None, SRC)

    def test_part_beyond_8mm_is_placed_in_a_wider_ring(self):
        # everything within 10 mm of the anchor is taken: R1 (0603) only fits 10-14 mm away
        poses = intra.place_block(self.b, self.pair(), [], [], (25.0, 25.0, 0.0), [self.square(10.0)])
        self.assertEqual(poses.widened, {"R1": 12.0})
        x, y, _rot = poses["R1"]
        self.assertGreater(max(abs(x - 25.0), abs(y - 25.0)), 10.0)
        fps = {f.GetReference(): f for f in self.b.GetFootprints()}
        r = geom.local_model(fps["R1"], poses["R1"][2])[0].moved(x, y)
        self.assertFalse(geom.overlaps(r, geom.outline_rects(self.square(10.0))[0]))

    def test_part_that_fits_within_8mm_keeps_its_old_pose(self):
        n = int(8.0 / 0.25)                                    # the pre-widening candidate list, in its scan order
        old = [(i * 0.25, j * 0.25) for i in range(-n, n + 1) for j in range(-n, n + 1)
               if (i * i + j * j) ** 0.5 * 0.25 <= 8.0 + 1e-9]
        self.assertEqual(intra._RINGS[0], (8.0, old))
        self.assertEqual([r for r, _o in intra._RINGS], [8.0, 12.0, 16.0])
        self.assertFalse(set(intra._RINGS[0][1]) & set(intra._RINGS[1][1]))    # wider rings scan only the new annulus
        rings = intra._RINGS
        try:
            intra._RINGS = rings[:1]                           # the old search: 8 mm only
            before = intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, (25.0, 25.0, 0.0), [self.square(3.0, 31, 25)])
        finally:
            intra._RINGS = rings
        after = intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, (25.0, 25.0, 0.0), [self.square(3.0, 31, 25)])
        self.assertEqual(after, before)
        self.assertEqual(after.widened, {})
        self.assertEqual(self.poses.widened, {})

    def test_no_room_even_at_16mm_still_raises(self):
        with self.assertRaisesRegex(intra.PlacementError, "no room for R1 in block P"):
            intra.place_block(self.b, self.pair(), [], [], (25.0, 25.0, 0.0), [self.square(20.0)])

    def lock(self, refs):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path, _ = testing.boost_fixture(d.name)
        import locks
        locks.apply_locks(path, refs)
        return pn.LoadBoard(str(path))

    def test_locked_member_keeps_board_pose(self):
        b = self.lock(["C1"])
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        pos = fps["C1"].GetPosition()
        want = (pn.ToMM(pos.x), pn.ToMM(pos.y), fps["C1"].GetOrientationDegrees())
        poses = intra.place_block(b, u1_block(), [u1_loop()], NEAR, (30.0, 30.0, 0.0), [])
        self.assertEqual(poses["C1"], want)
        c1 = geom.local_model(fps["C1"], want[2])[0].moved(want[0], want[1])
        for ref, (x, y, rot) in poses.items():
            if ref != "C1":
                self.assertFalse(geom.overlaps(geom.local_model(fps[ref], rot)[0].moved(x, y), c1), ref)

    def test_locked_member_needs_anchor_pose(self):
        b = self.lock(["C1"])
        with self.assertRaisesRegex(ValueError, "C1"):
            intra.place_block(b, u1_block(), [u1_loop()], NEAR, None, [])

    def test_keep_near_target_outside_block(self):
        near = [KeepNear("C3", "J1", "1", 3.0, SRC)]
        blk = u1_block()
        b = self.lock([])                                   # J1 is already locked in the fixture
        poses = intra.place_block(b, blk, [u1_loop()], near, (6.0, 30.0, 0.0), [])
        self.assertIn("C3", poses)
        unlocked = pn.LoadBoard(str(self.path))
        for f in unlocked.GetFootprints():
            if f.GetReference() == "U2":
                f.SetLocked(False)
        with self.assertRaisesRegex(intra.PlacementError, "keep-near target U2 for C3 is not in block U1 and not locked"):
            intra.place_block(unlocked, blk, [u1_loop()], [KeepNear("C3", "U2", "8", 3.0, SRC)], None, [])

    def test_block_outline(self):
        b = pn.LoadBoard(str(self.path))
        out = intra.block_outline(b, self.poses)
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        for ref, (x, y, rot) in self.poses.items():
            r = geom.local_model(fps[ref], rot)[0].moved(x, y)
            self.assertLessEqual(out.x0, r.x0 - 1.0 + 1e-6)
            self.assertGreaterEqual(out.x1, r.x1 + 1.0 - 1e-6)


if __name__ == "__main__":
    unittest.main()



