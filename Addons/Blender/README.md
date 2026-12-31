# War Thunder Blender Add-on (Blender 4.2 – 5.3+)

Complete Blender add-on for **WT Asset Explorer** exports (`.glb` / `.obj`):

1. **Vehicle Animation Sliders** — Scans any imported War Thunder `.glb` and creates independent `0%–100%` sliders for every animation (`Landing Gear`, `Airbrake`, `Canopy / Cockpit`, `Flaps`, `Leading Edge Slats`, `Weapon / Bomb Bay`, `Arrestor Hook`, `Exhaust Nozzle`, `Elevators`, `Rudder`, `Turret`, `Wing Fold/Sweep`, etc.) so multiple parts can be posed at the same time.
2. **Import War Thunder Hangar (Cached)** — Extracts the real 3D War Thunder hangar directly from your War Thunder game files (`levels/hangar_field_premium.bin` + `.grp` models + `.dxp.bin` textures), caches it locally on disk (`%LOCALAPPDATA%\WTAssetExplorer\hangar_cache\`), snaps your vehicle onto the pad, and applies matching lighting & material shading.
   - **First import:** ~3–5 seconds (extracts & builds native `.blend` cache).
   - **Every import after that:** < 1 second (instant cache load).
   - **4 Hangar Zones:** `Aircraft Hangar (Premium)`, `Tank Workshop (Premium)`, `Outdoor Airfield Pad`, and `Outdoor Tank Pad`.
3. **Apply Lighting & Shading Only** — Separate one-click button that applies only War Thunder's extracted Nishita/Multiple-Scattering sky, AgX tone mapping, 45 mm camera, matte ground bounce, and PBR/normal calibration without importing the 3D hangar.

---

## Install (Copy & Paste / 1-Click)

### Option A — Install as a Permanent Add-on (Recommended)
1. Open Blender (`4.2+` or `5.x`).
2. Go to **Edit → Preferences → Add-ons → Install from Disk...** (top-right `⌄` menu in Blender 4.2+).
3. Select [`wt_blender_addon.py`](wt_blender_addon.py) and enable **Import-Export: WT Asset Explorer**.
4. Press **`N`** in the 3D Viewport and open the **WT Explorer** sidebar tab.

### Option B — Use the Pre-Configured Template Scene
- Open [`WT_Hangar_Template.blend`](WT_Hangar_Template.blend) directly (allow script execution if prompted). The world sky, camera, color management, and **WT Explorer** sidebar panel are ready immediately.

---

## Usage

1. Import your exported War Thunder vehicle: **File → Import → glTF 2.0 (`.glb/.gltf`)** (keep **Animation** checked for sliders).
2. Open the **`N` Sidebar → WT Explorer**:
   - **Vehicle Animation Sliders:**
     - Click **Scan Vehicle Animations**.
     - Drag individual sliders (`Landing Gear`, `Canopy / Cockpit`, `Airbrake`, `Flaps`, `Bomb Bay`, etc.) simultaneously.
     - Use **Reset All (0%)**, **Deploy All (100%)**, or **Timeline Playback** to switch back to standard Spacebar timeline playback.
   - **War Thunder 3D Hangar:**
     - Verify **Game & Tool Paths** (`WT Game` auto-detects Steam/Gaijin installs; `WTX Tool` auto-detects the `wt-asset-explorer` folder containing `dae_core/`).
     - Pick a **Hangar Zone** and click **Import War Thunder Hangar**.
     - Click **Rebuild Cache** after a major War Thunder hangar update, or **Remove** to clear the 3D hangar from the current scene while keeping the disk cache.
   - **Lighting & Shading Only:**
     - Choose **Premium Hangar (13:45 Clear)** or **Battle Midday (Clear)** and your **Vehicle Angle**, then click **Apply Lighting & Shading Only**.
     - Use **Calibrate Vehicle Materials** anytime after importing additional vehicles/weapons to flip DirectX normal green channels and restore raw War Thunder smoothness.

---

## Files in This Folder

- `wt_blender_addon.py` — Standalone Blender 4.2–5.3+ add-on (all features in one file).
- `WT_Hangar_Template.blend` — Pre-built Cycles/EEVEE look-dev template with the add-on embedded.
- `README.md` — This guide.
