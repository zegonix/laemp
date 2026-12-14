# pcbkit

Shared Python package for the PCB layout skills (layout-constraints, pcb-place, pcb-route, layout-gate).
Modules: `config` (tool locations, env-overridable), `safewrite` (lock check, hash check, backup, scratch copy),
`drc` (kicad-cli DRC and the waiver-only gate), `results` (CheckResult/Offender), `testing` (synthetic boards).

Run with KiCad's Python: `C:\Program Files\KiCad\10.0\bin\python.exe -I -W ignore`.

Skills import it by putting this folder on `sys.path`, e.g. in the skill's `tests/_paths.py` or script header:

    sys.path.insert(0, os.path.join(<skills dir>, "_pcbkit"))
    from pcbkit import safewrite, drc

Tests: `python -I -W ignore -m unittest discover -s hardware\.claude\skills\_pcbkit\tests -v`.