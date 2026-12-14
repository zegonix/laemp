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
        for x, y in ((20, 20), (24, 20), (24, 24), (20, 24)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        obstacle.AddOutline(ol)
        orect = geom.outline_rects(obstacle)[0]
        poses = intra.place_block(b, u1_block(), [u1_loop()], NEAR, (30.0, 30.0, 0.0), [obstacle])
        self.assertEqual(poses["U1"], (30.0, 30.0, 0.0))
        fps = {f.GetReference(): f for f in b.GetFootprints()}
        for ref, (x, y, rot) in poses.items():
            r = geom.local_model(fps[ref], rot)[0].moved(x, y)
            self.assertFalse(geom.overlaps(r, orect), ref)

    def test_keep_near_unmet_names_part(self):
        impossible = [KeepNear("C3", "U1", "5", 0.1, SRC)]
        with self.assertRaisesRegex(intra.PlacementError, "keep-near unmet: C3"):
            intra.place_block(self.b, u1_block(), [u1_loop()], impossible, None, [])

    def test_no_room_names_part(self):
        wall = pn.SHAPE_POLY_SET()
        ol = pn.SHAPE_LINE_CHAIN()
        for x, y in ((-30, -30), (30, -30), (30, 30), (-30, 30)):
            ol.Append(testing._vec(x, y))
        ol.SetClosed(True)
        wall.AddOutline(ol)
        # anchor placed inside the obstacle is allowed (caller's pose); everything else has no room
        with self.assertRaisesRegex(intra.PlacementError, "no room for"):
            intra.place_block(self.b, u1_block(), [u1_loop()], NEAR, (0.0, 0.0, 0.0), [wall])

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
