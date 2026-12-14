# KiCad scripting and process pitfalls

These were all hit while routing the laemp board (2026-12-14). Each one cost a failed run or a near-miss.

## Before touching files

- **Close KiCad first.** The KiCad project manager rewrites `<name>.kicad_pro` (and `.kicad_prl`) from
  memory when it saves or exits. That silently undid net classes and a sheet fix that had been copied in. The
  sign that KiCad is open is `~<name>.kicad_pro.lck` (or `~<name>.kicad_pcb.lck` for the board editor) in the
  project folder. Only the user may close it; ask, don't kill the process.
- **Check the repo copy didn't change since you copied it.** Compare hashes or `git status` before copying
  results back. If the board changed, re-run on the new board rather than overwriting someone's edits.
- **Back up** every file you will overwrite (a dated folder in the scratchpad is enough).

## pcbnew Python (KiCad 10)

- Run scripts with KiCad's own interpreter: `"C:\Program Files\KiCad\10.0\bin\python.exe" -I -W ignore`.
  `-I` drops the script folder from `sys.path`, so helper modules are imported after an explicit
  `sys.path.insert(0, os.path.dirname(__file__))` (the bundled scripts do this).
- **SWIG wrappers break after `BOARD.Remove()`.** Afterwards `b.Tracks()`, `GetTracks()` and even
  `FindFootprintByReference()` can return raw `SwigPyObject`s. Fetch `list(b.Tracks())` once, record removals,
  and call `b.Remove()` only just before `b.Save()` (that is what `Ctx` in `rc_common.py` does).
- `LoadBoard()` reads the `.kicad_pro` with the same basename, so net classes only work when the board keeps
  its project name. A candidate board must live next to a copy of `<name>.kicad_pro` under the same name.
- Don't refill zones in Python after heavy edits; run `kicad-cli pcb drc --refill-zones --save-board` instead.
- `BOARD.GetBoardPolygonOutlines(poly, True)` needs the second argument in KiCad 10.
- After `FOOTPRINT.Move()`, call `BuildCourtyardCaches()` before reading `GetCourtyard()`.
- Track `(locked yes)` flags survive a SES import; unlock by deleting `\n\t\t(locked yes)` inside `(segment`,
  `(via` and `(arc` blocks if needed.

## kicad-cli

- `kicad-cli pcb drc --schematic-parity --refill-zones --save-board --format json --severity-all -o x.json board`.
  Capture output into a variable. Piping it into `Select-Object -First N` in PowerShell kills the process
  before the JSON is written.
- DRC JSON keys: `violations[]` (with `severity`, `type`, `items[].pos`), `unconnected_items[]`,
  `schematic_parity[]`.

## PowerShell 5.1 (Windows)

- No `&&`; use `;` and `if ($?) { ... }`.
- `git commit -F -` with a here-string pipe doesn't work; write the message to a file and use `-F file`.
- `Set-Content -Encoding utf8NoBOM` doesn't exist in 5.1; for raw bytes from git use `cmd /c "git show ... > file"`.

## Freerouting (for the move-and-reroute workflow)

- CLI: `freerouting-cli.exe -de board.dsn -do board.ses -mp 40 -mt 1`, run in the background and wait.
  The laemp board took 2–8 minutes.
- `pcbnew.ExportSpecctraDSN(board, path)` / `pcbnew.ImportSpecctraSES(board, path)` work from Python.
  Locked tracks export as fixed wiring; rule areas with no-tracks export as wire keepouts; zones export as planes.
- Freerouting necks tracks down to its minimum (0.15 mm) to squeeze past pads and leaves split segments and
  stubs at the joins with pre-routed copper. Always follow a Freerouting import with this skill's
  `tidy` and `unify` passes.
- Patching an autorouted board one violation at a time turns into whack-a-mole. Fix placement and power
  routing first, then autoroute again.
