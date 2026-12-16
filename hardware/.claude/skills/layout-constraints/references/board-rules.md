# board_rules.yaml

Written by the user, in `<project>/layout/`. Every key is optional; a missing file is empty. Rules from here carry
source kind `user` and win over generated ones.

| key | form | meaning |
|---|---|---|
| `currents` | `{net: amps}` | worst-case current per power net; `null` or `TBD` keeps it TBD. Sizes the track width (IPC-2221) |
| `layers` | list of `{layer, no_tracks, forbidden_netclasses}` | per-layer routing restrictions |
| `pours` | list of `{net, layers, min_neck_mm, feeds_blocks, one_piece, one_piece_layers, priority}` | copper pours the agent must make. Defaults: `min_neck_mm` 1.0, `feeds_blocks` [], `one_piece` true, `priority` 0. `one_piece_layers` (optional, a subset of `layers`): only these layers must be one piece, e.g. `[In1.Cu]` for a solid GND plane; on the other layers the fill may be pieces, as long as every piece with a pad reaches one of these layers (layout-gate checks both). Without it, `one_piece` holds for every layer |
| `sides` | `{block id: F or B}` | board side for a block (block id = anchor ref) |
| `sensitive` | list of refs | parts kept away from switching nodes and inductors, like MCU blocks |
| `fixed` | list of refs | parts that must not move (added to footprints already locked on the board) |
| `kinds` | `{block id: kind}` | override the block kind the script derived; kind is one of `buck`, `boost`, `ldo`, `ic`, `mcu`, `connector`, `led`. Use it when a switching regulator is listed as "loop unknown" because its kind could not be told |
| `loops` | list of `{id, block, pads, sw_net, max_area_mm2, max_sw_len_mm}` | explicit hot loops; `pads` is the loop in order, each `REF.PAD` (at least 3). Defaults: `max_area_mm2` 30, `max_sw_len_mm` 5, no `sw_net`. A user loop replaces the generated loop of the same block |

Unknown nets, refs, block ids, kinds or pad numbers make the build fail (exit 1) and are named in the output; a
malformed entry (a pad not written `REF.PAD`, a non-number limit) exits 2.

A switching regulator (analyzer topology `switching`, or a buck/boost block) that ends up without a loop is listed as
"loop unknown" in the summary and in `loops_unknown:` of `constraints.yaml`, and layout-gate fails on it. Resolve it
with `kinds:` (when the kind was the problem) or `loops:`, or fix the pin names, then rebuild. Careful:
`kinds: {Ux: ic}` (or any non-converter kind) on a switching regulator removes its loop requirement, so the gate's
loop check no longer covers it; use it only for a part that really has no hot loop to check. Net names in `loops:`
are the board's (`Net-(C17-Pad2)`), not the analyzer's (`__unnamed_50`).

## Example

```yaml
currents:
  VOUT: 1.5
  VIN: TBD
layers:
  - {layer: In1.Cu, no_tracks: true, forbidden_netclasses: []}
pours:
  - {net: GND, layers: [In1.Cu, B.Cu], min_neck_mm: 1.5, feeds_blocks: [U1, U2], priority: 1}
sides:
  U2: B
sensitive: [U5]
fixed: [J1, H1]
kinds:
  U7: buck
loops:
  - {id: U7_hot, block: U7, pads: [C21.1, U7.10, U7.13, C21.2], sw_net: Net-(U7-SW), max_area_mm2: 12}
```
