# War Thunder Asset Explorer — Substance 3D Painter Plugin

One-click Substance 3D Painter plugin (`wt_substance_plugin.py`) that imports any `.glb` or `.obj` exported by WT Asset Explorer with War Thunder's exact hangar lighting, DirectX normals, separated per-channel layers, and direct channel-packed `.tga` UserSkin export.

## Installation
1. Open Adobe Substance 3D Painter → **Python → Plugins Folder**.
2. Copy **all contents** of this `Addons/Substance/` folder directly into that plugins folder:
   - `wt_substance_plugin.py`
   - `hdri/` (`WT_Hangar_Sky.exr`)
   - `luts/` (`WT_Hangar_Lottes.exr`, `WT_Battle_Lottes.exr`)
3. In Substance Painter click **Python → Reload Plugins Folder** (or restart Painter).

## What It Does Automatically
1. Click **File → Import War Thunder Vehicle (.glb / .obj)...** (or use the **WT Asset Explorer** dock panel).
2. Pick your exported `.glb` or `.obj`. The plugin automatically:
   - Creates a **DirectX** PBR Metallic/Roughness project (`MikkTSpace` per-fragment).
   - Loads **`WT_Hangar_Sky.exr`** (exact `35.45°` hangar sun + tarmac bounce) and **`WT_Hangar_Lottes.exr`** (exact Dagor filmic tone curve) into the viewport.
   - Splits each material's `_n_mr.png` into separate grayscale **Roughness** (restoring exact Dagor `1 - smoothness`), **Metallic**, and **AO** maps.
   - Assigns the vehicle's **Normal** & **AO** to Mesh Maps and kicks off mesh-map baking (Curvature, Position, World Space Normal, Thickness) so Smart Masks and edge-wear work immediately.
   - Builds a clean **per-channel layer stack** for every Texture Set:
     - `[WT] Base Normal (DirectX)` — Normal channel only
     - `[WT] Base Roughness (WT _n Red)` — Roughness channel only
     - `[WT] Base Metallic (WT _n Blue)` — Metallic channel only
     - `[WT] Base AO` — AO channel only (when present)
     - `[WT] Base Opacity (Alpha)` — Opacity channel only (when present)
     - `[WT] Base Color (Hide to Paint Custom Skin)` — BaseColor only (**hide/delete this layer to paint your own skin on top while keeping every rivet, normal, roughness, and metal map intact!**)
     - Dedicated empty top paint layers for **Color (RGB)**, **Roughness/Gloss (`_n` R)**, **Metallic (`_n` B)**, **Normal & Height (`_n` A/G)**, and **Opacity (Alpha)**.
3. When finished painting, click **File → Export War Thunder UserSkin (.tga)...**, pick your `War Thunder/UserSkins/<skin>/` folder, and it writes ready-to-use **`*_c.tga`** and channel-packed **`*_n.tga`** (`R = Glossiness`, `G = Normal DirectX Y`, `B = Metallic`, `A = Normal DirectX X`).
