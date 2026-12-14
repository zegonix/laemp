"""Which footprints are locked, which should be, and writing locks to a board file."""
import re
import sys

sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

import pcbnew as pn  # noqa: E402

import geom  # noqa: E402
from pcbkit import safewrite  # noqa: E402

LOCK_PREFIXES = ("J", "H", "FID", "TP", "MH")
_PREFIX = re.compile(r"^[A-Za-z]+")


def locked_refs(board):
    return sorted(f.GetReference() for f in board.GetFootprints() if f.IsLocked())


def _is_antenna(zone):
    return zone.GetIsRuleArea() and "antenna" in (zone.GetZoneName() or "").lower()


def _has_antenna_keepout(board, fp):
    if any(_is_antenna(z) for z in fp.Zones()):
        return True
    cy = geom.courtyard_rect(fp)
    for z in board.Zones():
        if _is_antenna(z) and any(geom.overlaps(cy, r) for r in geom.outline_rects(z.Outline())):
            return True
    return False


def propose_locks(board, c):
    """Refs that should be locked before placing: connectors, holes, fiducials, test points, mounting holes
    (by reference prefix), the constraints' `fixed` parts, and modules with an antenna keepout."""
    out = set(c.fixed or [])
    for fp in board.GetFootprints():
        ref = fp.GetReference()
        m = _PREFIX.match(ref)
        if m and m.group(0).upper() in LOCK_PREFIXES:
            out.add(ref)
        elif _has_antenna_keepout(board, fp):
            out.add(ref)
    return sorted(out)


def apply_locks(board_path, refs, backup_dir=None):
    """Lock `refs` in the board file. Refuses while KiCad has the project open; an unknown ref raises ValueError
    before anything is written. The board is copied to `backup_dir` (default <project>/layout/backups) first, and
    the .kicad_pro is kept byte-identical (SaveBoard would rewrite it). Checking the board hash beforehand and
    running DRC afterwards is the caller's job (safewrite.apply_candidate / the apply step)."""
    board_path = Path(board_path)
    safewrite.assert_not_open(board_path.parent)
    pro = board_path.with_suffix(".kicad_pro")
    board = pn.LoadBoard(str(board_path))
    by_ref = {f.GetReference(): f for f in board.GetFootprints()}
    missing = [r for r in refs if r not in by_ref]
    if missing:
        raise ValueError("cannot lock unknown part(s): %s" % ", ".join(missing))
    keep = pro.read_bytes() if pro.exists() else None
    safewrite.make_backup(board_path, backup_dir or board_path.parent / "layout" / "backups")
    for r in refs:
        by_ref[r].SetLocked(True)
    try:
        pn.SaveBoard(str(board_path), board)
    finally:
        if keep is not None:
            pro.write_bytes(keep)
