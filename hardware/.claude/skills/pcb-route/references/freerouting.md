# Freerouting on a board with inner plane layers

`scripts/freeroute.py` automates these lessons (`patch_dsn`, `run`, `post_clean`). They were learned by hand on
laemp's 4-layer conversion; read them when a run behaves oddly or when you do it manually (for example the
move-and-reroute procedure in `kicad-route-cleanup/references/move-and-reroute.md`).

- **Mark a plane layer as `power` in the DSN** (`(layer In1.Cu (type power))`) instead of covering it with a
  "no tracks" rule area. KiCad exports such a rule area as `wire_keepout`, and Freerouting then also refuses
  vias through that layer: almost nothing routes (26 of 32 connections stayed open). With `type power` it
  routed all but two. `patch_dsn` does both: types the plane layers `power` and drops their `wire_keepout`s
  (keepouts that also forbid vias or fills are exported as plain `keepout` and stay).
- **Freerouting adds tracks to zone nets.** It doesn't count zone fills as connections, so it may "connect"
  +15V or +5V with traces, including on inner layers. After import, list tracks per layer and net, remove
  any it added to zone nets (check with DRC that nothing becomes unconnected), and remove the vias that
  served only those tracks. `post_clean` removes tracks on plane layers, and tracks and vias on pour nets
  unless that leaves the net open (it restores them and reports the net under `restored_nets`).
- **SES import leaves overlapping leftovers.** Pieces of the old path (necks, short stubs) end up lying on
  the new track. DRC reports them as `track_dangling` / `via_dangling`, and removing one can expose the
  next. Remove by the DRC-reported position and re-run DRC until none are left (`post_clean`, up to
  `max_rounds`; a track is removed only if it has a loose end).
- **Rip up partners together.** When a net can't be routed, its old route often collides with the new route
  of a neighbour that took its corridor. Putting back both old routes (from the pre-rip-up copy) is a valid
  fallback.

## How pcb-route calls it

- **Plane layers are exactly the `no_tracks` layers** of the constraints' `layers:` rules. A whole-board pour on a
  layer that may carry tracks (laemp's In2 is the LED/signal layer with a GND fill) is not a plane: it stays a
  signal layer in the DSN and post-clean keeps its tracks.
- **Per-net layer rules go into the DSN classes.** KiCad exports every net class as `(class <name> <nets...>
  (circuit (use_via ...)) (rule ...))` inside `(network ...)`. `patch_dsn` moves the nets whose allowed layers
  (every non-plane copper layer minus layers whose `forbidden_netclasses` holds the net's class, intersected with
  the net rule's `layers_allowed`) are fewer than all signal layers into copies of their class named `<name>_L<k>`
  with `(use_layer F.Cu B.Cu)` added to the `circuit`. Freerouting honours it for traces (checked: unrestricted it
  put VOUT on In2 of the 4-layer test board, restricted it kept VOUT on F.Cu/B.Cu). A net restricted to a layer
  its SMD pads are not on cannot fan out and stays unrouted. `route.md` lists the restrictions.
- Command: `freerouting-cli.exe -de in.dsn -do out.ses -mp <passes> -mt 1
  --router.autorouter.stagnation_pass_limit=<passes+1> --router.optimizer.enabled=false`, run with a timeout
  (`--freerouting-timeout`, default 900 s). Why the two settings (not in the CLI help; Freerouting warns about
  unknown ones): a stagnation stop (by default 10 passes without score gain) always starts Freerouting's fallback,
  6 full re-runs with other strategies, and after that an optimizer; the session file is written only at the very
  end, and there is no intermediate session or snapshot option. A stop at the pass limit skips the fallback, so the
  stagnation limit is put above `-mp`; with the optimizer off the session is written as soon as the passes end (the
  route clean-up tidies the copper). `explore_fallback_strategies=false` is accepted but does not stop the fallback.
  The output is read as it comes: if the fallback starts anyway, or on the timeout, the whole process tree is killed
  (`taskkill /T /F`). Then there is nothing to import; `route.py` keeps the best earlier run, or goes on with the
  copper of stages 1-5, and says so in `route.md` (no exit 2). Per run, `route.md` names the pass whose session was
  imported, the best pass and why Freerouting stopped. Location: `PCBKIT_FREEROUTING` (when set it must exist) or
  `%USERPROFILE%\tools\freerouting\freerouting-cli.exe`; missing means exit code 2.
- **Widths (ruling R28, width per branch).** Every net gets its trunk width in the DSN (its class is split like the
  layer restrictions, `(width ...)` set): the net rule's width, else the class width, and at least 0.5 mm for pour
  nets, so GND never comes back at the 0.2 mm Default width. Freerouting's `--router.automatic_neckdown` stays on:
  turned off (`=false`, the key exists) it left 25 connections open after 3 passes on laemp against 16 with it on,
  because it cannot enter fine-pitch pins at full width. Its necks are not kept: after import (and again after the
  clean-up) `widthsnap.py` gives every run one width, the trunk or, for a run ending on a narrower pad, that pad's
  width; narrowing is always clearance-safe, a run that cannot be widened is listed in route.md, never forced.
- **Up to three runs, the best one kept.** Freerouting is not deterministic. A run that leaves links open is
  repeated on the best board so far (a run that made things worse is dropped, the next starts from the best one);
  every run's board is kept in `DIR/freerouting-<n>/`, and the one with the fewest open links goes on.
- **Locked copper is left alone.** KiCad's DSN export writes locked tracks as `(type fix)` wiring. The loop,
  power and signal stages lock their tracks and the via stage locks thermal and stitching vias, so Freerouting
  routes only what is still open, and `post_clean` never removes locked items.
- `unrouted` in the result of `run` is the ratsnest count right after the import; the nets still open at the end
  are listed in `route.md` under "Unrouted nets" (after clean-up and the final zone refill).
