---
name: layout-gate
description: Check a KiCad PCB against its layout rules (constraints.yaml) and report pass/fail per check with the worst offenders and their coordinates. Use it on any KiCad board before accepting a placement or a routing result, after pcb-place or pcb-route, after manual layout changes, or to compare two boards (run it on both and compare the reports). Checks minimum trace width per net (sized by current), mixed widths inside one run, routing quality (detours, via hops, single-layer vias, acute corners), layer rules, and the absolute DRC gate (0 unconnected, 0 schematic parity, nothing beyond waivers.yaml). Use whenever someone asks "is this board good enough", "does the routing meet the constraints", or "score this layout".
---

# layout-gate

Scores a board against `constraints.yaml` (written by `layout-constraints`). Read-only: the board is never
written; DRC runs on a scratch copy.

## Run

```
$py = "C:\Program Files\KiCad\10.0\bin\python.exe"
& $py -I -W ignore <skill>\scripts\gate.py <board.kicad_pcb> --constraints <layout>\constraints.yaml `
    [--waivers <layout>\waivers.yaml] [--stage routed] [--json out.json] [--md out.md] [--no-drc]
```

Exit 0 = every check ran and passed, 1 = a check failed, 2 = error (missing file, tool, or constraints naming a
part or net the board does not have: regenerate constraints, the gate refuses stale rules; library callers get
`gate.StaleConstraints`), 3 = incomplete (nothing failed, but a check was skipped by `--no-drc`).

Stages: `routed` (default) runs every check below. `placement` runs `loops` (pad-centre polygons), `proximity`,
`courtyards` and `outline`. `--no-drc` skips only the slow kicad-cli DRC for quick iteration; the report says "DRC skipped", JSON has
`"skipped": ["drc"]` and `"passed": false`, and the exit code is never 0. Never accept a board on a `--no-drc` run.

## Checks (routed stage)

| name | passes when |
|---|---|
| `width` | width per branch (`branchwidth.py`; necks are no longer allowed). A run is copper between a pad, a junction (T or branch point) or a via. A trunk run is exactly its net's trunk width: the net rule's `min_width_mm` (from its current), else the net-class width, and for a pour net (GND, +15V, +5V ...) at least 0.5 mm; a 0.2 mm Freerouting default or a stray 0.891 piece fails. A run that ends on a pad narrower than the trunk (a fine-pitch pad) is a branch: one width no wider than that pad. When the net's current is known, the branch needs its share (the net current split evenly over the blocks its pour feeds, else the full current; the rule width scaled by IPC-2221); a pad that cannot take that at its own width is a finding naming the pad. Copper wholly inside one pad is not a run |
| `mixed_width` | no run changes width inside the run: width changes only at a junction or a via |
| `routing` | 0 detours, 0 via hops, 0 single-layer vias, 0 acute corners (90 degree corners are only noted) |
| `layers` | no track on a `no_tracks` layer, no forbidden net class on a layer, nets stay on `layers_allowed`; a rule for a layer the board lacks is noted, not failed (2-layer boards work) |
| `loops` | every switching loop's area is within `max_area_mm2` (value = worst area/limit ratio); the area is that of the union of the polygon's lobes, so a figure-8 pad order is not under-reported. Placement stage: polygon through the loop pad centres, and the `sw_net` pad centres' spanning tree is within `max_sw_len_mm` (copper can only be longer). Routed stage: legs follow the net's copper (shortest track/via path), and the `sw_net` total track length is within `max_sw_len_mm`. Both lengths leave out a bootstrap cap (a two-pad `C` part on `sw_net` whose other pad is on a pin of an IC on `sw_net`): its pads are not in the tree, and its copper branch is pruned off the routed length; the IC's, inductor's and diode's pads count. Every ref in `loops_unknown` (a switching regulator without a loop rule) is a failing offender: the check never passes on zero loops while switching regulators exist |
| `proximity` | every `keep_near` pad is within `max_mm` (pad centre to pad centre, nearest pad of the part to the target pad, or to the nearest pad of a `to_pads` set such as all VIN pads; a target pad that does not exist fails) and every `keep_apart` pair is at least `min_mm` apart edge to edge (courtyards, or the copper of `net:<name>`); offenders named `A~B` |
| `pours` | each pour rule has a filled zone on every rule layer the board has and the fills that must be one piece are one outline (`one_piece`, or only the `one_piece_layers` when a pour names them; on its other layers every pad in the fill must reach a one-piece layer through copper); for block pours (`feeds_blocks`) the fed pads are also covered by the fill and joined by copper at least `min_neck_mm` wide (whole-board pours skip these two: a fill cut by tracks is normal) |
| `courtyards` | no two footprints on the same side have overlapping courtyards; offenders named `REF1~REF2` |
| `outline` | every courtyard lies inside Edge.Cuts deflated by the copper-to-edge clearance; offender = ref. Locked parts outside (a connector overhanging on purpose) are noted, not failed |
| `drc` | `kicad-cli` DRC with schematic parity and zone refill has no item beyond `waivers.yaml` counts |

## Read the report

The Markdown report has the stage, one row per check (value, limit, pass), the worst 10 offenders per failing
check with coordinates in mm, and a "TBD currents" list: nets whose current is unknown. Those are checked at
net-class width only, never reported as sized; fill in `current_a` in `constraints.yaml` and re-run.

## Waivers

`waivers.yaml` lists accepted DRC items (`type`, `count`, `ref`, `note`); without `--waivers` there are none.
Waivers apply to the DRC check only, by type and count. A waiver larger than the items present is reported.
Unconnected and schematic-parity items can never be waived (the gate requires 0 of each); such a waiver is ignored
and the report says so.

## Extending

Checks are functions `(GateCtx, Constraints) -> CheckResult` registered in `gate.CHECKS[stage]`.

