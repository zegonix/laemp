# Larger part moves: move, rip up, reroute

The `nudge` pass only shifts small SMD parts by up to `--max-move` (default 1 mm) and drags the attached track
ends along. When the report shows a trace that stays blocked (mixed width, under class width, a big detour)
because a part sits in the way, a bigger move followed by a local reroute is the fix. That changes placement,
so propose it to the user with the part, the new position and the reason before doing it.

## When a move is worth proposing

- A detour or via hop that exists only to get around one passive or test point.
- A power or LED trace that cannot reach its class width because it squeezes between two parts.
- A decoupling or feedback part whose tracks are much longer than its neighbours' (a loop-area problem).

Don't move parts whose position is a design decision: connectors, mounting holes, fiducials, modules
(antenna keepouts), LEDs and anything mechanically constrained. In laemp that is everything in
`references/laemp.md` → "Fixed parts".

## Procedure (on the scratch copy from run_cleanup.py)

1. Pick the new position: inside the board, courtyard clear of others, not in any keepout, and on the same
   side. Check with the courtyard test in `route_fix.py` (`nudge_ok`) or with DRC.
2. Move the part (`FOOTPRINT.SetPosition` / `Move`, then `BuildCourtyardCaches()`).
3. Rip up the tracks and vias of every net that touches the moved part, but only between the part and the
   nearest via/pad/junction. Keep pours and stitching vias.
4. Lock all remaining copper, export DSN, run Freerouting (`references/pitfalls.md` → Freerouting), import
   the SES, unlock.
5. Run `run_cleanup.py` again on the result (tidy and unify are essential after Freerouting).
6. Accept only if DRC shows no new errors or unconnected items and the audit metrics improved for the
   affected nets. Otherwise discard the move.

## Freerouting on a board with inner plane layers

Moved to `pcb-route/references/freerouting.md` (plane layers as `power`, zone-net tracks, dangling leftovers,
ripping up partners together).

If the reroute leaves nets unrouted, hand-route them with checked segments (`Ctx.path_clear`) or give up on
the move. Never add copper that has not passed a clearance check; that is how shorts got in on laemp.
