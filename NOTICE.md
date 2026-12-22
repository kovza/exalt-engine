# Third-party notices

## Not affiliated with Grinding Gear Games

Exalt Engine is an unofficial fan project. It is not affiliated with, endorsed by,
or sponsored by Grinding Gear Games. "Path of Exile" and "Path of Exile 2" are
trademarks of Grinding Gear Games. This project contains no GGG logos or artwork
and never reads, modifies or injects into the game client.

## Path of Building Community (PoE2)

Exalt Engine runs, but does not modify, the source of
[Path of Building Community for PoE2](https://github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2).
This repository does not contain it: `scripts/setup_pob.sh` downloads a pinned copy into
`vendor/` (not committed). Release wheels on PyPI include an unmodified copy of that pinned
version (its `src/` folder without the `Export/` data exporter, plus `runtime/lua/`) under
`exalt_engine/_pob/`, together with PoB's own `LICENSE.md`.

Path of Building is distributed under the MIT License:

> Copyright (c) 2016 David Gowor
>
> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

Other components bundled inside the PoB checkout keep their own licenses, whose full
texts are in PoB's `LICENSE.md` (shipped in the wheels as `exalt_engine/_pob/LICENSE.md`).
The Lua runtime libraries that release wheels include are dkjson, sha1, sha2, xml.lua,
socket.lua and lua-profiler (MIT-style licenses) and **base64.lua** (Copyright 2009 Alex Kloss,
GNU Library General Public License version 2). base64.lua is included unmodified and as source,
so it can be replaced; that is why the wheels' license metadata reads `MIT AND LGPL-2.0-only`.

## Game data

The JSON files in `src/exalt_engine/data/` and `viewer/data/` are generated from
Path of Building's data files (names, stat text, passive tree layout). PoB marks
that data as "(c) Grinding Gear Games". Release wheels also include PoB's own game
data files (`src/Data/` and `src/TreeData/`, as Lua and JSON text; no images). All of
it is included here, as in PoB, only to let players plan builds, and remains the
property of Grinding Gear Games.

Class and ascendancy portraits are Path of Exile art, © Grinding Gear Games, as Path of
Building ships it in its passive tree art. They are not in this repository or its releases:
`src/exalt_engine/data/portrait_art.json` holds only where each picture sits and the art
files' fingerprints, `src/exalt_engine/data/portrait_faces.json` only where each face is (two or
three numbers per portrait), and Exalt Engine downloads the pictures onto each user's own computer
(`src/exalt_engine/portraits.py`).

Skill icons are Path of Exile art, © Grinding Gear Games, as Path of Building ships it in its gem
icon sheet. They are not in this repository or its releases either:
`src/exalt_engine/data/gem_icon_art.json` holds only which icon each skill uses and the sheet's
fingerprint, and Exalt Engine downloads the icons onto each user's own computer
(`src/exalt_engine/icons.py`).

## poe.ninja

Build popularity and unique prices in the meta snapshot (`src/exalt_engine/data/ninja_snapshot.json`,
when one is shipped) come from [poe.ninja](https://poe.ninja)'s Path of Exile 2 statistics, with
thanks. Exalt Engine is not affiliated with or endorsed by poe.ninja. Until poe.ninja's owner allows
an automated download, no snapshot is included. The sample in `tests/fixtures/` is made up.

## Viewer fonts and icons

The viewer bundles the Exo 2, Recursive and Source Code Pro fonts (`viewer/fonts/`), under the
SIL Open Font License 1.1, with each license next to its font. Exo 2 and Recursive are latin
subsets; Source Code Pro is Adobe's unmodified release. The icons in `viewer/img/icons/` are
Material Symbols by Google, under the Apache License 2.0 (`viewer/img/icons/LICENSE.txt`).

## LuaJIT

Release wheels include a LuaJIT executable built from the pinned commit in
`scripts/pins.env` (`exalt_engine/_bin/`, with LuaJIT's `COPYRIGHT` file).
LuaJIT is Copyright (C) 2005-2026 Mike Pall and is distributed under the MIT License.

## lua-utf8

`src/exalt_engine/lua/lua-utf8.lua` is an original pure-Lua replacement for the parts of the
[luautf8](https://github.com/starwing/luautf8) API that Path of Building uses. It contains no
luautf8 code; it exists so that no native Lua modules are needed.
