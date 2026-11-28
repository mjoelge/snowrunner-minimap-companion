# Third-party notices

## Runtime dependencies (installed via pip, not vendored)
FastAPI (MIT), Uvicorn (BSD-3), Starlette (BSD-3), Pydantic (MIT), NumPy (BSD-3), Pillow (MIT-CMU), segno (BSD-3).

## Format knowledge
- **SnowrunnerMapConverter** — https://github.com/skibidius/SnowrunnerMapConverter @ 88312cb (MIT,
  Copyright (c) 2026 SnowRunner Map Converter contributors). The `.pct` container layout
  (`parse_pct`: header fields at 0x10/0x36, 0x0104/0x00FF mip-table markers, 6-byte footer) was
  re-implemented in `bridge/trailnav/maps/extract.py` from that description. No code copied.

  > Permission is hereby granted, free of charge, to any person obtaining a copy of this software ...
  > THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND. (full text: upstream LICENSE)

## Unlicensed references (no code copied or derived)
- GuyWithPaper/snowrunner-minimap @ d0b6e02 and ElAmine01/Minimap-For-SnowRunner-Source-Code @ fded36a have
  **no license**. Only factual observations (RTTI class names, pointer chain shape, data-section layouts)
  were used as hypotheses and then independently re-verified against the running game.

## Game assets
SnowRunner and its files are owned by Saber Interactive / Focus Entertainment. TrailNav ships no game
assets; maps are generated locally from the user's own installation into an app cache.
