---
name: layout-constraints
description: Build or refresh the layout rule file (`<project>/layout/constraints.yaml`) of a KiCad board before placement and routing. It groups parts into function blocks, orders them along the signal flow, finds the switching hot loops, sizes power-net widths from currents (IPC-2221), adds decoupling/feedback keep-near and switching-node keep-apart rules, applies the user's layer, pour and side rules, and merges layout rules read from component datasheets. Use this skill whenever someone wants the constraints/rules for placing or routing a board, wants to refresh them after a schematic or board change, wants datasheet layout advice turned into checkable rules, or runs pcb-place / pcb-route / layout-gate and no `constraints.yaml` exists yet, even if they don't name the file.
---

# Layout constraints

`constraints.yaml` is the one file pcb-place and pcb-route read and layout-gate checks a board against. Every rule in
it carries a `source` (`datasheet`, `standard`, `heuristic` or `user` plus reference text); a rule without one fails
validation. Scripts build everything that can be derived; your part is the datasheet reading and the questions to the
user.

```
$py = "C:\Program Files\KiCad\10.0\bin\python.exe"     # or env PCBKIT_KICAD_PY
```

Per-board files live in `<project>/layout/`: `board_rules.yaml` (user-written, see `references/board-rules.md`),
`datasheet_rules.yaml` (you write it, see `references/datasheet-rules.md`), `waivers.yaml`, `notes.md`, and the
generated `constraints.yaml`. A missing `board_rules.yaml` or `datasheet_rules.yaml` is fine (treated as empty).

## Workflow

1. **Inputs.** Run the kicad skill's `analyze_schematic.py` on the project to get the schematic JSON. Check for
   `~*.lck` in the project folder; the CLI only writes inside `layout/`, but placement later needs KiCad closed.
2. **Datasheets.** Sync them with the datasheets skill. **Ask the user before downloading any datasheet**: say the
   file (MPN), the source and the size, and wait for a yes. Use datasheets already in the project first.
3. **Read the layout advice.** For converter, crystal and RF parts and any part with an explicit layout section,
   open the pages `datasheet_page_selector` marks `layout_guide`. Write a `datasheet_rules.yaml` entry **only for
   advice that names parts or pins and gives a checkable value** (e.g. "place CIN within 1 mm of VIN pin",
   "SW loop area under 12 mm2", "thermal pad needs 4 vias"). Skip generic advice ("keep traces short"). Every entry
   needs `source: "<MPN> datasheet p.<n>"`. A datasheet rule replaces the heuristic rule it conflicts with.
4. **Build.**
   ```
   & $py -I -W ignore <skill>\scripts\build_constraints.py <board> --schematic-json sch.json `
         --layout-dir <project>\layout --out <project>\layout\constraints.yaml
   ```
   Exit 1 means validation failed (a ref, net or layer in `board_rules.yaml` is not on the board); nothing is
   written, so fix the named rule and rerun. Exit 2 means a rule file is malformed. Bad `datasheet_rules.yaml`
   entries are skipped and listed as SKIPPED in the summary; fix them and rerun. An existing `constraints.yaml` is
   saved as `constraints.yaml.bak` first. Regenerating overwrites `constraints.yaml`: user edits belong in
   `board_rules.yaml`, which wins over generated rules.
5. **Show the summary and resolve TBD currents with the user.** The summary lists blocks with member counts, loops,
   net rules, datasheet rules applied or skipped, switching regulators without a loop rule ("loop unknown"), and
   power nets with unknown current (TBD). TBD nets get the net-class width only, which is not a current check.
   Ask the user for each TBD current: either they add it to `currents:` in `board_rules.yaml` (then rerun) or they
   accept the net-class width. Do not invent currents.
6. **Resolve "loop unknown".** Each one is written to `loops_unknown:` and layout-gate fails on it. Read the
   regulator's datasheet: if it is a buck or boost the script could not classify, add `kinds: {U7: buck}`; otherwise
   write the hot loop into `loops:` (`REF.PAD` in order, board net names) and rebuild. See
   `references/board-rules.md`.

## What the script decides

- **Blocks**: one per anchor part (IC, module, connector, multi-pad LED); passives join the nearest anchor over
  signal nets. Rail-only passives follow the datasheet decoupling findings, then the supply pin they sit on.
- **Kind**: the analyzer writes topology `switching` for every converter. The kind is the topology when it says
  buck/boost, else `power_dissipation.sub_topology`, else the inductor: a terminal on the regulator's input rail
  makes a boost, one on its output rail a buck. Buck-boost and undecidable parts stay `ic` and are "loop unknown".
- **Loops**: buck/boost hot-loop pad order (async with diode, sync without). The ground pin is PGND before GND
  before an exposed pad before AGND. Defaults, source `heuristic`: loop area 30 mm2, switching-node length 5 mm.
  The switching-node length counts the IC's `sw_net` pads and the inductor's and diode's; a bootstrap cap (a cap
  whose other pad is on a pin of the same IC) is left out, it carries only gate charge.
- **Net names**: the analyzer's net names (`__unnamed_50`, `LED_RED+` without the sheet path) are mapped to the
  board's by the pads each net touches, so every rule names board nets. Nothing is guessed: an analyzer net whose
  pins sit on two board nets, two rule-carrying analyzer nets on one board net, or a net a rule needs that is on no
  board pad stop the build (exit 1, each named with its pins or rules). Pins of parts missing from the board,
  harmless merges and unused unmatched nets are listed as notes at the end of the summary.
- **Widths**: IPC-2221 for the thinnest copper the net may use, never below the net-class width; nets from 0.5 A up
  are limited to outer layers.
- **Proximity**: a decoupling cap is kept near the anchor's supply pads on its rail: the rule names them all
  (`to_pads`, e.g. every VIN pad; `to_pad` is the first) and the nearest one counts. Per anchor and rail the smallest
  capacitance (the HF bypass; unknown or equal values: the smallest body) keeps 2.0 mm; every other cap on that rail
  is a bulk cap with 2.0 + 0.5 x the longer side of its courtyard bbox (source text "bulk cap: 2.0 + half its body").
  Feedback divider 3.0 mm from the FB pad. Switching node and inductor 5.0 mm from every MCU block and every ref in
  `sensitive:`. A datasheet `keep_near` for a ref still replaces the heuristic rule.
- **Fixed**: `fixed:` from `board_rules.yaml` plus footprints already locked on the board.

## Gotchas

- Net-class widths are read from the `.kicad_pro` (net-class table, explicit assignments, patterns), not from
  pcbnew's net info, so they do not depend on how the board was loaded.
- Stackup copper thickness is read from the board's `(stackup ...)` text; without it the script assumes 35 um outer
  and 15 um inner copper.
- A renamed part or net makes the file stale: validation fails and names it. Rebuild before placing.
