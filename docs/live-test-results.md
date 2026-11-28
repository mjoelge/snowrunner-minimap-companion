# Live test results — 2026-11-26, Steam build 26218478, Proton Experimental, Linux

| Test | Result | Evidence |
|---|---|---|
| Attach / build fingerprint | PASS | `TRUCK_CONTROL` vtable 0x142230400 found by RTTI; slot SnowRunner+0x2A93BF8; read ≈0.12 ms/sample |
| A: map ID + stationary pose | PASS | `level_us_01_01` (Black River) via session object +0x18 (len-prefixed); pose stable, unit forward vector |
| B: straight drive | PASS | ~90 m drive, smooth 5 Hz samples, speed derived 0→9.4 m/s; elevation consistent with heightmap |
| C: turns / 0-360 wrap | PARTIAL | heading moved 260→344→3→32→3 smoothly through 360/0 on a turnaround; no full left/right protocol |
| D: camera rotation | NOT VERIFIED | pose was constant for 3 min while parked, but camera rotation was not confirmed by the user |
| E: reverse | PARTIAL | reversing segment (t≈3990–3996): position moved backwards while heading stayed ~344–11° (no flip) |
| F: vehicle switch | PARTIAL | new truck key after map switch (8aa93cd0 → 3ffdb490); same-map switch not yet tested |
| G: menu / garage / pause | PARTIAL | main menu: `TRUCK_CONTROL` slot = 0 → status `loading`, pose not published. Garage/pause not tested |
| H: second map | PASS | `level_ru_05_01` detected after load (co-op session with a friend), then `level_ru_05_02` after a gateway; maps built lazily from local paks |
| I: quit / relaunch | NOT TESTED | |
| Orientation | PASS | terrain registration RMS 0.06 m (ru_05_01); in-game map screenshot matches raster with north = raw +z |
| Phone | PASS | iPhone / Safari over LAN HTTP, paired via QR, user confirmed the arrow follows the truck while driving |
| Phone orientation | PASS | after the mapping fix, user confirmed in north-up mode: map north and arrow direction match the game (iPhone/Safari) |
| PC overlay | PASS | KDE Plasma 6.7 Wayland (XWayland host): as a keep-above window it stayed *behind* fullscreen SnowRunner; as an override-redirect click-through window it draws over the game and game input is unaffected (user-confirmed) |
| Multiplayer | PARTIAL | works as a co-op guest/host on ru_05_01 (role not recorded); not guaranteed |
| Other players | PASS (1 remote player) | co-op on Factory Grounds: friend's truck detected as driven via cabin pointer, followed through 3 truck switches; 17 other vehicles listed; parked vehicles have no driver |
| Markers | PARTIAL | positions match the in-game map screenshot (Factory Grounds); names from the string table; no discovered/completed filtering |
| In-game route → phone | PASS | 7-point chain matched in-game map; add point / drive-through reflected on phone within ~1 s (iPhone) |
| Phone → game (move point) | PASS | 12-byte coordinate write moved in-game pin + route line (20 m and 150 m tests), phone "Send" moved 2 points onto phone waypoints |
| Phone edit mode (pool) | PASS | New + 4 taps + 1 removal on iPhone; in-game route matched the phone, spares stacked on the last point |
