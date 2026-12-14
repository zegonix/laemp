import _paths  # noqa: F401
import shutil
import tempfile
import unittest
from pathlib import Path

from pcbkit import safewrite


class SafeWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proj = self.tmp / "p"
        self.proj.mkdir()
        self.board = self.proj / "laemp.kicad_pcb"
        self.pro = self.proj / "laemp.kicad_pro"
        self.board.write_text("board v1")
        self.pro.write_text("{}")
        (self.proj / "fp-lib-table").write_text("t")
        self.cand = self.tmp / "cand.kicad_pcb"
        self.cand.write_text("board v2")

    def test_assert_not_open_raises_with_lock_named(self):
        (self.proj / "~laemp.kicad_pro.lck").write_text("x")
        with self.assertRaises(safewrite.ProjectOpen) as cm:
            safewrite.assert_not_open(self.proj)
        self.assertIn("~laemp.kicad_pro.lck", str(cm.exception))

    def test_assert_not_open_passes_without_lock(self):
        safewrite.assert_not_open(self.proj)

    def test_apply_refuses_when_open_and_leaves_board_identical(self):   # Review Focus 1
        before = safewrite.file_hash(self.board)
        (self.proj / "~x.lck").write_text("x")
        with self.assertRaises(safewrite.ProjectOpen):
            safewrite.apply_candidate(self.cand, self.board, before, self.tmp / "bk")
        self.assertEqual(safewrite.file_hash(self.board), before)
        self.assertFalse((self.tmp / "bk").exists())

    def test_apply_refuses_on_hash_mismatch(self):
        with self.assertRaises(safewrite.HashMismatch):
            safewrite.apply_candidate(self.cand, self.board, "0" * 64, self.tmp / "bk")
        self.assertEqual(self.board.read_text(), "board v1")

    def test_apply_backs_up_then_copies_board_only(self):
        pro_before = safewrite.file_hash(self.pro)
        old = self.board.read_text()
        bk = safewrite.apply_candidate(self.cand, self.board, safewrite.file_hash(self.board), self.tmp / "bk")
        self.assertTrue(bk.exists())
        self.assertEqual(bk.read_text(), old)
        self.assertEqual(safewrite.file_hash(self.board), safewrite.file_hash(self.cand))
        self.assertEqual(safewrite.file_hash(self.pro), pro_before)

    def test_two_applies_keep_distinct_backups(self):
        bk1 = safewrite.apply_candidate(self.cand, self.board, safewrite.file_hash(self.board), self.tmp / "bk")
        self.cand.write_text("board v3")
        bk2 = safewrite.apply_candidate(self.cand, self.board, safewrite.file_hash(self.board), self.tmp / "bk")
        self.assertNotEqual(bk1, bk2)
        self.assertEqual(bk1.read_text(), "board v1")
        self.assertEqual(bk2.read_text(), "board v2")
        self.assertEqual(self.board.read_text(), "board v3")
        self.assertEqual([p.name for p in self.proj.glob("*.tmp-apply")], [])

    def test_scratch_copy_copies_project_files(self):
        b = safewrite.scratch_copy(self.board, self.tmp / "work")
        self.assertEqual(b, self.tmp / "work" / "proj" / "laemp.kicad_pcb")
        self.assertTrue((b.parent / "laemp.kicad_pro").exists())
        self.assertTrue((b.parent / "fp-lib-table").exists())
        self.assertEqual(safewrite.file_hash(b), safewrite.file_hash(self.board))

    def test_scratch_copy_takes_project_libraries_and_rules(self):           # final review I4
        lib = self.proj / "laemp.pretty"
        lib.mkdir()
        (lib / "Part.kicad_mod").write_text("(footprint Part)")
        (lib / "_autosave-Part.kicad_mod").write_text("x")
        (self.proj / "laemp.kicad_dru").write_text("(version 1)")
        (self.proj / "laemp.kicad_sym").write_text("(kicad_symbol_lib)")
        (self.proj / "sym-lib-table").write_text("t")
        (self.proj / "_autosave-laemp.kicad_pcb").write_text("x")
        (self.proj / "~laemp.kicad_pcb.lck").write_text("x")
        b = safewrite.scratch_copy(self.board, self.tmp / "work")
        d = b.parent
        self.assertEqual((d / "laemp.pretty" / "Part.kicad_mod").read_text(), "(footprint Part)")
        self.assertFalse((d / "laemp.pretty" / "_autosave-Part.kicad_mod").exists())
        for name in ("laemp.kicad_dru", "laemp.kicad_sym", "sym-lib-table", "fp-lib-table"):
            self.assertTrue((d / name).is_file(), name)
        self.assertFalse((d / "_autosave-laemp.kicad_pcb").exists())
        self.assertFalse((d / "~laemp.kicad_pcb.lck").exists())


if __name__ == "__main__":
    unittest.main()