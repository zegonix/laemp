"""Safe project writes: never write while KiCad has the project open, only on an unchanged board hash."""
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True

# what a DRC with schematic parity needs: boards, project, schematics, project symbol libraries, custom rules and the
# library tables (the same set as kicad-route-cleanup's run_cleanup.copy_project), plus project footprint libraries
_PROJECT_GLOBS = ("*.kicad_pcb", "*.kicad_pro", "*.kicad_sch", "*.kicad_sym", "*.kicad_dru", "*-lib-table")
_PROJECT_NAMES = ("sym-lib-table", "fp-lib-table")
_LIB_DIR_GLOB = "*.pretty"


def _skip(name):
    """KiCad's own temporary and backup files are never copied."""
    n = name.lower()
    return (n.startswith("~") or n.startswith("_autosave-") or n.endswith(".lck") or n.endswith(".bak")
            or n.endswith("-bak") or n.endswith(".tmp-apply"))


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
    """Copy the project files next to `board` into work/proj and return the copied board path: boards, project,
    schematics, *.kicad_sym, *.kicad_dru, the library tables and every *.pretty footprint library folder (a
    ${KIPRJMOD} library missing from the copy shows up as lib_footprint_issues in every DRC). Autosave, lock and
    backup files are skipped."""
    board = Path(board)
    dest = Path(work) / "proj"
    dest.mkdir(parents=True, exist_ok=True)
    src = board.parent
    files = [p for g in _PROJECT_GLOBS for p in src.glob(g)] + [src / n for n in _PROJECT_NAMES if (src / n).is_file()]
    for p in dict.fromkeys(files):
        if p.is_file() and not _skip(p.name):
            shutil.copy2(p, dest / p.name)
    for d in src.glob(_LIB_DIR_GLOB):
        if d.is_dir() and not _skip(d.name):
            shutil.copytree(d, dest / d.name, dirs_exist_ok=True,
                            ignore=lambda _dir, names: [n for n in names if _skip(n)])
    return dest / board.name


def make_backup(path, backup_dir):
    """Copy `path` into backup_dir under a unique, never-overwritten name; returns the backup path."""
    path = Path(path)
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 0
    while True:   # unique name, never overwrite an existing backup
        backup = backup_dir / ("%s.%s-%06d.bak" % (path.name, stamp, n))
        if not backup.exists():
            break
        n += 1
    shutil.copy2(path, backup)
    return backup


def apply_candidate(candidate, project_board, expected_hash, backup_dir):
    """Replace the project board with `candidate`. Returns the backup path. Only the board file is written."""
    project_board = Path(project_board)
    assert_not_open(project_board.parent)
    actual = file_hash(project_board)
    if actual != expected_hash:
        raise HashMismatch("board changed since it was read (expected %s, found %s)" % (expected_hash[:12], actual[:12]))
    backup = make_backup(project_board, backup_dir)
    tmp = project_board.with_name(project_board.name + ".tmp-apply")
    try:
        shutil.copy2(candidate, tmp)
        os.replace(tmp, project_board)   # atomic: board is either old or complete new
    finally:
        if tmp.exists():
            tmp.unlink()
    return backup
