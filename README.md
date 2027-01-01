# War Thunder Asset Explorer

A standalone Windows desktop tool for **War Thunder** that lets you browse every vehicle in the game, configure loadouts the way the in-game editor does, export ready-to-use **3D models** (`.glb` or `.obj`) with game-accurate textures, animations, and weapons, and generate custom **UserSkin templates** — complete with companion addons for **Blender** and **Adobe Substance 3D Painter**.

Built with **PySide6** on top of the **Dagor Asset Explorer** backend, reading everything straight from your local War Thunder installation.

![Version](https://img.shields.io/badge/Release-v2.0.0-orange)
![Python](https://img.shields.io/badge/Python-3.10%2B-blue)
![PySide6](https://img.shields.io/badge/UI-PySide6-green)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey)

![War Thunder Asset Explorer](docs/screenshot.png)

---

## What it can do

### Browse vehicles
* **Full vehicle catalog** built from your game files (`aces.vromfs.bin`, `char.vromfs.bin`, `lang.vromfs.bin`) — over 3,800 aircraft, ground vehicles, helicopters, and ships, with mission props and test dummies filtered out.
* **Search and filters** by name or ID, nation, and vehicle type.
* **In-game icons and names**: premium, squadron, and nation markers are rendered using the game's own `symbols_skyquake` font unpacked from your installation on first launch (no game assets are shipped with the tool).
* **Vehicle preview banner** showing the selected vehicle, nation roundel, ID, type, and matched `.grp` 3D archive.
* **Automatic model matching** with a full fallback asset picker (and remembered overrides) if a vehicle does not match automatically.

### Loadout editor
* **In-game slot cells**: one icon cell per weapon station in the game's order. Click any cell to browse compatible weapons grouped by category with icons, localized names, and mass.
* **Stock presets**: pick any in-game preset (e.g. `AIM-120B`, `GBU-54B`, `Mk 82 Snakeye`) or build a custom loadout.
* **Game rules enforced**: slot dependencies, banned combinations, required modifications, and mass limits come directly from the vehicle's `.blk` data.
* **Weapon icons** extracted from the game's UI atlases (or plain text mode via Settings) and **Clear All Slots** to reset to a clean airframe/hull.

### 3D Model Export (`.glb` & `.obj`)
* **Formats**
  * **GLB**: single binary glTF 2.0 file with PBR materials, textures, skinning/animations, and mounted loadout weapons.
  * **OBJ**: `.obj` + `.mtl` + textures.
* **1:1 War Thunder texture pipeline**:
  * Raw untouched War Thunder textures (`*_c.dds`, `*_n.dds`, `*_ao.dds`) are placed in `textures/`, while software-ready converted textures (`_normal`, `_rough`, `_metal`, baked camo/ORM maps) go into `textures/converted/`.
  * Linear camo blending, ORM ambient occlusion packing, baked micro-detail normals, transparent canopy/headlight glass, and normalized `[0, 1]` UV tiles for Substance/Blender painting.
* **Localized material & texture names** (enabled by default, toggleable in Settings):
  * Translates internal asset IDs into readable names (e.g. `su_rvv_md` → `R-74M`, `f_15ex` → `F-15EX`) and prefixes non-skinnable dynamic materials with `Dynamic_` so skin creators can skip them immediately.
  * Embeds `wt_asset_explorer` skin metadata inside `.glb` (`asset.extras`) and `.obj` (`.mtl` header) so the Substance Painter plugin knows the exact game texture mappings automatically.
* **Animations (GLB)**: decodes `.a2d` / ACL animations (landing gear, airbrakes, flaps, canopy, bomb bay, turrets, hatches, skinned parts) into named glTF animation clips.
* **Loadout & cleanup passes**: mounts chosen weapon models with outward normals and unmirrored stencils, hides unused pylons/pods, and strips in-game FX geometry (afterburner cones, muzzle flashes, stray meshes).
* **Extra export options**: optional **HQ cockpit** companion export, **Internal modules** (X-Ray / collision DM), single or batch **Armament export**, and automatic **HQ asset preference** (`content.hq` / `-hq` packs).
* **Organised output**: saved to `<output folder>/<Nation>/<Type>/<Vehicle>/`.

### UserSkin Template Generator (`.blk`)
![Create UserSkin Template](docs/skin_template_dialog.png)

* Clicking **Create skin template (.blk)** opens a resizable picker (size remembered between sessions) grouped into **VEHICLE**, **INTERIOR & MISC**, **PYLONS**, **PODS**, **TANKS**, and **ARMAMENT**.
* Scans **all** armaments belonging to the vehicle regardless of your current loadout, automatically selects carrying pylons when you tick a weapon, links shared `_n` normal maps across variants (such as AIM-120C/D) without exporting duplicates, and displays a **live `.blk` preview**.
* Exports `.tga` color (`_c`) and normal (`_n`) textures with default camo baked into `_c`, a ready-to-drop `<vehicle_id>.blk` using exact internal game `from:` names, `INSTRUCTIONS.txt`, optional **UV guides** (`uv_guides/`), and crisp halo-free **panel lines & rivets** (`details/`, extracted via Red + Normal X/Y correlation).

### Custom Skin Preview
* **Preview custom skin...** exports the selected vehicle (`.glb` or `.obj`) with your local `UserSkins/<skin>/` folder applied directly onto the model (into `skin_preview_<name>/`) so you can inspect your paint and edited `_n` panel lines in Blender or Substance before launching War Thunder.
* Skin textures (`.tga`, `.dds`, `.png`) matched via `.blk` `from`/`to` rules or filename are used as-is; unskinned parts fall back to game files.

---

## Companion Addons (`Addons/`)

Both addons are included in this repository under `Addons/` and packaged in **`WT-Asset-Explorer-Addons.zip`** on every GitHub release.

### Blender Add-on (`Addons/Blender/` — Blender 4.2 – 5.3+)
Install [`wt_blender_addon.py`](Addons/Blender/wt_blender_addon.py) via **Edit → Preferences → Add-ons → Install from Disk...** (or open `WT_Hangar_Template.blend`). Press `N` → **WT Explorer** for:
* **Vehicle Animation Sliders**: scans any imported WT `.glb` and creates independent `0%–100%` sliders (`Landing Gear`, `Airbrake`, `Canopy`, `Flaps`, `Bomb Bay`, `Turret`, `Wing Fold`, etc.) so multiple mechanisms can be posed at once.
* **Import War Thunder Hangar (Cached)**: extracts the real 3D War Thunder hangar from your game files (`Aircraft Hangar`, `Tank Workshop`, `Outdoor Airfield`, `Outdoor Tank Pad`), caches it locally for `<1s` reloads, snaps your vehicle to the pad, and applies matching sky & shading.
* **Lighting & Shading Only**: applies War Thunder's extracted sky, AgX look, 45 mm camera, and material calibration (DirectX normal green-flip + raw Dagor smoothness) without loading the 3D hangar.
* **Auto Seamless Texture Paint Mode**: automatically merges visible vehicle parts into a temporary posed `WT_Paint_Proxy` sharing the exact original materials/textures when you switch to the **Texture Paint** workspace (locking `WT_Hangar` / `WT_Hangar_Ground` and targeting the `_c` Base Color slot), then deletes the proxy and restores your untouched animated rig when you leave **Texture Paint**.

See [`Addons/Blender/README.md`](Addons/Blender/README.md) for full instructions.

### Substance 3D Painter Plugin (`Addons/Substance/`)
Copy the contents of `Addons/Substance/` (`wt_substance_plugin.py`, `hdri/`, `luts/`) into Substance Painter's **Python → Plugins Folder** and reload plugins:
* **One-click Vehicle Import** (`.glb` or `.obj`): creates a DirectX MikkTSpace project, loads War Thunder's exact hangar HDRI (`WT_Hangar_Sky.exr`) and Lottes LUT (`WT_Hangar_Lottes.exr`), decodes and splits `_n` channels off the UI thread so Painter stays responsive, bakes mesh maps, sets up transparent glass materials, and builds a separated per-channel layer stack (Base Color, Roughness, Metallic, Normal, AO, Opacity) so you can hide Base Color and paint directly on top.
* **Animation Pose Sliders**: pose animated `.glb` parts directly inside Substance Painter.
* **Interactive UserSkin Export**: choose which texture sets and `_c`/`_n` maps to export (`All` / `Skinnable only` / `None`, with `Dynamic_*` unchecked by default), export as **TGA** or **War Thunder-compatible DDS (DXT5 / BC3 + mipmaps via Windows WIC)**, and auto-generate `<vehicle_id>.blk` using the embedded model metadata if no `.blk` exists in the output folder.

See [`Addons/Substance/README.md`](Addons/Substance/README.md) for full instructions.

---

## Command-line mode

```bash
python main.py --cli f_15ex m1a2_abrams
python main.py --cli -f vehicles.txt
```

* Pass vehicle IDs or names directly (fuzzy matching is used when there is no exact match).
* `-f / --file` reads a plain list (one vehicle per line) or a Windows `tree /F /A` text export.
* Exports are written to `Documents/WT Exports`.

---

## Project structure

```text
├── main.py                      # Entry point (GUI, or headless with --cli)
├── run.bat                      # Automatic launcher & environment setup
├── build_exe.bat                # Builds single-file WT-Asset-Explorer.exe (PyInstaller)
├── wt_asset_explorer.spec       # PyInstaller build specification
├── requirements.txt             # Python dependencies
├── wt_ext_cli.exe               # War Thunder VROMF unpacker (auto-downloaded by run.bat)
├── texconv.exe                  # DirectXTex fallback converter (auto-downloaded by run.bat)
├── lib/                         # Native DLLs (daKernel-dev.dll for Oodle, dae_intrinsics.dll)
├── res/                         # App icon & placeholder assets
├── docs/                        # README screenshots
├── Addons/
│   ├── Blender/                 # Blender 4.2–5.3+ addon, WT_Hangar_Template.blend, README
│   └── Substance/               # Substance 3D Painter plugin, HDRI, Lottes LUTs, README
├── wtx/                         # Application & UI layer
│   ├── gui.py                   # Main window, export workflows, background task runner
│   ├── theme.py, icons.py, banner.py, widgets.py, window_chrome.py   # Custom dark UI chrome
│   ├── loadout_panel.py         # Slot cells, stock presets, weapon picker
│   ├── settings_dialog.py       # Settings window (paths, cache, localization, icons)
│   ├── skin_dialog.py           # Interactive Create UserSkin Template picker + live .blk preview
│   ├── assets.py                # AssetLibrary facade combining index, loader & exporters
│   ├── index_store.py, asset_index.py, model_loader.py               # SQLite byte-offset index & loader
│   ├── exporter.py, attachments.py                                   # GLB/OBJ export, weapons, internals, HQ cockpit
│   ├── skin_export.py, skin_blk.py, skin_details.py, skin_docs.py, uv_guide.py, vehicle_camo.py
│   ├── vehicles.py, fonts.py    # Vehicle catalog, caching, symbols_skyquake icon font
├── vehicle_core/                # Vehicle & loadout parsing
│   ├── Loadout.py, LoadoutSearch.py, VehicleLook.py, Icons.py, vromfs.py
├── dae_core/                    # Vendored Dagor Asset Explorer backend
│   ├── parse/                   # DynModel/RendInst, materials, textures, animations, glTF/OBJ
│   │   ├── gltf_conv.py, glb_merge.py, obj_merge.py
│   │   ├── dds_io.py, tex_bake.py, tex_pipeline.py, tex_prune.py, glass_look.py
│   │   ├── localize_names.py, mat_rename.py, scene_organize.py
│   │   ├── loadout_filter.py, fx_strip.py, stray_strip.py
│   │   ├── a2d_anim.py, acl_decode.py, anm_graph.py, anm_clips.py
│   │   └── ...
│   └── util/                    # Archives, decompression, caching, logging
└── tests/                       # Automated pipeline, decode & normal tests
```

---

## Dependencies & How to run

### Dependencies
Everything is installed automatically by `run.bat` (or bundled inside `WT-Asset-Explorer.exe`):

* **Python 3.10+** (Python 3.12 or 3.13 recommended on Windows for prebuilt wheels).
* **Python packages** (`requirements.txt`):
  * `PySide6>=6.8` — desktop UI
  * `numpy>=1.26` — mesh, normal, animation, and texture processing
  * `Pillow>=11.3` — AVIF weapon icon decoding & image processing
  * `pygltflib>=1.16` — `.glb` / glTF 2.0 writing and merging
  * `zstandard>=0.22` — compressed archive & collision decoding
  * `pylzma>=0.5` *(optional)* — Python's standard library `lzma` is used when absent
  * `sqlite3` *(Python stdlib)* — asset byte-offset index store
* **Helper binaries** (downloaded automatically by `run.bat`, bundled into the release `.exe`):
  * `wt_ext_cli.exe` — unpacks `aces.vromfs.bin`, `char.vromfs.bin`, `lang.vromfs.bin` on first launch or game update.
  * `texconv.exe` — kept as a DirectXTex fallback for uncommon DDS formats (most DDS decoding now runs directly in Python via `dds_io.py` + Pillow).
  * `lib/daKernel-dev.dll` & `lib/dae_intrinsics.dll` — included in the repo for Oodle decompression and mesh math.
* **Addons**: zero external dependencies — both the Blender addon and Substance Painter plugin run inside their host app's built-in Python (Substance DDS export uses Windows' native WIC encoder).
* An internet connection is only needed to fetch vehicle preview images and initial tool downloads.

### Option 1 — Prebuilt Release (Easiest)
Download **`WT-Asset-Explorer.exe`** (and optionally **`WT-Asset-Explorer-Addons.zip`**) from the [Releases](https://github.com/NotNekroz/wt-asset-explorer/releases) page and run it directly — nothing to install.

### Option 2 — Quick start from source (Windows)
1. Install [Python 3.12 or 3.13](https://www.python.org/).
2. Double-click **`run.bat`**.

On first launch `run.bat` downloads `wt_ext_cli.exe` and `texconv.exe` if missing, creates `.venv`, installs `requirements.txt`, and launches the app.

### Option 3 — Manual setup
1. **Clone the repository**
   ```bash
   git clone https://github.com/NotNekroz/wt-asset-explorer.git
   cd wt-asset-explorer
   ```
2. **Download helper binaries** and place them next to `main.py`:
   * `wt_ext_cli.exe`: https://github.com/Warthunder-Open-Source-Foundation/wt_ext_cli/releases/download/v0.6.6/wt_ext_cli-x86_64-pc-windows-msvc.zip
   * `texconv.exe`: https://github.com/microsoft/DirectXTex/releases/latest
3. **Create a virtual environment & install dependencies**
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
4. **Launch**
   ```bash
   python main.py
   ```

On first use, open **Settings**, verify your War Thunder folder (Steam and Gaijin Launcher installs are detected automatically), and let the initial unpack/index complete. Subsequent launches are instant until a game update triggers a rebuild.

---

## Building a standalone executable

Run **`build_exe.bat`** on Windows. It sets up `.venv-build` (Python 3.13 or 3.12), installs `requirements.txt` + `PyInstaller`, and builds a self-contained **`dist\WT-Asset-Explorer.exe`** from `wt_asset_explorer.spec`.

* `wt_ext_cli.exe`, `texconv.exe`, and `lib/daKernel-dev.dll` must be present next to `main.py` (run `run.bat` once to download the binaries).
* `res/` and `ui/` are bundled automatically when present.

---

## Notes

* The tool only reads your own War Thunder installation; no game data is shipped with it. Exported models and templates are for personal use (skinning, rendering, modding). War Thunder assets belong to Gaijin Entertainment.
* If vehicle-name icons render as boxes, verify that `ui/fonts.vromfs.bin` exists in your War Thunder folder and click **Clear cache and reload** in Settings.

---

## Acknowledgments

* Game archive unpacking and VROMF extraction powered by `wt_ext_cli.exe` — [Warthunder-Open-Source-Foundation](https://github.com/Warthunder-Open-Source-Foundation).
* 3D model parsing and texture extraction routines built on **Dagor Asset Explorer** — [quentin-dh](https://github.com/quentin-dh).
* ACL animation decoding ported from [Animation Compression Library](https://github.com/nfrechette/acl) (MIT) — Nicholas Frechette.
* Texture conversion fallback via `texconv` from [DirectXTex](https://github.com/microsoft/DirectXTex) — Microsoft.
