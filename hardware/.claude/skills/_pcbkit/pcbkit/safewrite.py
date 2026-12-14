"""Safe project writes: never write while KiCad has the project open, only on an unchanged board hash."""
import hashlib
import shutil
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True

_PROJECT_GLOBS = ("*.kicad_pcb", "*.kicad_pro", "*.kicad_sch")
_PROJECT_NAMES = ("sym-lib-table", "fp-lib-table")


class ProjectOpen(Exception):
    pass


class HashMismatch(Exception):
    pass


def assert_not_open(project_dir):
    locks = sorted(Path(project_dir).glob("~*.lck"))
    if locks:
        raise ProjectOpen("KiCad has the project open (lock file: %s)" % ", ".join(p.name for p in locks))


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scratch_copy(board, work):
    """Copy the project files next to `board` into work/proj and return the copied board path."""
    board = Path(board)
    dest = Path(work) / "proj"
    dest.mkdir(parents=True, exist_ok=True)
    src = board.parent
    files = [p for g in _PROJECT_GLOBS for p in src.glob(g)] + [src / n for n in _PROJECT_NAMES if (src / n).is_file()]
    for p in files:
        shutil.copy2(p, dest / p.name)
    return dest / board.name


def apply_candidate(candidate, project_board, expected_hash, backup_dir):
    """Replace the project board with `candidate`. Returns the backup path. Only the board file is written."""
    project_board = Path(project_board)
    assert_not_open(project_board.parent)
    actual = file_hash(project_board)
    if actual != expected_hash:
        raise HashMismatch("board changed since it was read (expected %s, found %s)" % (expected_hash[:12], actual[:12]))
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / ("%s.%s.bak" % (project_board.name, time.strftime("%Y%m%d-%H%M%S")))
    shutil.copy2(project_board, backup)
    shutil.copy2(candidate, project_board)
    return backup