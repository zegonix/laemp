# PCB layout skills: AI placement and routing with noise, power and datasheet rules

Date: 2026-12-14. Status: for approval (builder check done).

## Intent

Let the agent do the hands-on layout of a KiCad board: place the components and route them, with
signal-noise and power considerations built in, and with the layout recommendations from the parts'
datasheets applied where they make sense. Today the installed skills mostly *review* a board (kicad,
emc, spice, pcb-layout-review) or handle parts and ordering; only `kicad-route-cleanup` changes copper.
On laemp the placement, Freerouting runs, layer conversion and zone work were done with throwaway
scripts, so every step had to be rediscovered.

First target: finish the laemp board (`hardware/laemp_pcb/laemp/laemp.kicad_pcb`). Later: other boards,
so nothing board-specific may live in the skills' code.

## Goals

1. The agent places components **grouped by function block** (a regulator with its inductor, diode and
   caps; an LED driver with its parts; the MCU with its decoupling), not wherever they fit, and arranges the
   blocks along the signal/power flow.
2. The agent routes the board, critical nets first, with noise and power rules applied.
3. Datasheet layout guidance (e.g. "input cap close to VIN/GND", "keep FB away from SW", "keep the
   switching loop small") is turned into **checkable rules** and applied when it is relevant to the part and
   the board.
4. The result is checked against the user's reject criteria before it is handed over (see Anti-goals),
   with numbers, not impressions.

## Non-goals (for now)

- Choosing the layer count or stackup. The stackup is taken from the board as it is (laemp: 4 layers).
- Silkscreen cleanup, fab outputs (Gerbers, BOM/CPL), schematic edits, footprint creation. Separate
  skills (`release-pcba-fabrication`, a possible later silkscreen skill).
- Board outline and enclosure decisions. The outline is given.
- Controlled-impedance and high-speed design (laemp has none); the constraint format should not rule it
  out later.

## Anti-goals (the user rejects a board that is DRC-clean but has any of these)

- **Traces too thin** for the current they carry.
- **Big switching loops** (the loop through switch, diode and input/output caps of a converter).
- **Non-optimal routing**: detours, needless layer changes, traces that double back, acute or sharp corners.
- **A trace that changes width along the same run.** Every run is one width from pad to pad (short necks
  only where a fine-pitch pad forces them, as `kicad-route-cleanup` already allows).

## Constraints

- KiCad 10 on Windows; scripts run with KiCad's bundled Python
  (`C:\Program Files\KiCad\10.0\bin\python.exe -I -W ignore`) and `pcbnew`. Paths must be configurable
  for other KiCad versions/OSes.
- Known `pcbnew` limits (from the laemp work): the stackup object isn't exposed to Python (stackup edits are
  text edits of the board file); after `BOARD.Remove` the SWIG track iterators break (snapshot lists first,
  remove at the end).
- Freerouting CLI is the bulk router. It is currently only in a temporary scratch folder; it needs a durable
  location (builder's call, outside the repo) and a configurable path.
- **Safe writes**: never write a project file while KiCad has the project open (`~*.lck` present) — abort,
  don't warn and continue (this failed once on laemp). Work on a scratch copy of the whole project; before
  applying, check the project board's hash is unchanged, back it up, copy, run DRC with schematic parity on
  the project. Never edit `.kicad_pro` unless the step is explicitly about net classes and the user agreed.
  Never commit.
- Passives are 0603 minimum on laemp (footprints are not changed by these skills anyway).
- Datasheets: public manufacturer PDFs are fine to use. The datasheets skill handles download (DigiKey /
  LCSC / element14 / Mouser) and already locates "layout guidelines" pages; laemp has no datasheets
  downloaded yet.
- Each change is gated: no new DRC error/warning type count, no new unconnected item, no new parity issue
  (same gate as `kicad-route-cleanup`, reuse `drc_gate.py`).

## Approaches considered

- **A. Own skills on top of KiCad + Freerouting** — **chosen by the user.** Four skills plus shared code.
  Reuses what worked on laemp (Freerouting, the cleanup skill, the kicad analyzer). Cost: we write and tune
  the placement logic ourselves.
- **B. Rules only** — write net classes, custom DRC rules and placement areas into KiCad, leave placement and
  routing to Freerouting/KiCad. Much less code, but Freerouting doesn't know about loop area or net priority,
  so it produces the boards the user rejects.
- **C. Commercial AI layout service** (Quilter, DeepPCB, …). Strong physics-aware results, but the board is
  uploaded to an outside service (team-lead approval if unpublished), paid per board, little control over
  grouping and datasheet rules.

## Decided by the user

- The agent places components **and** routes (not placement by hand).
- Signal-noise and power considerations are part of placement and routing.
- Datasheet recommended layouts are checked and applied where it makes sense to.
- Components are grouped by function block.
- The reject criteria above.
- Approach A.
- **The first laemp run starts from scratch**: all copper is removed and every unlocked part is placed
  again, as a candidate on a scratch copy. Today's board (all 99 parts placed, 924 tracks, 11 zones) stays
  as the baseline; `layout-gate` compares both with numbers and the user picks.
- **The agent creates the copper pours** (power and GND), sized for current and heat, instead of reusing
  the hand-drawn outlines.

## Calls made in the conversation the user did not object to

- **Locked footprints never move.** The user locks in KiCad what mechanics fix (laemp: connectors J1–J3,
  holes H1–H4, the LED ring D5–D8/D10–D12/D14, the Pico A1, fiducials, test points). Everything unlocked is
  movable.
- **One checkpoint after placement**: the agent stops, shows renders and loop measurements, and waits for the
  user before routing. After that it routes, cleans up and checks without stopping, then reports ("fix, then
  report", as for the cleanup skill).
- **Board-specific facts live with the board**, not in the skill code: function blocks, waivers, layer rules
  (laemp: no tracks on In1, no Power-class nets on In2), currents.

## Calls made after the builder check

- **Locks before placement.** laemp currently has 0 locked footprints. `pcb-place` refuses to run until a
  lock set exists. It proposes the set (laemp: J1–J3, H1–H4, D5–D8/D10–D12/D14, A1, FID1–6, TP1–6), and
  after the user confirms, locks it on the scratch copy (and in the project only when the result is
  applied). Locked parts never move afterwards.
- **Gate baseline for a from-scratch run.** The relative "nothing new versus before" gate is meaningless
  after a rip-up, so the final gate is absolute: 0 unconnected, 0 parity, no DRC item beyond
  `waivers.yaml`, plus the layout checks. The relative `drc_gate.py` still guards each cleanup pass.
- **Width check on pour-carried nets.** A net marked pour-carried passes if the pour's narrowest neck along
  the path between its pads is at least the net's constraint width, and every track piece of that net
  (e.g. a stub from the pour to a pad) also meets the constraint width. No exemptions.

## Design

### Pieces

```
hardware/.claude/skills/
  layout-constraints/   schematic + datasheets  -> constraints file
  pcb-place/            constraints + board     -> placed board (checkpoint)
  pcb-route/            constraints + placed    -> routed board (then kicad-route-cleanup)
  layout-gate/          constraints + board     -> pass/fail report with numbers
  kicad-route-cleanup/  (exists) used by pcb-route, unchanged
```

Shared code (board I/O, safe write, scratch-copy handling, clearance checks, rendering, DRC gate) is factored
out once and used by all of them rather than copied; today it lives in `kicad-route-cleanup/scripts/`
(`rc_common.py`, `drc_gate.py`, `render_copper.py`).

Per-board files live next to the board, e.g. `hardware/laemp_pcb/laemp/layout/`:
`constraints.yaml` (generated, user-editable, committed), `waivers.yaml` (known DRC baseline), and notes.
The current `kicad-route-cleanup/references/laemp.md` content moves or links there.

### 1. layout-constraints

Reads the schematic (via the kicad skill's `analyze_schematic.py` JSON: components, nets, detected power
regulators/LED drivers, IC neighbourhoods), the board (locked parts, outline, keepouts, stackup, net
classes) and the datasheets. Writes `constraints.yaml`. Every rule records its **source** (datasheet + page,
standard, heuristic, or user) so the user can see why it exists.

Contents:

- **Function blocks**: id, kind (buck, boost, LDO, LED driver, MCU, connector/input, LED, …), anchor part,
  members. Built from IC neighbourhoods and detected circuits, not only schematic sheets (laemp has just two
  sheets). Parts shared between blocks go to the one they connect to most closely.
- **Flow order** of blocks (laemp: 24 V input → 15 V/5 V conversion → boost cells → LED drivers → LEDs;
  MCU apart from the switching blocks).
- **Critical loops**: per switching converter, the pads forming the hot loop (input cap, switch/IC pins,
  diode, output cap) with a target maximum area and a max switching-node length.
- **Net widths**: per power/LED net, the expected current (from the analyzer's power data, datasheets, LED
  currents), and the minimum width computed with IPC-2152 for that layer's copper (outer 35 µm, inner 15 µm
  on laemp) and a default 10 °C rise. Where the current is unknown, mark it `TBD`, use the net-class width,
  and list it for the user.
- **Proximity rules**: keep-near (decoupling cap within X mm of its supply pin; feedback divider at the FB
  pin) and keep-apart (switching node / inductor vs. MCU, antenna, feedback and analog nets, min distance).
- **Layer rules**: planes that take no tracks, nets not allowed on inner layers.
- **Pour rules**: which nets are carried by pours and on which layers (laemp: +15V and +5V pours, GND on
  the outer layers, In1 solid GND plane, In2 GND fill), minimum neck width from the current, heat-spreading
  copper around parts whose datasheet asks for it (exposed pads, thermal vias), and planes/fills that must
  stay in one piece.
- **Fixed parts** (locked footprints) and keepouts.
- **Side**: which side each block goes on (default: the side its parts are on now).

Datasheet rules apply **only when they make sense**: for switching regulators/converters, crystals and RF
parts, and parts whose datasheet has an explicit layout section. Generic advice for passives or logic is
skipped. Each applied datasheet rule is tied to the parts and pins it names.

The skill shows a short summary (blocks, loops, widths, any TBDs) before placement uses the file.

### 2. pcb-place

1. Unlocked parts are movable; locked parts and keepouts are obstacles.
2. **Inside each block**: place the critical-loop parts first, tight around the IC pins they serve, to
   minimise loop area; then decoupling caps at their pins; then the remaining members. Choose rotations that
   shorten connections and avoid crossings.
3. **Blocks on the board**: treat each block as a unit; arrange them along the flow order inside the outline,
   honouring keep-apart distances, keepouts and the side assignment, with room left for routing between
   blocks. Optimise a cost of weighted connection length + loop area + rule violations, with courtyard
   overlap, outline and keepouts as hard limits (algorithm left to the builder).
4. Gate the candidate: no courtyard overlaps, all keep-near/keep-apart rules met or listed, estimated loop
   areas within target.
5. **Checkpoint**: render top and bottom with blocks coloured, list loop areas, rule results and total
   connection length, and stop for the user. The user can accept, ask for changes, or lock parts and rerun.

Parts are never flipped to the other side unless the constraints say so. Reference texts move with their
footprints; tidying them is out of scope.

### 3. pcb-route

Order:

1. **Critical loops and switching nodes**, routed by script: short, on the component side, at full width (or
   as small copper areas where that keeps the loop tighter).
2. **Pours**: generate the outlines for pour-carried nets around the parts they feed (following the
   blocks, with the neck width from the constraints and the heat copper the datasheets ask for), plus the
   GND fills and planes; add stitching and thermal vias. Pour outlines are part of the candidate, not
   hand-drawn.
3. **Power nets** that are tracks, at their constraint width, respecting layer rules.
4. **Sensitive signals** (feedback, MCU control lines near converters) with the keep-apart rules.
5. Lock everything routed so far; **Freerouting** routes the rest. Lessons from laemp that the skill must
   encode: mark plane layers as `type power` in the DSN instead of a whole-layer no-track area (that also
   blocks vias); remove tracks Freerouting adds to zone nets and on plane layers; remove leftover stubs and
   vias after SES import, repeating until DRC shows no dangling items; rip up and restore coupled nets
   together.
6. Run `kicad-route-cleanup` (widths unified, detours straightened, artifacts removed).
7. Refill zones, run `layout-gate`.

The from-scratch run starts by removing all tracks, vias and zones (keepout rule areas stay) on the scratch
copy; placement then works on an empty board apart from locked parts.

### 4. layout-gate

Standalone (usable on any board, including hand-routed ones) and used by place and route. Reports pass/fail
per check with the worst offenders and coordinates:

- Width: no piece of a net narrower than its constraint width (not just its net class); pour-carried nets
  also by narrowest pour neck (see calls above).
- Pours and planes: every pour covers the pads it feeds, planes and fills in one piece.
- One width per run: zero mixed-width runs outside allowed fine-pitch necks.
- Loop area per critical loop and switching-node length vs. targets.
- Routing quality: detours, via hops, single-layer vias, acute/sharp corners, doubled-back runs (from
  `route_audit.py`).
- Layer rules (no track on a plane layer, no forbidden nets on inner layers).
- Keep-near / keep-apart distances.
- DRC with schematic parity: 0 unconnected, 0 parity, nothing beyond `waivers.yaml`.

### End-to-end workflow

constraints → (user sees summary) → place → **checkpoint** → route → cleanup → gate → report → apply on the
user's go-ahead with the safe-write steps → no commit unless asked.

## Success for the first run (laemp)

- Layout gate passes: 0 under-width, 0 mixed-width runs, every converter loop within target, 0 detours /
  via hops left unexplained, no tracks on In1, no Power-class nets on In2.
- DRC: only the waived baseline (2 A1 `items_not_allowed`, 1 `lib_footprint_mismatch`, silkscreen), 0
  unconnected, 0 parity.
- The user accepts the placement at the checkpoint and the final board without hand fixes.
- On the gate's numbers, the candidate beats or matches today's board (which stays the baseline and is kept
  if the candidate loses).

## Left to the builder

- Placement optimisation algorithm and weights; loop-area computation method (estimate from pad positions
  at placement, from routed copper after routing).
- Constraint file schema details (YAML vs JSON), as long as every rule carries its source.
- How shared code is packaged and imported across the skills.
- Durable Freerouting install location and config.
- Default numeric targets (loop area, keep-apart distances) where no datasheet gives one, stated in the
  constraints file so the user can change them.
