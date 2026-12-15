# datasheet_rules.yaml

Written by the agent, one entry per checkable datasheet statement. `build_constraints.py` merges the entries into
`constraints.yaml` with source kind `datasheet`. Missing file = no datasheet rules.

## Format

A YAML list (or a mapping with a `rules:` list). Every entry has `kind` and `source`
(`"<MPN> datasheet p.<n>"`; entries without it are skipped and reported).

| kind | fields | effect |
|---|---|---|
| `keep_near` | `ref`, `to_ref`, `to_pad`, `max_mm` | cap/part pad-centre within `max_mm` of one pad; replaces the heuristic rule for the same `ref` -> `to_ref` (also its supply pad set and bulk-cap limit) |
| `keep_apart` | `a`, `b`, `min_mm` (`a`/`b` = ref or `net:<name>`) | minimum distance; replaces the heuristic rule for the same pair |
| `loop_target` | `block` (anchor ref), `max_area_mm2` and/or `max_sw_len_mm` | tightens the block's hot loop |
| `heat_copper` | `ref`, `pad`, `min_area_mm2`, `vias` | copper area and via count for a thermal pad |

Refs and pads must exist on the board. A bad entry (unknown kind, missing source, bad or missing value, ref or pad
not on the board) is skipped, listed with its reason under "SKIPPED" in the build summary, and does not block the
build. Check that list and fix the entries. A file that is not valid YAML stops the build (exit 2).

## How to read a layout section into rules

1. Find the layout guideline page and the example layout figure.
2. For each statement, ask: does it name a part or pin (CIN, SW, FB, thermal pad) and give a number or a
   checkable placement? If yes, map it to the matching kind using the schematic reference designators. If it is
   generic ("use a ground plane", "keep loops small"), skip it.
3. Use the datasheet's own value, not a rounded one, and cite the page.

## Example

```yaml
- kind: keep_near
  ref: C3
  to_ref: U1
  to_pad: "5"
  max_mm: 1.0
  source: "TPS61023 datasheet p.18"
- kind: loop_target
  block: U1
  max_area_mm2: 12
  source: "TPS61023 datasheet p.18"
- kind: heat_copper
  ref: U1
  pad: "2"
  min_area_mm2: 40
  vias: 4
  source: "TPS61023 datasheet p.19"
```
