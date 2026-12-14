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

- Command: `freerouting-cli.exe -de in.dsn -do out.ses -mp <passes> -mt 1`, run with a timeout
  (`--freerouting-timeout`, default 900 s). Location: `PCBKIT_FREEROUTING` (when set it must exist) or
  `%USERPROFILE%\tools\freerouting\freerouting-cli.exe`; missing means exit code 2.
- **Locked copper is left alone.** KiCad's DSN export writes locked tracks as `(type fix)` wiring. The loop,
  power and signal stages lock their tracks and the via stage locks thermal and stitching vias, so Freerouting
  routes only what is still open, and `post_clean` never removes locked items.
- `unrouted` in the result of `run` is the ratsnest count right after the import; the nets still open at the end
  are listed in `route.md` under "Unrouted nets" (after clean-up and the final zone refill).
