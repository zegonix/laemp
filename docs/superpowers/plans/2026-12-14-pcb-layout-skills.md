# PCB Layout Skills Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Four Claude skills (layout-constraints, pcb-place, pcb-route, layout-gate) plus a shared library that let the agent place and route a KiCad board from scratch with function-block grouping, small switching loops, current-sized widths, agent-made pours and datasheet layout rules — first on laemp, later on any board.

**Architecture:** A shared Python package `pcbkit` (board I/O, safe writes, DRC, constraint schema, width formula, test fixtures) under `hardware/.claude/skills/_pcbkit/`. Each skill is a folder with `SKILL.md`, `scripts/` (CLIs + modules) and `tests/` (stdlib `unittest`). Data flows through one per-board file, `constraints.yaml`: layout-constraints writes it, pcb-place and pcb-route read it, layout-gate checks a board against it. Routing reuses `kicad-route-cleanup` (its A* router is extracted into `rc_common.grid_route`, its cleanup runs as a CLI) and Freerouting for bulk nets.

**Tech Stack:** KiCad 10 bundled Python 3.11 (`pcbnew`, `yaml`, `numpy`, `fitz`/PyMuPDF; no pytest, no shapely — use `unittest` and `pcbnew.SHAPE_POLY_SET`), `kicad-cli`, Freerouting CLI, the kicad skill's `analyze_schematic.py` JSON, the datasheets skill.

**Spec:** `docs/superpowers/specs/2026-12-14-pcb-layout-skills-design.md`

## Global Constraints

- Python: `C:\Program Files\KiCad\10.0\bin\python.exe -I -W ignore`; every path configurable via env `PCBKIT_KICAD_PY`, `PCBKIT_KICAD_CLI`, `PCBKIT_FREEROUTING`. Every script sets `sys.dont_write_bytecode = True`.
- Filter KiCad noise lines matching `memory leak|image handler` from captured output.
- Test command (from `C:\git\laemp`): `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\<folder>\tests -v`. Each `tests/` has `_paths.py` that puts `_pcbkit` and the skill's `scripts/` on `sys.path`; every test module imports it first.
- Never write a project file while `~*.lck` exists in the project folder: raise, don't warn. All work happens on a scratch copy; applying needs the board's unchanged hash, a backup, then DRC with schematic parity on the project. Never edit `.kicad_pro`. Never push; commit only the files a task names.
- `pcbnew`: snapshot `list(board.Tracks())` before removing; remove at the end. Stackup is text-edited, not via Python.
- Every rule in `constraints.yaml` carries a `source` (`datasheet` / `standard` / `heuristic` / `user` + reference text). A rule without one fails validation.
- Width formula: IPC-2221 (`A[mil²] = (I / (k·ΔT^0.44))^(1/0.725)`, k = 0.048 outer / 0.024 inner, width = A / thickness), ΔT default 10 °C, source text `"IPC-2221 (conservative stand-in for IPC-2152 charts)"`. Reference values: 1.5 A outer 35 µm → 0.525 mm; 1.5 A inner 15 µm → 3.19 mm; 0.36 A inner 15 µm → 0.446 mm; 2.2 A outer 35 µm → 0.891 mm.
- Defaults where no datasheet gives a value (written into `constraints.yaml` with source `heuristic`, user-editable): switching loop `max_area_mm2: 30`, switching node `max_sw_len_mm: 5`, decoupling keep-near `2.0` mm (cap pad centre to supply pad centre), feedback keep-near `3.0` mm, keep-apart switching node/inductor vs sensitive parts `5.0` mm, block routing margin `1.0` mm, pour edge margin `1.0` mm.
- Gate is absolute for a from-scratch run: 0 unconnected, 0 parity, no DRC item beyond `waivers.yaml`; mixed-width runs 0 outside fine-pitch necks ≤ 1.2 mm (cleanup's `--neck` default).
- Locked footprints never move. `pcb-place` exits with code 3 and a message if the board has no locked footprint.
- Passives 0603 minimum in every test fixture (laemp rule).
- Per-board files live in `<project>/layout/`: `board_rules.yaml` (user-authored), `waivers.yaml`, `datasheet_rules.yaml` (agent-authored), `constraints.yaml` (generated, user-editable), `notes.md`.

## Review Focus

1. **KiCad has the project open** during apply or lock-setting → abort with the lock file named; board byte-identical afterwards. Test in Task 1.
2. **constraints.yaml names a part or net the board doesn't have** (renamed after the file was made) → validation error naming it; no placement or gate run on stale rules. Test in Task 2.
3. **A 2-layer board** (no In1/In2, no plane) → gate, pours and routing work with only F/B; no layer name hard-coded. Tests in Tasks 5 and 11.
4. **A block that can't fit** (board too full) → placer names the block and exits non-zero instead of overlapping parts or looping. Test in Task 9.
5. **A power net with unknown current** → rule marked `current_a: null` (TBD), net-class width used, TBD listed in the summary and the gate report; never silently passes as "checked". Tests in Tasks 7 and 4.

---

## Phase 1 — Shared library

### Task 1: pcbkit core (config, safe write, DRC, results, test fixtures)

**Files:**
- Create: `hardware/.claude/skills/_pcbkit/pcbkit/__init__.py`, `config.py`, `safewrite.py`, `drc.py`, `results.py`, `testing.py`
- Create: `hardware/.claude/skills/_pcbkit/README.md` (what the package is; how skills import it)
- Test: `hardware/.claude/skills/_pcbkit/tests/_paths.py`, `test_safewrite.py`, `test_drc.py`, `test_testing.py`

**Interfaces:**
- Produces:
  - `config.kicad_python() -> Path`, `config.kicad_cli() -> Path`, `config.freerouting_exe() -> Path` (default `%USERPROFILE%\tools\freerouting\freerouting-cli.exe`); raise `config.ToolMissing(name, tried: list[str])`.
  - `safewrite.ProjectOpen(Exception)`, `safewrite.HashMismatch(Exception)`; `assert_not_open(project_dir: Path) -> None`; `file_hash(path: Path) -> str` (sha256 hex); `scratch_copy(board: Path, work: Path) -> Path` (copies `*.kicad_pcb`, `*.kicad_pro`, `*.kicad_sch`, `sym-lib-table`, `fp-lib-table` of the project into `work/proj/`, returns the copied board); `apply_candidate(candidate: Path, project_board: Path, expected_hash: str, backup_dir: Path) -> Path` (returns backup path; copies only the board file).
  - `results.Offender(what: str, x: float | None, y: float | None, detail: str)`; `results.CheckResult(name: str, passed: bool, value: float | int | None, limit: float | int | None, offenders: list[Offender], notes: list[str])` — dataclasses with `to_dict()`.
  - `drc.run_drc(board: Path, out_json: Path, parity: bool = True, refill: bool = False) -> dict`; `drc.Waiver(type: str, count: int, ref: str | None, note: str)`; `drc.load_waivers(path: Path) -> list[Waiver]`; `drc.absolute_gate(report: dict, waivers: list[Waiver]) -> CheckResult` (name `"drc"`).
  - `testing.make_board(tmp: Path, size=(50.0, 50.0), layers: int = 2, netclasses: dict[str, dict] | None = None) -> Path` (writes board + `.kicad_pro` with net classes in the format `rc_common.load_rules` reads); `testing.add_fp(board, ref, lib, name, pos, rot=0.0, side="F", nets: dict[str, str] | None = None, locked=False)` (loads from `C:\Program Files\KiCad\10.0\share\kicad\footprints\<lib>.pretty`); `testing.add_track(board, net, pts, width, layer="F.Cu")`; `testing.add_zone(board, net, layer, rect, rule_area=False)`; `testing.shoelace(pts: list[tuple[float, float]]) -> float` (signed area, mm²; tests use `abs`); `testing.boost_fixture(tmp: Path, layers: int = 2) -> tuple[Path, Path]` (board, analyzer-style schematic JSON) with U1 `Package_TO_SOT_SMD:SOT-23-6` boost IC (pins VIN, SW, GND, FB, EN), L1 `Inductor_SMD:L_1210_3225Metric`, D1 `Diode_SMD:D_SOD-123`, C1 Cin / C2 Cout `Capacitor_SMD:C_1206_3216Metric`, C3 decoupling and R1/R2 FB divider `R_0603_1608Metric`, U2 `Package_SO:SOIC-8` as the sensitive MCU, J1 `Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical` input (locked); nets VIN, SW, VOUT, GND, FB, plus U2 signal nets.

- [ ] **Step 1: Write the failing tests**

```python
# test_safewrite.py
def test_assert_not_open_raises_with_lock_named(self):
    (self.proj / "~laemp.kicad_pro.lck").write_text("x")
    with self.assertRaises(safewrite.ProjectOpen) as cm:
        safewrite.assert_not_open(self.proj)
    self.assertIn("~laemp.kicad_pro.lck", str(cm.exception))

def test_apply_refuses_when_open_and_leaves_board_identical(self):   # Review Focus 1
    before = safewrite.file_hash(self.board)
    (self.proj / "~x.lck").write_text("x")
    with self.assertRaises(safewrite.ProjectOpen):
        safewrite.apply_candidate(self.cand, self.board, before, self.tmp / "bk")
    self.assertEqual(safewrite.file_hash(self.board), before)

def test_apply_refuses_on_hash_mismatch(self):
    with self.assertRaises(safewrite.HashMismatch):
        safewrite.apply_candidate(self.cand, self.board, "0" * 64, self.tmp / "bk")

def test_apply_backs_up_then_copies_board_only(self):
    pro_before = safewrite.file_hash(self.pro)
    bk = safewrite.apply_candidate(self.cand, self.board, safewrite.file_hash(self.board), self.tmp / "bk")
    self.assertTrue(bk.exists())
    self.assertEqual(safewrite.file_hash(self.board), safewrite.file_hash(self.cand))
    self.assertEqual(safewrite.file_hash(self.pro), pro_before)

# test_drc.py
def test_absolute_gate_passes_only_waived_items(self):
    report = {"violations": [{"type": "items_not_allowed"}] * 2, "unconnected_items": [], "schematic_parity": []}
    r = drc.absolute_gate(report, [drc.Waiver("items_not_allowed", 2, None, "A1 keepout")])
    self.assertTrue(r.passed)

def test_absolute_gate_fails_on_unconnected_and_extra_items(self):
    report = {"violations": [{"type": "clearance"}], "unconnected_items": [{}], "schematic_parity": []}
    r = drc.absolute_gate(report, [])
    self.assertFalse(r.passed)
    self.assertEqual({o.what for o in r.offenders}, {"clearance", "unconnected"})

# test_testing.py
def test_boost_fixture_loads_with_nets_and_lock(self):
    board_path, sch = testing.boost_fixture(self.tmp)
    b = pcbnew.LoadBoard(str(board_path))
    refs = {f.GetReference(): f for f in b.GetFootprints()}
    self.assertTrue({"U1", "L1", "D1", "C1", "C2", "C3", "R1", "R2", "U2", "J1"} <= set(refs))
    self.assertTrue(refs["J1"].IsLocked())
    self.assertEqual(refs["L1"].FindPadByNumber("1").GetNetname(), "VIN")
    self.assertIn("SW", json.loads(sch.read_text())["nets"])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\_pcbkit\tests -v`
Expected: FAIL / ERROR (`ModuleNotFoundError: pcbkit`)

- [ ] **Step 3: Implement the modules with the signatures above**

`drc.run_drc` shells `kicad-cli pcb drc [--schematic-parity] [--refill-zones --save-board] --format json --severity-all -o out board`. `absolute_gate` counts violations per `type` (plus `unconnected` and `parity`) and subtracts waiver counts; anything left is an offender with its position from the DRC item. The analyzer-style JSON in `boost_fixture` uses the kicad skill's field names: `components[]{reference,value,footprint,type}`, `nets{name:{pins:[{component,pin_number,pin_name,pin_type}]}}`, `subcircuits[]{center_ic,neighbor_components}`, `findings[]` with one `power_regulators` finding `{detector, topology:"boost", input_rail:"VIN", output_rail:"VOUT", inductor:{reference:"L1"}, ic:"U1"}`.

- [ ] **Step 4: Run tests to verify they pass**

Run: same command. Expected: all PASS.

- [ ] **Step 5: Commit**

```powershell
git add -- hardware/.claude/skills/_pcbkit
git commit -m "pcbkit: safe write, DRC gate, results and test fixtures" -- hardware/.claude/skills/_pcbkit
```

### Task 2: Constraint schema and width formula

**Files:**
- Create: `hardware/.claude/skills/_pcbkit/pcbkit/constraints.py`, `pcbkit/ipc.py`
- Test: `hardware/.claude/skills/_pcbkit/tests/test_constraints.py`, `test_ipc.py`

**Interfaces:**
- Consumes: nothing beyond `yaml`.
- Produces (dataclasses, all with `source: Source`):
  - `Source(kind: str, ref: str)` — kind in `{"datasheet","standard","heuristic","user"}`.
  - `Block(id: str, kind: str, anchor: str, members: list[str], side: str | None, source)`
  - `Loop(id: str, block: str, pads: list[tuple[str, str]], max_area_mm2: float, sw_net: str | None, max_sw_len_mm: float, source)` — `pads` in loop order, `(ref, pad_number)`.
  - `NetRule(net: str, current_a: float | None, min_width_mm: float, layers_allowed: list[str] | None, pour: bool, source)` — `current_a None` means TBD.
  - `KeepNear(ref: str, to_ref: str, to_pad: str, max_mm: float, source)`
  - `KeepApart(a: str, b: str, min_mm: float, source)` — each side a ref or `"net:<name>"`.
  - `LayerRule(layer: str, no_tracks: bool, forbidden_netclasses: list[str], source)`
  - `PourRule(net: str, layers: list[str], min_neck_mm: float, feeds_blocks: list[str], one_piece: bool, priority: int, source)`
  - `HeatCopper(ref: str, pad: str, min_area_mm2: float, vias: int, source)`
  - `Constraints(board: str, flow: list[str], blocks, loops, nets, keep_near, keep_apart, layers, pours, heat, fixed: list[str])` with property `tbd -> list[str]` (nets with `current_a is None`).
  - `load_constraints(path: Path) -> Constraints`, `save_constraints(c: Constraints, path: Path) -> None`, `validate(c: Constraints, board_refs: set[str], board_nets: set[str]) -> list[str]` (error strings; empty = valid).
  - `ipc.min_width_mm(current_a: float, copper_um: float, rise_c: float = 10.0, internal: bool = False) -> float`; `ipc.SOURCE_TEXT` (the Global Constraints source string).

- [ ] **Step 1: Write the failing tests**

```python
def test_min_width_reference_values(self):
    self.assertAlmostEqual(ipc.min_width_mm(1.5, 35), 0.525, delta=0.005)
    self.assertAlmostEqual(ipc.min_width_mm(1.5, 15, internal=True), 3.19, delta=0.02)
    self.assertAlmostEqual(ipc.min_width_mm(0.36, 15, internal=True), 0.446, delta=0.005)
    self.assertAlmostEqual(ipc.min_width_mm(2.2, 35), 0.891, delta=0.005)

def test_roundtrip_preserves_everything(self):
    c = sample_constraints()            # helper in the test building one of each rule
    save_constraints(c, self.tmp / "c.yaml")
    self.assertEqual(load_constraints(self.tmp / "c.yaml"), c)

def test_validate_rejects_rule_without_source(self):
    c = sample_constraints(); c.keep_near[0].source = None
    self.assertTrue(any("source" in e for e in validate(c, ALL_REFS, ALL_NETS)))

def test_validate_names_unknown_ref_and_net(self):        # Review Focus 2
    c = sample_constraints(); c.blocks[0].members.append("R99"); c.nets[0].net = "GHOST"
    errs = validate(c, ALL_REFS, ALL_NETS)
    self.assertTrue(any("R99" in e for e in errs)); self.assertTrue(any("GHOST" in e for e in errs))

def test_tbd_lists_nets_without_current(self):
    c = sample_constraints(); c.nets[0].current_a = None
    self.assertEqual(c.tbd, [c.nets[0].net])
```

- [ ] **Step 2: Run tests to verify they fail** — same command as Task 1. Expected: ERROR (`cannot import name 'constraints'`).

- [ ] **Step 3: Implement** with `yaml.safe_dump(asdict(c), sort_keys=False)`; load rebuilds the dataclasses (tuples for loop pads). Thickness in mil = `copper_um / 25.4`; width mm = `A / thickness_mil * 0.0254`.

- [ ] **Step 4: Run tests to verify they pass.** Expected: all PASS.

- [ ] **Step 5: Commit** — `git add -- hardware/.claude/skills/_pcbkit` and `git commit -m "pcbkit: constraint schema and IPC width" -- hardware/.claude/skills/_pcbkit`.

### Task 3: Extract the A* router from kicad-route-cleanup

**Files:**
- Modify: `hardware/.claude/skills/kicad-route-cleanup/scripts/rc_common.py` (add `grid_route`)
- Modify: `hardware/.claude/skills/kicad-route-cleanup/scripts/route_fix.py` (`astar` becomes a thin wrapper)
- Test: `hardware/.claude/skills/kicad-route-cleanup/tests/_paths.py`, `test_grid_route.py`

**Interfaces:**
- Consumes: `rc_common.Ctx`, `Ctx.path_clear`.
- Produces: `rc_common.grid_route(ctx: Ctx, net: str, netclass: str, layer: int, A: tuple[float, float], B: tuple[float, float], W: float, grid: float = 0.1, span: float = 6.0, skip_pads=None) -> list[tuple[float, float]] | None` — same algorithm and results as today's `astar` (0/45/90° moves, turn penalty, no acute turns), returned path compressed and exact-clearance-checked.

- [ ] **Step 1: Record the regression baseline before touching code.** Copy the laemp project with `pcbkit.safewrite.scratch_copy` to `<scratchpad>\t3\before`, run `route_fix.py <copy> --pass reroute`, record `file_hash` of the result in `<scratchpad>\t3\baseline.txt`.

- [ ] **Step 2: Write the failing tests**

```python
def test_routes_around_obstacle_with_45_90_moves(self):
    # make_board + two 0603 pads on net "A" at (10,25) and (40,25), a foreign track on "B" across x=25
    pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10, 25), (40, 25), 0.25)
    self.assertIsNotNone(pts)
    self.assertTrue(all(rc_common.is_45(a, c) for a, c in zip(pts, pts[1:])))
    self.assertTrue(ctx.path_clear(pts, "A", "Default", pcbnew.F_Cu, 0.25))

def test_returns_none_when_walled_off(self):
    # pad A enclosed by a foreign-net track ring
    self.assertIsNone(rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10, 25), (40, 25), 0.25))
```

- [ ] **Step 3: Run tests to verify they fail.** Run: `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\kicad-route-cleanup\tests -v`. Expected: ERROR (`no attribute 'grid_route'`).

- [ ] **Step 4: Move the body of `route_fix.astar` into `rc_common.grid_route`**, taking net/netclass/layer explicitly instead of a `Chain`; `astar(ctx, ch, A, B, W, grid, span)` calls it with `ch.net, ch.netclass, ch.layer`.

- [ ] **Step 5: Run tests, then the regression.** Unit tests PASS. Repeat Step 1 into `<scratchpad>\t3\after`; the hash equals `baseline.txt`.

- [ ] **Step 6: Commit** — `git add -- hardware/.claude/skills/kicad-route-cleanup/scripts/rc_common.py hardware/.claude/skills/kicad-route-cleanup/scripts/route_fix.py hardware/.claude/skills/kicad-route-cleanup/tests` then commit the same paths with `"kicad-route-cleanup: extract grid_route for reuse"`.

## Phase 2 — layout-gate

### Task 4: Gate framework, width / mixed / routing / layer / DRC checks, CLI

**Files:**
- Create: `hardware/.claude/skills/layout-gate/SKILL.md`
- Create: `hardware/.claude/skills/layout-gate/scripts/gate.py` (CLI), `gatectx.py`, `checks/__init__.py`, `checks/widths.py`, `checks/routing.py`, `checks/layers.py`
- Test: `hardware/.claude/skills/layout-gate/tests/_paths.py`, `test_widths.py`, `test_routing_layers.py`, `test_cli.py`

**Interfaces:**
- Consumes: `pcbkit.constraints`, `pcbkit.results`, `pcbkit.drc`, `rc_common.Ctx/Graph/Chain`, `route_audit.audit(path, neck=1.2) -> dict`.
- Produces:
  - `gatectx.GateCtx(board_path: Path)` with `.board`, `.rc` (`rc_common.Ctx`), `.pad(ref, num) -> PAD`, `.pads_of_net(net) -> list[PAD]`, `.tracks_of_net(net) -> list[PCB_TRACK]`, `.layer_id(name) -> int`.
  - Check functions, each `(g: GateCtx, c: Constraints) -> CheckResult`: `widths.check_min_width` (name `"width"`), `widths.check_mixed` (`"mixed_width"`), `routing.check_routing` (`"routing"`: detours, via hops, single-layer vias, sharp/acute corners from `route_audit`), `layers.check_layers` (`"layers"`).
  - `gate.run_gate(board: Path, c: Constraints, waivers: list[Waiver], stage: str) -> list[CheckResult]` — `stage` in `{"placement","routed"}`; registry `CHECKS = {"placement": [...], "routed": [...]}` that Task 5 extends.
  - CLI: `gate.py <board> --constraints c.yaml [--waivers w.yaml] [--stage routed] [--json out.json] [--md out.md]`; exit 0 pass, 1 fail, 2 error. The Markdown report has one row per check (value, limit, pass) then the worst 10 offenders per failing check with coordinates, then a "TBD currents" list.

- [ ] **Step 1: Write the failing tests**

```python
def test_min_width_flags_track_below_constraint_not_class(self):
    # boost_fixture; NetRule(VOUT, 0.36, min_width_mm=0.5); VOUT track 0.4 mm wide (class Default 0.2)
    r = widths.check_min_width(g, c)
    self.assertFalse(r.passed); self.assertEqual(r.offenders[0].what, "VOUT")

def test_tbd_net_checked_at_class_width_and_noted(self):   # Review Focus 5
    c.nets[0].current_a = None
    r = widths.check_min_width(g, c)
    self.assertTrue(any("TBD" in n for n in r.notes))

def test_mixed_width_zero_allowed_beyond_neck(self):
    # one VOUT run: 2 mm at 0.5 then 3 mm at 0.3 between two pads
    self.assertFalse(widths.check_mixed(g, c).passed)

def test_layer_rule_no_tracks_on_plane(self):
    # 4-layer fixture, LayerRule("In1.Cu", no_tracks=True); one GND track on In1
    self.assertFalse(layers.check_layers(g, c).passed)

def test_cli_exit_codes_and_report(self):
    rc = run_cli(board, cfile, "--stage", "routed", "--md", md)
    self.assertEqual(rc, 1); self.assertIn("| width |", md.read_text())
```

- [ ] **Step 2: Run to verify failure.** `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\layout-gate\tests -v` → ERROR.

- [ ] **Step 3: Implement.** Width per net = `NetRule.min_width_mm`, or the net-class width when the net has no rule or `current_a is None` (note "TBD"). Mixed width reuses cleanup's chain logic (`is_neck` with neck 1.2 mm). Routing check passes when detours = 0, via hops = 0, single-layer vias = 0, acute corners = 0; sharp 90° corners are reported but don't fail. The DRC check is `pcbkit.drc.absolute_gate` on `run_drc(board, …, parity=True, refill=True)` against a scratch copy (the gate never writes the input board). `SKILL.md`: when to use (any board, before accepting placement or routing, or to compare two boards), the CLI, how to read the report, waivers.

- [ ] **Step 4: Run to verify pass.** All PASS.

- [ ] **Step 5: Commit** `hardware/.claude/skills/layout-gate` by path: `"layout-gate: framework, width, routing, layer and DRC checks"`.

### Task 5: Loop, proximity and pour checks

**Files:**
- Create: `hardware/.claude/skills/layout-gate/scripts/checks/loops.py`, `checks/proximity.py`, `checks/pours.py`
- Modify: `hardware/.claude/skills/layout-gate/scripts/gate.py` (register checks)
- Test: `hardware/.claude/skills/layout-gate/tests/test_loops.py`, `test_proximity.py`, `test_pours.py`

**Interfaces:**
- Consumes: Task 4's `GateCtx`, `CHECKS`.
- Produces: `loops.loop_polygon(g, loop: Loop, routed: bool) -> list[tuple[float, float]]`; `loops.check_loops(g, c, routed: bool) -> CheckResult` (`"loops"`; value = worst area/limit ratio; at the routed stage it also fails when `sw_node_length(loop.sw_net) > loop.max_sw_len_mm`); `loops.sw_node_length(g, net: str) -> float`; `proximity.check_proximity(g, c) -> CheckResult` (`"proximity"`); `pours.check_pours(g, c) -> CheckResult` (`"pours"`); `pours.neck_ok(zone_poly: SHAPE_POLY_SET, pads: list[PAD], width_mm: float) -> bool`.

Loop polygon algorithm (not fixed by the signature):
- Placement stage (`routed=False`): polygon through the pad centres in `loop.pads` order.
- Routed stage: for each consecutive pad pair, if both pads are on the same footprint the leg is a straight line; otherwise they share a net and the leg is the shortest copper path between them over that net's tracks and vias (Dijkstra on segment endpoints, any layer); if the net reaches them only through a pour, the leg is a straight line. Area = shoelace over the concatenated legs, absolute value. Duplicate consecutive pads (exposed pad numbered twice) are dropped.

Neck check: deflate the zone's filled polygon by `width_mm/2 − 0.01`; the neck is OK when all fed pads' centres fall in the same outline of the deflated polygon.

- [ ] **Step 1: Write the failing tests**

```python
def test_loop_area_placement_stage(self):
    # four loop pads at the corners of a 4 x 5 mm rectangle
    self.assertAlmostEqual(abs(shoelace(loops.loop_polygon(g, loop, routed=False))), 20.0, delta=0.1)

def test_loop_fails_over_limit(self):
    loop.max_area_mm2 = 15
    self.assertFalse(loops.check_loops(g, c, routed=False).passed)

def test_routed_leg_follows_copper(self):
    # same loop, one leg routed as a U-shaped track that adds 2 x 3 mm
    self.assertAlmostEqual(abs(shoelace(loops.loop_polygon(g, loop, routed=True))), 26.0, delta=0.3)

def test_sw_node_too_long_fails_routed(self):
    # SW routed as 7 mm of track, max_sw_len_mm 5
    r = loops.check_loops(g, c, routed=True)
    self.assertFalse(r.passed); self.assertIn("SW", {o.what for o in r.offenders})

def test_keep_near_and_keep_apart(self):
    # C3 6 mm from U1 VIN pad with max 2.0; L1 3 mm from U2 with min 5.0
    r = proximity.check_proximity(g, c)
    self.assertEqual({o.what for o in r.offenders}, {"C3", "L1~U2"})

def test_pour_neck_too_narrow(self):
    # VOUT zone: two 6x6 mm squares joined by a 0.3 mm bridge; rule min_neck_mm 0.5
    self.assertFalse(pours.check_pours(g, c).passed)

def test_pour_rules_on_two_layer_board(self):              # Review Focus 3
    # 2-layer fixture, PourRule(GND, ["F.Cu","B.Cu"], one_piece=True), solid fills
    self.assertTrue(pours.check_pours(g, c).passed)
```

- [ ] **Step 2: Run to verify failure.** Same command → ERROR.
- [ ] **Step 3: Implement** per the algorithm above; pours also fail when a fed pad isn't covered by its pour's fill or a `one_piece` zone fills to more than one outline per layer. Register: placement stage → `loops(routed=False)`, `proximity`; routed stage → all checks.
- [ ] **Step 4: Run to verify pass.** All PASS.
- [ ] **Step 5: Commit** `hardware/.claude/skills/layout-gate` by path: `"layout-gate: loop, proximity and pour checks"`.

## Phase 3 — layout-constraints

### Task 6: Function blocks and flow order

**Files:**
- Create: `hardware/.claude/skills/layout-constraints/scripts/blocks.py`, `flow.py`
- Test: `hardware/.claude/skills/layout-constraints/tests/_paths.py`, `test_blocks.py`, `fixtures/two_cells_sch.json`

**Interfaces:**
- Consumes: analyzer schematic JSON (fields as in Task 1), `pcbkit.constraints.Block/Source`.
- Produces: `blocks.find_blocks(sch: dict, board_refs: set[str], rail_nets: set[str]) -> list[Block]`; `blocks.rail_nets(sch: dict) -> set[str]` (GND + nets named as power rails or with ≥ 8 pins); `flow.flow_order(blocks: list[Block], sch: dict) -> list[str]`.

Block algorithm:
1. Anchors: each IC/module/connector (`type` in `ic, module, connector`) and each LED with ≥ 4 pads. Kind from regulator findings (`topology` → `buck`/`boost`/`ldo`), else from type (`mcu` for modules/ICs with ≥ 20 pins, `connector`, `led`, `ic`).
2. Seed members from `subcircuits[].neighbor_components` of the anchor.
3. Assign every remaining part to the anchor with the shortest path over non-rail nets (BFS through passives, max depth 3); ties → the anchor sharing the most nets. Parts reachable only over rails go to a `misc` block.
4. A part claimed by two subcircuits goes to the anchor it shares the most non-rail nets with.
5. All blocks get `source=Source("heuristic","schematic topology")`.

Flow: topological order on the directed graph "block A feeds block B" when A's regulator `output_rail` (or connector power pin net) is B's supply net; ties broken by connector blocks first, `mcu` last; disconnected blocks appended in name order.

- [ ] **Step 1: Write the failing tests**

```python
def test_boost_block_holds_its_loop_parts(self):
    blocks = find_blocks(sch, refs, rail_nets(sch))
    u1 = next(b for b in blocks if b.anchor == "U1")
    self.assertEqual(u1.kind, "boost")
    self.assertTrue({"L1", "D1", "C1", "C2", "R1", "R2", "C3"} <= set(u1.members))

def test_every_part_in_exactly_one_block(self):
    members = [m for b in find_blocks(sch, refs, rail_nets(sch)) for m in [b.anchor, *b.members]]
    self.assertEqual(sorted(members), sorted(refs))

def test_two_cells_share_nothing(self):          # fixtures/two_cells_sch.json: two identical boost cells on one VIN
    blocks = find_blocks(sch2, refs2, rail_nets(sch2))
    self.assertEqual(len([b for b in blocks if b.kind == "boost"]), 2)

def test_flow_input_before_converter_before_mcu(self):
    order = flow_order(blocks, sch)
    self.assertLess(order.index("J1"), order.index("U1")); self.assertLess(order.index("U1"), order.index("U2"))
```

Block ids are the anchor ref.

- [ ] **Step 2: Run to verify failure.** `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\layout-constraints\tests -v` → ERROR.
- [ ] **Step 3: Implement** per the algorithm.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** `hardware/.claude/skills/layout-constraints` by path: `"layout-constraints: function blocks and flow order"`.

### Task 7: Loops, net widths, proximity, layer/pour rules, datasheet merge, CLI, SKILL.md

**Files:**
- Create: `hardware/.claude/skills/layout-constraints/SKILL.md`
- Create: `hardware/.claude/skills/layout-constraints/scripts/loops.py`, `widths.py`, `proximity.py`, `board_rules.py`, `datasheet_rules.py`, `build_constraints.py` (CLI)
- Create: `hardware/.claude/skills/layout-constraints/references/datasheet-rules.md` (format + how to read a layout section into rules), `references/board-rules.md` (format of `board_rules.yaml`)
- Test: `hardware/.claude/skills/layout-constraints/tests/test_loops.py`, `test_widths.py`, `test_proximity.py`, `test_build.py`

**Interfaces:**
- Consumes: Task 6, `pcbkit.ipc.min_width_mm`, `pcbkit.constraints.*`.
- Produces:
  - `loops.find_loops(blocks, sch) -> list[Loop]` — ordered hot-loop pads per converter:
    | topology | loop pad order |
    |---|---|
    | boost (async) | IC.SW → D.anode, D.cathode → Cout.+, Cout.− → IC.GND |
    | boost (sync, no diode) | IC.SW, IC.VOUT → Cout.+, Cout.− → IC.GND |
    | buck (async) | Cin.+ → IC.VIN, IC.SW → D.cathode, D.anode → Cin.− |
    | buck (sync) | Cin.+ → IC.VIN, IC.GND → Cin.− |

    Cin/Cout = the capacitor between that rail and GND with the shortest pin path to the IC (smallest value if tied). Pins found by `pin_name` (`SW`/`LX`, `VIN`/`IN`, `GND`/`PGND`, `VOUT`/`OUT`). If a pin can't be identified, the loop is not emitted and the block is listed in the summary as "loop unknown".
  - `widths.net_rules(sch, board_stack: dict[str, float], currents: dict[str, float | None], netclass_width: dict[str, float]) -> list[NetRule]` — `board_stack` maps copper layer → µm; `min_width_mm` = the IPC width for the thinnest copper the net may use (`layers_allowed`), never below the net-class width; `current_a None` → net-class width, source `heuristic`.
  - `proximity.rules(blocks, loops, sch) -> tuple[list[KeepNear], list[KeepApart]]` — decoupling: a cap with one pin on an IC supply pin's net and the other on GND → `KeepNear(cap, ic, supply_pad, 2.0)`; FB divider parts → `KeepNear(r, ic, fb_pad, 3.0)`; `KeepApart("net:<sw_net>", <sensitive ref>, 5.0)` and `KeepApart(<inductor>, <sensitive ref>, 5.0)` for every `mcu` block anchor.
  - `board_rules.load(path) -> dict` with keys `currents`, `layers` (→ `LayerRule`), `pours` (→ `PourRule`), `sides` (block id → side), `sensitive` (extra refs), `fixed` (refs). User rules win over generated ones.
  - `datasheet_rules.merge(c: Constraints, path: Path) -> list[str]` — reads agent-written entries `{kind: keep_near|keep_apart|loop_target|heat_copper, refs/pins/value, source: "<MPN> datasheet p.<n>"}`; a datasheet rule replaces the heuristic rule it conflicts with; returns errors for refs/pins not on the board.
  - CLI: `build_constraints.py <board> --schematic-json sch.json --layout-dir <project>/layout --out <project>/layout/constraints.yaml`; prints a summary (blocks with member counts, loops, net rules, TBD currents, "loop unknown" blocks, datasheet rules applied/skipped) and exits 1 if `validate` fails.

- [ ] **Step 1: Write the failing tests**

```python
def test_boost_loop_order(self):
    (loop,) = find_loops(blocks, sch)
    self.assertEqual([r for r, _ in loop.pads], ["U1", "D1", "D1", "C2", "C2", "U1"])
    self.assertEqual(loop.sw_net, "SW"); self.assertEqual(loop.max_area_mm2, 30)

def test_loop_unknown_when_sw_pin_missing(self):
    sch_no_sw = rename_pin(sch, "U1", "SW", "P5")
    self.assertEqual(find_loops(blocks, sch_no_sw), [])

def test_width_uses_thinnest_allowed_copper_and_class_floor(self):
    rules = {r.net: r for r in net_rules(sch, {"F.Cu": 35, "In2.Cu": 15, "B.Cu": 35}, {"VOUT": 1.5, "FB": None}, {"VOUT": 0.2, "FB": 0.2})}
    self.assertAlmostEqual(rules["VOUT"].min_width_mm, 0.525, delta=0.005)  # layers_allowed outer only via default power rule
    self.assertIsNone(rules["FB"].current_a); self.assertEqual(rules["FB"].min_width_mm, 0.2)

def test_decoupling_and_keep_apart(self):
    near, apart = proximity.rules(blocks, loops, sch)
    self.assertIn(("C3", "U1"), {(k.ref, k.to_ref) for k in near})
    self.assertIn(("net:SW", "U2"), {(k.a, k.b) for k in apart})

def test_build_writes_valid_file_and_lists_tbd(self):   # Review Focus 5
    out, rc = run_build(board, sch_path, layout_dir)     # board_rules.yaml with currents: {VOUT: 1.5}
    self.assertEqual(rc, 0)
    self.assertIn("TBD", out)                            # other power nets without currents listed
    self.assertEqual(validate(load_constraints(layout_dir / "constraints.yaml"), refs, nets), [])

def test_datasheet_rule_overrides_heuristic(self):
    # datasheet_rules.yaml: keep_near C3 -> U1 pad 5 max 1.0, source "TPS61023 datasheet p.18"
    c = build(...); k = next(k for k in c.keep_near if k.ref == "C3")
    self.assertEqual((k.max_mm, k.source.kind), (1.0, "datasheet"))
```

Default `layers_allowed` for nets with `current_a ≥ 0.5` A: outer layers only (source `heuristic`, "thin inner copper").

- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.** `SKILL.md` describes the agent's part, which no script does: sync datasheets with the datasheets skill (ask the user before downloading; list file, source and size), open the pages `datasheet_page_selector` marks `layout_guide` for converter, crystal and RF parts and parts with an explicit layout section, and write `datasheet_rules.yaml` entries only for advice that names parts/pins and a checkable value; skip generic advice. Then run the CLI, show the summary, and ask the user to fill TBD currents in `board_rules.yaml` or accept net-class widths.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** `hardware/.claude/skills/layout-constraints` by path: `"layout-constraints: loops, widths, proximity, rules merge and CLI"`.

## Phase 4 — pcb-place

### Task 8: Locks, strip, in-block placement

**Files:**
- Create: `hardware/.claude/skills/pcb-place/scripts/locks.py`, `strip.py`, `intra.py`, `geom.py`
- Test: `hardware/.claude/skills/pcb-place/tests/_paths.py`, `test_locks_strip.py`, `test_intra.py`

**Interfaces:**
- Consumes: `pcbkit.constraints`, `pcbkit.safewrite.assert_not_open`, `pcbkit.testing`.
- Produces:
  - `locks.locked_refs(board) -> list[str]`; `locks.propose_locks(board, c: Constraints) -> list[str]` (refs whose prefix is `J`, `H`, `FID`, `TP`, `MH`, plus `c.fixed`, plus modules with an antenna keepout); `locks.apply_locks(board_path: Path, refs: list[str]) -> None` (calls `assert_not_open` on the board's folder first).
  - `strip.strip_copper(board) -> dict[str, int]` (removes tracks, vias, arcs and zones that aren't rule areas; returns counts).
  - `geom.courtyard(fp) -> SHAPE_POLY_SET` (F/B.CrtYd, fallback pad bbox + 0.25 mm); `geom.Rect`, `geom.overlaps(a, b) -> bool`.
  - `intra.place_block(board, block: Block, loops: list[Loop], near: list[KeepNear], anchor_pose: tuple[float, float, float] | None, obstacles: list[SHAPE_POLY_SET]) -> dict[str, tuple[float, float, float]]` (ref → x, y, rotation in board coordinates when `anchor_pose` given, else block-local with anchor at origin); `intra.block_outline(board, poses) -> geom.Rect` (union of courtyards + 1.0 mm margin).

In-block algorithm:
1. Anchor at its pose (locked anchor → its real pose; else origin, rotation 0).
2. Loop parts in loop order: try positions on a 0.25 mm grid within 8 mm of the pad they connect to, rotations 0/90/180/270; pick the one minimising (loop polygon area so far) + 0.2 × (connection length to placed parts); courtyards must not overlap placed parts or obstacles.
3. Keep-near parts: same search, minimising distance to `to_pad`; must meet `max_mm` or the block is reported as "keep-near unmet: <ref>".
4. Remaining members: same search, minimising connection length.
5. Deterministic: candidates sorted, no randomness.

- [ ] **Step 1: Write the failing tests**

```python
def test_strip_keeps_rule_areas(self):
    counts = strip.strip_copper(b)
    self.assertEqual(len(list(b.Tracks())), 0)
    self.assertTrue(all(z.GetIsRuleArea() for z in b.Zones()))

def test_apply_locks_refuses_when_open(self):      # Review Focus 1 (lock-setting path)
    (proj / "~x.lck").write_text("x")
    with self.assertRaises(safewrite.ProjectOpen):
        locks.apply_locks(board_path, ["J1"])

def test_propose_includes_connector_and_fixed(self):
    c.fixed = ["U2"]
    self.assertTrue({"J1", "U2"} <= set(locks.propose_locks(b, c)))

def test_boost_block_tight_loop_and_decoupling(self):
    poses = intra.place_block(b, u1_block, [loop], near, None, [])
    apply_poses(b, poses)
    self.assertLessEqual(abs(shoelace(loops.loop_polygon(g, loop, routed=False))), 30)
    self.assertLessEqual(pad_dist(b, "C3", "U1", "1"), 2.0)
    self.assertFalse(any_courtyard_overlap(b, u1_block))
```

(`loops.loop_polygon` imported from layout-gate via `_paths.py`.)

- [ ] **Step 2: Run to verify failure.** `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\pcb-place\tests -v` → ERROR.
- [ ] **Step 3: Implement** per the algorithm.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** `hardware/.claude/skills/pcb-place` by path: `"pcb-place: locks, strip and in-block placement"`.

### Task 9: Block arrangement, CLI, renders, checkpoint report, SKILL.md

**Files:**
- Create: `hardware/.claude/skills/pcb-place/SKILL.md`, `scripts/inter.py`, `scripts/place.py` (CLI), `scripts/render_blocks.py`
- Test: `hardware/.claude/skills/pcb-place/tests/test_inter.py`, `test_place_cli.py`

**Interfaces:**
- Consumes: Task 8, layout-gate `gate.run_gate(..., stage="placement")`, `pcbkit.safewrite.scratch_copy`.
- Produces:
  - `inter.place_blocks(blocks: list[BlockGeom], flow: list[str], area: SHAPE_POLY_SET, obstacles: list[SHAPE_POLY_SET], apart: list[KeepApart], nets: dict[tuple[str, str], int], seed: int = 1) -> dict[str, tuple[float, float, float]]` — `BlockGeom(id, rect: Rect, pinned: bool, pose)`; returns block id → (x, y, rot) for unpinned blocks; raises `inter.NoFit(block_id)`.
  - `render_blocks.render(board: Path, c: Constraints, out_png: Path, side: str) -> None` (courtyards filled per block colour, block ids labelled, loop polygons outlined in red).
  - CLI: `place.py <board> --constraints c.yaml --work DIR [--seed 1] [--lock "J1,J2,…"]` → `DIR/proj/<name>.kicad_pcb` (placed), `DIR/placement.md`, `DIR/top.png`, `DIR/bottom.png`. Exit 3 when no part is locked and `--lock` not given (message lists `propose_locks`); exit 4 on `NoFit`, naming the block; exit 1 when the placement gate fails (outputs still written).

Arrangement algorithm (simulated annealing, seeded):
- State: pose per unpinned block (position on a 0.5 mm grid, rotation 0/90/180/270). Pinned blocks (locked anchor) are fixed; their free members were placed around the anchor by `intra` first and count as obstacles.
- Hard limits: block rect inside `area` (outline deflated by copper-to-edge clearance), no overlap with obstacles or other blocks. Initial state: blocks laid along the flow order in rows, largest first; if no legal initial state, raise `NoFit` for the first block that can't be placed.
- Cost: Σ over block pairs `nets[(a, b)] × centre distance` (power-rail connections weighted ×2) + 50 × Σ keep-apart shortfall (mm) + 2 × flow-order inversions along the main axis.
- Schedule: T0 = 10 % of initial cost, ×0.995 per step, 20 000 steps, moves = shift ≤ 5 mm, rotate, swap two same-size blocks.

- [ ] **Step 1: Write the failing tests**

```python
def test_blocks_inside_and_apart(self):
    poses = inter.place_blocks(geoms, flow, area, [], [KeepApart("U1", "U2", 5.0, src)], nets)
    self.assertTrue(all_inside(poses, area)); self.assertGreaterEqual(block_gap(poses, "U1", "U2"), 5.0)

def test_deterministic_for_seed(self):
    self.assertEqual(inter.place_blocks(*args, seed=7), inter.place_blocks(*args, seed=7))

def test_no_fit_names_block(self):                        # Review Focus 4
    with self.assertRaises(inter.NoFit) as cm:
        inter.place_blocks(geoms_too_big, flow, tiny_area, [], [], nets)
    self.assertEqual(cm.exception.args[0], "U1")

def test_cli_refuses_without_locks(self):
    rc, out = run_place(board_unlocked, cfile, work)
    self.assertEqual(rc, 3); self.assertIn("J1", out)

def test_cli_end_to_end_boost(self):
    rc, out = run_place(board_with_J1_locked, cfile, work)
    self.assertEqual(rc, 0)
    for f in ("placement.md", "top.png", "bottom.png"): self.assertTrue((work / f).exists())
    self.assertEqual(locked_pose(work / "proj" / "boost.kicad_pcb", "J1"), locked_pose(board_with_J1_locked, "J1"))
```

- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement.** `place.py` order: `scratch_copy` → apply `--lock` on the copy → refuse if none locked → `strip_copper` → `intra` for pinned blocks → `intra` (block-local) for the rest → `inter` → apply poses (side from `Block.side` or the anchor's current side; no flips otherwise) → save → placement gate → renders → `placement.md` (gate table, loop areas vs limits, keep-near/apart results, total connection length, moved/locked counts). `SKILL.md`: workflow (constraints first; propose locks and get the user's yes; run; **stop and show the user `placement.md` and both renders; wait for accept / changes / extra locks before routing**), options, exit codes.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** `hardware/.claude/skills/pcb-place` by path: `"pcb-place: block arrangement, CLI and checkpoint report"`.

## Phase 5 — pcb-route

### Task 10: Critical loops, power tracks, sensitive signals

**Files:**
- Create: `hardware/.claude/skills/pcb-route/scripts/critical.py`, `power.py`, `signals.py`, `routelog.py`
- Test: `hardware/.claude/skills/pcb-route/tests/_paths.py`, `test_critical.py`, `test_power_signals.py`

**Interfaces:**
- Consumes: `rc_common.Ctx`, `rc_common.grid_route` (Task 3), `pcbkit.constraints`.
- Produces:
  - `routelog.RouteLog` with `routed: list[str]`, `failed: list[tuple[str, str]]` (net, reason), `to_dict()`.
  - `critical.route_loops(ctx, c: Constraints) -> RouteLog` — each loop leg between pads of different footprints is routed on the footprints' side at `max(net rule width, class width)`; legs routed shortest-first; routed tracks set locked.
  - `power.route_power(ctx, c: Constraints, skip_nets: set[str]) -> RouteLog` — nets with a `NetRule` and `pour False`, pads joined in minimum-spanning-tree order, only on `layers_allowed`, width = `min_width_mm`; locked.
  - `signals.route_sensitive(ctx, c: Constraints) -> RouteLog` — FB nets and nets of `mcu` blocks that pass within 10 mm of a switching block; keep-apart regions inflated by `min_mm` are added as obstacles; Default width; locked.

- [ ] **Step 1: Write the failing tests**

```python
def test_loop_legs_routed_wide_and_short(self):
    log = critical.route_loops(ctx, c)
    self.assertEqual(log.failed, [])
    self.assertTrue(all(t.GetWidth() >= pcbnew.FromMM(0.5) for t in ctx.board.Tracks() if t.GetNetname() in {"SW", "VOUT"}))
    self.assertLessEqual(abs(shoelace(loops.loop_polygon(g, loop, routed=True))), 30)

def test_power_respects_layers_allowed(self):
    log = power.route_power(ctx4, c4, skip_nets=set())     # 4-layer fixture, VOUT outer-only
    self.assertFalse(any(t.GetLayerName().startswith("In") for t in ctx4.board.Tracks() if t.GetNetname() == "VOUT"))

def test_sensitive_route_keeps_away_from_sw(self):
    log = signals.route_sensitive(ctx, c)
    self.assertIn("U2_SIG", log.routed)
    self.assertGreaterEqual(min_dist_tracks(ctx.board, "U2_SIG", "SW"), 5.0)   # test-local helper
```

- [ ] **Step 2: Run to verify failure.** `& $py -I -W ignore -m unittest discover -s hardware\.claude\skills\pcb-route\tests -v` → ERROR.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** `hardware/.claude/skills/pcb-route` by path: `"pcb-route: critical loops, power and sensitive routing"`.

### Task 11: Pour generation, stitching and thermal vias

**Files:**
- Create: `hardware/.claude/skills/pcb-route/scripts/pours.py`, `vias.py`
- Test: `hardware/.claude/skills/pcb-route/tests/test_pours.py`

**Interfaces:**
- Consumes: `pcbkit.constraints.PourRule/HeatCopper`, layout-gate `pours.neck_ok`.
- Produces: `pours.make_pours(board, c: Constraints) -> list[ZONE]`; `pours.refill(board) -> None` (`ZONE_FILLER`); `vias.add_thermal_vias(board, c) -> int`; `vias.add_stitching(board, net: str = "GND", pitch_mm: float = 4.0) -> int`.

Pour outline algorithm:
1. For each `PourRule` with `feeds_blocks`: hull = union of the fed blocks' member courtyards on the rule's layers, inflated by 1.0 mm.
2. Join hulls with corridors along the minimum spanning tree of hull centres; corridor width = `max(2 × min_neck_mm, 2.0)` mm.
3. Clip to the board outline deflated by the copper-to-edge clearance, minus rule-area keepouts on that layer.
4. Priority = `PourRule.priority`; a GND rule with no `feeds_blocks` covers the whole outline (fills and planes), priority 0.
5. After `refill`, any rule whose `neck_ok` fails gets its corridor widened by 1 mm and refilled, up to 3 times; then reported.

Thermal vias: for each `HeatCopper`, a grid of `vias` vias (0.3 mm drill / 0.6 mm pad unless the net class says otherwise) inside the pad, on the pad's net. Stitching: GND vias on a `pitch_mm` grid wherever a GND fill exists on every copper layer at that point and no other copper is within clearance; none inside keepouts.

- [ ] **Step 1: Write the failing tests**

```python
def test_pour_covers_fed_pads_and_neck(self):
    zones = pours.make_pours(b, c); pours.refill(b)
    self.assertTrue(gate_pours.check_pours(g, c).passed)

def test_two_layer_board_no_inner_names(self):            # Review Focus 3
    zones = pours.make_pours(b2, c2)
    self.assertTrue(all(z.GetLayerName() in {"F.Cu", "B.Cu"} for z in zones))

def test_thermal_vias_inside_pad(self):
    n = vias.add_thermal_vias(b, c)                        # HeatCopper(U1, "7", vias=4)
    self.assertEqual(n, 4); self.assertTrue(all(pad_contains(b, "U1", "7", v.GetPosition()) for v in new_vias(b)))

def test_no_stitching_in_keepout(self):
    vias.add_stitching(b4, "GND", 4.0)
    self.assertFalse(any(in_keepout(b4, v.GetPosition()) for v in b4.Tracks() if v.Type() == pcbnew.PCB_VIA_T))
```

- [ ] **Step 2: Run to verify failure.**
- [ ] **Step 3: Implement** per the algorithm, using `SHAPE_POLY_SET.BooleanAdd/BooleanSubtract/Inflate/Deflate`.
- [ ] **Step 4: Run to verify pass.**
- [ ] **Step 5: Commit** `hardware/.claude/skills/pcb-route` by path: `"pcb-route: pours, thermal and stitching vias"`.

### Task 12: Freerouting stage, orchestrator, cleanup hand-off, SKILL.md

**Files:**
- Create: `hardware/.claude/skills/pcb-route/SKILL.md`, `scripts/freeroute.py`, `scripts/route.py` (CLI), `references/freerouting.md` (moved lessons from `kicad-route-cleanup/references/move-and-reroute.md` "Freerouting on a board with inner plane layers"; leave a pointer there)
- Test: `hardware/.claude/skills/pcb-route/tests/test_freeroute.py`, `test_route_cli.py`

**Interfaces:**
- Consumes: Tasks 10–11, `pcbkit.config.freerouting_exe`, `pcbkit.drc.run_drc`, `pcbkit.safewrite.scratch_copy`, cleanup's `run_cleanup.py` CLI, layout-gate `run_gate`.
- Produces:
  - `freeroute.patch_dsn(src: Path, dst: Path, plane_layers: list[str]) -> None` (sets `(type power)` on plane layers, removes their `wire_keepout`s).
  - `freeroute.run(board, work: Path, plane_layers: list[str], passes: int = 30) -> dict` (export DSN with `pcbnew.ExportSpecctraDSN`, patch, run `freerouting-cli.exe -de in.dsn -do out.ses -mp <passes> -mt 1`, import with `pcbnew.ImportSpecctraSES`; returns `{"unrouted": int, "log": str}`).
  - `freeroute.post_clean(board_path: Path, c: Constraints, plane_layers: list[str], max_rounds: int = 5) -> dict` — removes tracks on plane layers; removes tracks/vias added on pour nets unless removing them leaves the net unconnected (then restores and reports); removes DRC `track_dangling`/`via_dangling` items by net + position, repeating until none or `max_rounds`.
  - CLI: `route.py <placed board> --constraints c.yaml --work DIR [--waivers w.yaml] [--passes 30] [--keep "refs"]` → runs: `critical` → `pours.make_pours` + `refill` → `power` (skipping pour nets) → `signals` → `vias` → `freeroute.run` → `post_clean` → `run_cleanup.py` (`--pass-args "--keep <locked refs>"`) → `refill` → `run_gate(stage="routed")`; writes `DIR/routed.kicad_pcb` inside `DIR/proj/`, `DIR/route.md` (per-stage log, unrouted nets, gate table). Exit 0 gate pass, 1 gate fail, 2 error (e.g. `ToolMissing`).

- [ ] **Step 1: Install Freerouting durably.** Copy `C:\Users\baumannfe\AppData\Local\Temp\claude\s\280502172123\scratchpad\dl_freerouting\x\freerouting-cli.exe` to `%USERPROFILE%\tools\freerouting\freerouting-cli.exe`. Check: `pcbkit.config.freerouting_exe()` returns it.

- [ ] **Step 2: Write the failing tests**

```python
def test_patch_dsn_makes_plane_power_and_drops_keepout(self):
    freeroute.patch_dsn(SAMPLE_DSN, out, ["In1.Cu"])
    t = out.read_text()
    self.assertIn("(layer In1.Cu (type power)", t); self.assertNotIn("wire_keepout", section(t, "In1.Cu"))

def test_post_clean_removes_plane_tracks_and_dangling(self):
    # 4-layer fixture with a stray In1 track and a dangling stub on VOUT
    res = freeroute.post_clean(board_path, c, ["In1.Cu"])
    b = pcbnew.LoadBoard(str(board_path))
    self.assertFalse(any(t.GetLayerName() == "In1.Cu" for t in b.Tracks()))
    self.assertEqual(res["dangling_left"], 0)

def test_missing_freerouting_exits_2(self):
    rc, out = run_route(board, cfile, work, env={"PCBKIT_FREEROUTING": r"C:\nope.exe"})
    self.assertEqual(rc, 2); self.assertIn("freerouting", out.lower())

def test_route_end_to_end_boost(self):
    rc, out = run_route(placed_boost, cfile, work)
    self.assertIn(rc, (0, 1)); self.assertTrue((work / "route.md").exists())
    self.assertEqual(drc_unconnected(work / "proj" / "boost.kicad_pcb"), 0)
```

`SAMPLE_DSN` is a small DSN exported from the 4-layer fixture by the test's `setUpClass`.

- [ ] **Step 3: Run to verify failure.**
- [ ] **Step 4: Implement.** `SKILL.md`: input is the placed board the user accepted at the placement checkpoint; run `route.py`; read `route.md`; render each copper layer with cleanup's `render_copper.py` and look at them; run layout-gate standalone on the result **and on the current project board** and show both tables side by side; apply with `pcbkit.safewrite.apply_candidate` only on the user's go-ahead; never commit unless asked.
- [ ] **Step 5: Run to verify pass.**
- [ ] **Step 6: Commit** `hardware/.claude/skills/pcb-route` and `hardware/.claude/skills/kicad-route-cleanup/references/move-and-reroute.md` by path: `"pcb-route: Freerouting stage, orchestrator and skill"`.

## Phase 6 — laemp

### Task 13: laemp per-board files and the first from-scratch run

**Files:**
- Create: `hardware/laemp_pcb/laemp/layout/board_rules.yaml`, `waivers.yaml`, `notes.md`, `datasheet_rules.yaml`, `constraints.yaml` (generated)
- Modify: `hardware/.claude/skills/kicad-route-cleanup/references/laemp.md` (content moves to `layout/notes.md`; keep a pointer and the cleanup-specific keep list)

**Interfaces:**
- Consumes: every skill above.
- Produces: per-board files; a candidate board in `<scratchpad>\laemp-layout-<date>\`; nothing in the project changes in this task.

`board_rules.yaml` content (from the spec and `references/laemp.md`): currents `+24V: 1.5`, `+15V: 2.2`, LED strings `0.36`; layers `In1.Cu: no_tracks`, `In2.Cu: forbidden_netclasses [Power]`; pours `+15V` and `+5V` (layers per the current board: +15V on F/B, +5V on B; `feeds_blocks` filled after Step 3 from the generated block ids), `GND` fills on F, B, In2 and the In1 plane (`one_piece: true`); sides: LEDs top, everything else bottom; sensitive: `A1`; fixed: the lock set. `waivers.yaml`: `items_not_allowed ×2` (A1 B.Paste), `lib_footprint_mismatch ×1`, `silk_over_copper` and `silk_overlap` (counts from the final DRC, note "silkscreen out of scope").

- [ ] **Step 1: Baseline.** Run layout-gate on a scratch copy of the current project board with the generated constraints (after Step 4) and save `baseline.md`. Record the project board hash.
- [ ] **Step 2: Schematic JSON.** Run the kicad skill's `analyze_schematic.py` on `laemp.kicad_sch` into `<scratchpad>\laemp-layout-<date>\sch.json`.
- [ ] **Step 3: Datasheets.** List the converter, LED-driver and MCU part numbers; ask the user before downloading (file, source, size); read the layout sections; write `datasheet_rules.yaml`.
- [ ] **Step 4: Constraints.** Run `build_constraints.py`; show the summary to the user; resolve TBDs with them.
- [ ] **Step 5: Locks.** Show `propose_locks` (J1–J3, H1–H4, D5–D8, D10–D12, D14, A1, FID1–6, TP1–6) and get the user's yes.
- [ ] **Step 6: Place.** Run `place.py` with `--lock` on a scratch copy. **Stop: show `placement.md`, `top.png`, `bottom.png`; wait for the user's accept or changes** (rerun with their changes until accepted).
- [ ] **Step 7: Route.** Run `route.py` on the accepted placement; render all four copper layers.
- [ ] **Step 8: Compare and report.** Show the candidate's gate table next to `baseline.md`, list anything failing with coordinates, and ask whether to apply. Apply only on yes, via `apply_candidate`; then DRC with parity on the project.
- [ ] **Step 9: Commit** (per-board files and the `laemp.md` pointer only; the board only if the user applied and asks): `git add -- hardware/laemp_pcb/laemp/layout hardware/.claude/skills/kicad-route-cleanup/references/laemp.md` then commit those paths with `"laemp: layout constraints and per-board rules"`.
