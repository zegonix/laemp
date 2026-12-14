# board_rules.yaml

Written by the user, in `<project>/layout/`. Every key is optional; a missing file is empty. Rules from here carry
source kind `user` and win over generated ones.

| key | form | meaning |
|---|---|---|
| `currents` | `{net: amps}` | worst-case current per power net; `null` or `TBD` keeps it TBD. Sizes the track width (IPC-2221) |
| `layers` | list of `{layer, no_tracks, forbidden_netclasses}` | per-layer routing restrictions |
| `pours` | list of `{net, layers, min_neck_mm, feeds_blocks, one_piece, priority}` | copper pours the agent must make. Defaults: `min_neck_mm` 1.0, `feeds_blocks` [], `one_piece` true, `priority` 0 |
| `sides` | `{block id: F or B}` | board side for a block (block id = anchor ref) |
| `sensitive` | list of refs | parts kept away from switching nodes and inductors, like MCU blocks |
| `fixed` | list of refs | parts that must not move (added to footprints already locked on the board) |

Unknown nets, refs or block ids make the build fail (exit 1) and are named in the output.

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
```
