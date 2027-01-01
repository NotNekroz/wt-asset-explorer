bl_info = {
    "name": "WT Asset Explorer",
    "author": "wt-asset-explorer",
    "version": (2, 0, 0),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar (N) > WT Explorer",
    "description": "War Thunder 3D Hangar importer (cached from game files), 1:1 Hangar lighting & PBR calibration, and per-animation vehicle sliders",
    "category": "Import-Export",
}
"""
WT Asset Explorer — Blender Add-on (Blender 4.2 – 5.3+)
========================================================
Features:
  1. Vehicle Animation Sliders:
     - Automatically scans any imported War Thunder .glb vehicle and creates independent
       0% - 100% sliders for every animation (Landing Gear, Airbrake, Canopy/Blister,
       Flaps, Slats, Bomb Bay, Tailhook, Exhaust Nozzle, Elevators, Rudder, Turret, etc.)
       so multiple parts can be posed simultaneously.
  2. Import War Thunder Hangar (Cached from Game Files):
     - Extracts the real 3D War Thunder hangar (Aircraft Hangar, Tank Workshop, Outdoor
       Airfield Pad, or Outdoor Tank Pad) directly from your War Thunder installation,
       caches it locally as a native .blend + .dds library for instant re-imports,
       snaps your vehicle onto the pad, and applies War Thunder lighting & material shading.
  3. Apply Lighting & Shading Only:
     - Applies War Thunder's extracted Nishita/Multiple-Scattering hangar sky, AgX tone
       curve, 45 mm camera, ground bounce, and DirectX->OpenGL normal/PBR calibration
       without importing the 3D hangar.

Install:
  Edit > Preferences > Add-ons > Install from Disk... -> select wt_blender_addon.py
  (or open in Scripting workspace and press Alt+P).
"""

from contextlib import contextmanager
import ctypes
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
import types
from typing import Optional

import bpy
from mathutils import Matrix, Vector
import numpy as np


# --------------------------------------------------------------------------- Constants
PRESETS = {
    "HANGAR": {
        "label": "Premium Hangar (13:45 Clear)",
        "sun_elev_deg": 35.45,
        "sun_azim_deg": 211.44,
        "sun_size_deg": 0.545,
        "sun_intensity": 1.0,
        "altitude_m": 27.0,
        "air_density": 0.88,
        "aerosol_density": 2.5,
        "ozone_density": 1.0,
        "ground_albedo": 0.08,
        "world_strength": 0.055,
        "look": "AgX - Medium High Contrast",
    },
    "BATTLE": {
        "label": "Battle Midday (Clear)",
        "sun_elev_deg": 45.0,
        "sun_azim_deg": 195.0,
        "sun_size_deg": 0.545,
        "sun_intensity": 1.0,
        "altitude_m": 100.0,
        "air_density": 0.89,
        "aerosol_density": 1.8,
        "ozone_density": 1.0,
        "ground_albedo": 0.10,
        "world_strength": 0.05,
        "look": "AgX - Base Contrast",
    },
}

VEHICLE_SUN_OFFSETS = {
    "AIRCRAFT": 221.4,
    "TANK": 313.4,
    "SHIP": 3.4,
    "HANGAR_RAW": 211.4,
}

# Exact War Thunder hangar pad positions from config/hangar.blk (levels/hangar_field_premium.bin)
HANGAR_ZONES = {
    "AIRCRAFT_PREMIUM": {
        "label": "Aircraft Hangar (Premium)",
        "pos": (288.2, 29.9, 565.45),
        "rot_deg": 0.0,
        "radius": 135.0,
        "tree_radius": 240.0,
        "indoor": True,
        "sun_vehicle": "AIRCRAFT",
    },
    "TANK_PREMIUM": {
        "label": "Tank Workshop (Premium)",
        "pos": (-56.8411, 46.0, -712.03),
        "rot_deg": 45.0,
        "radius": 85.0,
        "tree_radius": 180.0,
        "indoor": True,
        "sun_vehicle": "TANK",
    },
    "AIRCRAFT_OUTDOOR": {
        "label": "Outdoor Airfield Pad",
        "pos": (379.2, 29.8, 588.8),
        "rot_deg": -10.0,
        "radius": 145.0,
        "tree_radius": 260.0,
        "indoor": False,
        "sun_vehicle": "AIRCRAFT",
    },
    "TANK_OUTDOOR": {
        "label": "Outdoor Tank Pad",
        "pos": (13.9, 45.9, -640.3),
        "rot_deg": -102.0,
        "radius": 125.0,
        "tree_radius": 240.0,
        "indoor": False,
        "sun_vehicle": "TANK",
    },
}

# Skip tiny grass/trash/debris clutter when building the 3D hangar so load & viewport stay crisp
_HANGAR_SKIP_PREFIXES = (
    "ground_plant_",
    "debris_concrete_small_",
    "wooden_stick_",
    "hangar_field_papers_debris",
    "hangar_field_leaves_debris",
    "hangar_stone_small_",
    "wt_garbadge_",
)

WORLD_NAME = "WT_Hangar_World"
GROUND_NAME = "WT_Hangar_Ground"
GROUND_MAT_NAME = "WT_Hangar_Ground_Mat"
CAMERA_NAME = "WT_Hangar_Camera"
HANGAR_COLLECTION_NAME = "WT_Hangar"
PAINT_PROXY_NAME = "WT_Paint_Proxy"
_PAINT_HIDDEN_PROP = "wt_paint_hidden_objs"
_PAINT_AUTO_PROP = "wt_paint_auto_created"
_PAINT_PROXY_BUSY = False
_MSGBUS_OWNER = object()

GRP_FLIP_G = "WT_Flip_Normal_G"
GRP_RAW_ROUGH = "WT_Raw_Smoothness"
GRP_DAGOR_N = "WT_Dagor_N_Unpack"

EXPORTER_SMOOTH_SCALE = 0.78
CACHE_SCHEMA_VERSION = 8

# Hero/close-up textures that keep 2K HQ resolution; distant props/trees use crisp base resolution (6x-8x less VRAM!)
_HANGAR_HQ_TEX_PREFIXES = (
    "hangar_field_premium_main_tex_d",
    "hangar_field_premium_detailed_tex_d",
    "hangar_field_premium_tank_interior",
    "aircraft_zone",
    "hangar_floor",
    "ground_decal_road_marking",
    "decal_pavement_marking",
    "concrete_floor_overlay",
    "mountain_large_a",
)

# Small outdoor clutter culled beyond 45m for indoor hangars (completely hidden behind solid walls)
_INDOOR_FAR_CLUTTER_KEYWORDS = (
    "cardboard",
    "pallet",
    "tyre",
    "barrel",
    "fence_a_column",
    "wooden_crate",
    "supplies_container",
    "conex_box",
    "sandbag",
    "portable_toilet",
    "gas_cylinder",
    "ammunition_box",
    "box_pile",
)

# Hero RendInsts that always stay at LOD 0
_HERO_RI_PREFIXES = (
    "aircraft_zone_",
    "hangar_floor",
    "hangar_field_premium_tank_interior",
    "hangar_gate",
)

SKIP_ANIM_WORDS = ("_anim",)
STASH_ACTION_KEY = "wt_stash_action"
STASH_ACTION_SLOT_KEY = "wt_stash_action_slot"
SLIDER_VALUES_KEY = "wt_slider_values"
_ANIM_ROOT_PROP = "wt_anim_root_name"

# Friendly labels and sort priority for common War Thunder animation clips
_CLIP_LABELS = {
    "gear": ("Landing Gear", 10),
    "gear_c": ("Nose / Center Gear", 11),
    "gear_l": ("Left Landing Gear", 12),
    "gear_r": ("Right Landing Gear", 13),
    "airbrake": ("Airbrake", 20),
    "airbrakes": ("Airbrakes", 20),
    "air_brake": ("Airbrake", 20),
    "blister": ("Canopy / Cockpit", 30),
    "canopy": ("Canopy / Cockpit", 30),
    "cockpit_door": ("Cockpit Door", 31),
    "flap": ("Flaps", 40),
    "flaps": ("Flaps", 40),
    "slat": ("Leading Edge Slats", 45),
    "slats": ("Leading Edge Slats", 45),
    "bomb_hatch": ("Weapon / Bomb Bay (All)", 50),
    "bombhatch_1_proc": ("Bomb Bay Hatch 1", 51),
    "bombhatch_2_proc": ("Bomb Bay Hatch 2", 52),
    "bombhatch_3_proc": ("Bomb Bay Hatch 3", 53),
    "bombhatch_4_proc": ("Bomb Bay Hatch 4", 54),
    "wing_fold": ("Wing Fold", 60),
    "wing_sweep": ("Wing Sweep", 61),
    "sweep": ("Wing Sweep", 61),
    "hook": ("Arrestor Hook", 65),
    "nozzle": ("Exhaust Nozzle", 70),
    "radiator": ("Intake / Radiator", 75),
    "elevator": ("Elevators", 80),
    "elevator_act": ("Elevator Actuators", 81),
    "rudder": ("Rudder", 82),
    "aileron": ("Ailerons", 83),
    "flaperon": ("Flaperons", 84),
    "refueling": ("Refueling Probe", 86),
    "gun_cover_state": ("Gun Cover", 90),
    "gun_rotate_01": ("Gun Barrel Spin", 91),
    "pylon_launchers": ("Pylons / Launchers", 95),
    "turret": ("Turret Rotation", 100),
    "gun": ("Main Gun Elevation", 101),
    "radar": ("Radar Fold / Spin", 105),
    "other_full_clip": ("Other Animated Parts", 200),
}


# --------------------------------------------------------------------------- Path & Cache Helpers
def _default_cache_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.cache")
    return Path(base) / "WTAssetExplorer" / "hangar_cache"


def _auto_detect_wt_dir() -> str:
    candidates = [
        r"C:\Program Files (x86)\Steam\steamapps\common\War Thunder",
        r"C:\Program Files\Steam\steamapps\common\War Thunder",
        r"D:\SteamLibrary\steamapps\common\War Thunder",
        r"E:\SteamLibrary\steamapps\common\War Thunder",
        r"C:\WarThunder",
        r"D:\WarThunder",
    ]
    for c in candidates:
        p = Path(c)
        if (p / "levels" / "hangar_field_premium.bin").is_file():
            return str(p)
    return ""


def _auto_detect_dae_core() -> str:
    """Locate WT Asset Explorer's dae_core folder (repo checkout or packaged release)."""
    here = Path(__file__).resolve()
    candidates = []
    # Check relative to this script (Addons/Blender/wt_blender_addon.py -> repo root)
    for parent in list(here.parents)[:5]:
        candidates.append(parent / "dae_core")
        candidates.append(parent / "_internal" / "dae_core")
    env_dir = os.environ.get("WTX_APP_DIR")
    if env_dir:
        candidates.append(Path(env_dir) / "dae_core")
        candidates.append(Path(env_dir) / "_internal" / "dae_core")
    # Common workspace/user locations
    home = Path.home()
    for sub in (
        "orca/wt-asset-explorer/dae_core",
        "wt-asset-explorer/dae_core",
        "Documents/wt-asset-explorer/dae_core",
        "Desktop/wt-asset-explorer/dae_core",
    ):
        candidates.append(home / sub)
    for c in candidates:
        if (c / "parse" / "dbld.py").is_file():
            return str(c.parent)
    return ""


def _resolve_dae_core_dir(wtx_dir: str) -> Optional[Path]:
    if wtx_dir:
        resolved = bpy.path.abspath(wtx_dir)
        p = Path(resolved)
        for cand in (p, p / "dae_core", p / "_internal" / "dae_core", p / "_internal"):
            if (cand / "parse" / "dbld.py").is_file():
                return cand
    auto = _auto_detect_dae_core()
    if auto:
        return _resolve_dae_core_dir(auto)
    return None


@contextmanager
def _dae_core_import_scope(wtx_dir: str):
    """Temporarily add dae_core to sys.path and provide a scoped PIL stub cleaned up on exit."""
    core = _resolve_dae_core_dir(wtx_dir)
    if core is None:
        raise FileNotFoundError(
            "Could not find WT Asset Explorer's 'dae_core' folder. "
            "Set the 'WT Asset Explorer Folder' path in the WT Explorer panel."
        )
    added_stubs: dict[str, types.ModuleType] = {}
    if "PIL" not in sys.modules:
        pil = types.ModuleType("PIL")
        pil.__path__ = []
        pil_img = types.ModuleType("PIL.Image")
        pil_chops = types.ModuleType("PIL.ImageChops")
        pil_chops.invert = None
        pil.Image = pil_img
        added_stubs["PIL"] = pil
        added_stubs["PIL.Image"] = pil_img
        added_stubs["PIL.ImageChops"] = pil_chops
        sys.modules.update(added_stubs)
    core_str = str(core)
    if core_str not in sys.path:
        sys.path.insert(0, core_str)
    try:
        yield core
    finally:
        for mod_name, mod_obj in added_stubs.items():
            if sys.modules.get(mod_name) is mod_obj:
                sys.modules.pop(mod_name, None)


def _mix_rgba_sockets(mix_node):
    """Return (factor, a, b, result) RGBA sockets on ShaderNodeMix safely across Blender 4.2-5.x."""
    fac = next(s for s in mix_node.inputs if s.name == "Factor" and s.type == "VALUE")
    a = next(s for s in mix_node.inputs if s.name == "A" and s.type == "RGBA")
    b = next(s for s in mix_node.inputs if s.name == "B" and s.type == "RGBA")
    res = next(s for s in mix_node.outputs if s.name == "Result" and s.type == "RGBA")
    return fac, a, b, res


# --------------------------------------------------------------------------- Reusable Shader Node Groups
def _add_group_socket(tree, name: str, in_out: str, socket_type: str):
    return tree.interface.new_socket(name=name, in_out=in_out, socket_type=socket_type)


def ensure_flip_normal_g_group():
    """Node group: flips Green channel (DirectX +Y-down -> OpenGL +Y-up) for tangent-space normal maps."""
    grp = bpy.data.node_groups.get(GRP_FLIP_G)
    if grp is not None:
        return grp

    grp = bpy.data.node_groups.new(GRP_FLIP_G, "ShaderNodeTree")
    grp.use_fake_user = True
    _add_group_socket(grp, "Color", "INPUT", "NodeSocketColor")
    _add_group_socket(grp, "Color", "OUTPUT", "NodeSocketColor")

    nodes, links = grp.nodes, grp.links
    n_in = nodes.new("NodeGroupInput")
    n_in.location = (-420, 0)
    n_out = nodes.new("NodeGroupOutput")
    n_out.location = (420, 0)

    sep = nodes.new("ShaderNodeSeparateColor")
    sep.location = (-200, 0)
    sub = nodes.new("ShaderNodeMath")
    sub.operation = "SUBTRACT"
    sub.inputs[0].default_value = 1.0
    sub.location = (0, 0)
    comb = nodes.new("ShaderNodeCombineColor")
    comb.location = (200, 0)

    links.new(n_in.outputs["Color"], sep.inputs["Color"])
    links.new(sep.outputs["Red"], comb.inputs["Red"])
    links.new(sep.outputs["Green"], sub.inputs[1])
    links.new(sub.outputs["Value"], comb.inputs["Green"])
    links.new(sep.outputs["Blue"], comb.inputs["Blue"])
    links.new(comb.outputs["Color"], n_out.inputs["Color"])
    return grp


def ensure_raw_smoothness_group():
    """Node group: converts exported studio roughness (1 - 0.78*s) back to exact Dagor roughness (1 - s)."""
    grp = bpy.data.node_groups.get(GRP_RAW_ROUGH)
    if grp is not None:
        return grp

    grp = bpy.data.node_groups.new(GRP_RAW_ROUGH, "ShaderNodeTree")
    grp.use_fake_user = True
    _add_group_socket(grp, "Roughness", "INPUT", "NodeSocketFloat")
    _add_group_socket(grp, "Roughness", "OUTPUT", "NodeSocketFloat")

    nodes, links = grp.nodes, grp.links
    n_in = nodes.new("NodeGroupInput")
    n_in.location = (-520, 0)
    n_out = nodes.new("NodeGroupOutput")
    n_out.location = (520, 0)

    one_minus_in = nodes.new("ShaderNodeMath")
    one_minus_in.operation = "SUBTRACT"
    one_minus_in.inputs[0].default_value = 1.0
    one_minus_in.location = (-300, 0)

    div_scale = nodes.new("ShaderNodeMath")
    div_scale.operation = "DIVIDE"
    div_scale.inputs[1].default_value = EXPORTER_SMOOTH_SCALE
    div_scale.use_clamp = True
    div_scale.location = (-100, 0)

    one_minus_s = nodes.new("ShaderNodeMath")
    one_minus_s.operation = "SUBTRACT"
    one_minus_s.inputs[0].default_value = 1.0
    one_minus_s.location = (100, 0)

    clamp_out = nodes.new("ShaderNodeClamp")
    clamp_out.inputs["Min"].default_value = 0.02
    clamp_out.inputs["Max"].default_value = 1.0
    clamp_out.location = (300, 0)

    links.new(n_in.outputs["Roughness"], one_minus_in.inputs[1])
    links.new(one_minus_in.outputs["Value"], div_scale.inputs[0])
    links.new(div_scale.outputs["Value"], one_minus_s.inputs[1])
    links.new(one_minus_s.outputs["Value"], clamp_out.inputs["Value"])
    links.new(clamp_out.outputs["Result"], n_out.inputs["Roughness"])
    return grp


def ensure_dagor_n_unpack_group():
    """Node group: unpacks raw War Thunder *_n.dds (A=X, G=Y DirectX, R=Smoothness, B=Metalness)
    directly on GPU into OpenGL Normal Color, Roughness, and Metallic sockets."""
    grp = bpy.data.node_groups.get(GRP_DAGOR_N)
    if grp is not None:
        return grp

    grp = bpy.data.node_groups.new(GRP_DAGOR_N, "ShaderNodeTree")
    grp.use_fake_user = True
    _add_group_socket(grp, "Color", "INPUT", "NodeSocketColor")
    _add_group_socket(grp, "Alpha", "INPUT", "NodeSocketFloat")
    _add_group_socket(grp, "Normal Color", "OUTPUT", "NodeSocketColor")
    _add_group_socket(grp, "Roughness", "OUTPUT", "NodeSocketFloat")
    _add_group_socket(grp, "Metallic", "OUTPUT", "NodeSocketFloat")

    nodes, links = grp.nodes, grp.links
    n_in = nodes.new("NodeGroupInput")
    n_in.location = (-720, 0)
    n_out = nodes.new("NodeGroupOutput")
    n_out.location = (640, 0)

    sep = nodes.new("ShaderNodeSeparateColor")
    sep.location = (-500, 120)
    links.new(n_in.outputs["Color"], sep.inputs["Color"])

    rough = nodes.new("ShaderNodeMath")
    rough.operation = "SUBTRACT"
    rough.inputs[0].default_value = 1.0
    rough.use_clamp = True
    rough.location = (-120, 260)
    links.new(sep.outputs["Red"], rough.inputs[1])
    links.new(rough.outputs["Value"], n_out.inputs["Roughness"])
    links.new(sep.outputs["Blue"], n_out.inputs["Metallic"])

    inv_g = nodes.new("ShaderNodeMath")
    inv_g.operation = "SUBTRACT"
    inv_g.inputs[0].default_value = 1.0
    inv_g.location = (-260, 40)
    links.new(sep.outputs["Green"], inv_g.inputs[1])

    nx = nodes.new("ShaderNodeMath")
    nx.operation = "MULTIPLY_ADD"
    nx.inputs[1].default_value = 2.0
    nx.inputs[2].default_value = -1.0
    nx.location = (-260, -140)
    links.new(n_in.outputs["Alpha"], nx.inputs[0])

    ny = nodes.new("ShaderNodeMath")
    ny.operation = "MULTIPLY_ADD"
    ny.inputs[1].default_value = 2.0
    ny.inputs[2].default_value = -1.0
    ny.location = (-60, -260)
    links.new(inv_g.outputs["Value"], ny.inputs[0])

    nx2 = nodes.new("ShaderNodeMath")
    nx2.operation = "MULTIPLY"
    nx2.location = (-40, -120)
    links.new(nx.outputs["Value"], nx2.inputs[0])
    links.new(nx.outputs["Value"], nx2.inputs[1])

    ny2 = nodes.new("ShaderNodeMath")
    ny2.operation = "MULTIPLY"
    ny2.location = (120, -260)
    links.new(ny.outputs["Value"], ny2.inputs[0])
    links.new(ny.outputs["Value"], ny2.inputs[1])

    sum2 = nodes.new("ShaderNodeMath")
    sum2.operation = "ADD"
    sum2.location = (140, -120)
    links.new(nx2.outputs["Value"], sum2.inputs[0])
    links.new(ny2.outputs["Value"], sum2.inputs[1])

    nz2 = nodes.new("ShaderNodeMath")
    nz2.operation = "SUBTRACT"
    nz2.inputs[0].default_value = 1.0
    nz2.use_clamp = True
    nz2.location = (280, -120)
    links.new(sum2.outputs["Value"], nz2.inputs[1])

    nz = nodes.new("ShaderNodeMath")
    nz.operation = "SQRT"
    nz.location = (420, -120)
    links.new(nz2.outputs["Value"], nz.inputs[0])

    z_enc = nodes.new("ShaderNodeMath")
    z_enc.operation = "MULTIPLY_ADD"
    z_enc.inputs[1].default_value = 0.5
    z_enc.inputs[2].default_value = 0.5
    z_enc.location = (420, 40)
    links.new(nz.outputs["Value"], z_enc.inputs[0])

    comb = nodes.new("ShaderNodeCombineColor")
    comb.location = (440, 220)
    links.new(n_in.outputs["Alpha"], comb.inputs["Red"])
    links.new(inv_g.outputs["Value"], comb.inputs["Green"])
    links.new(z_enc.outputs["Value"], comb.inputs["Blue"])
    links.new(comb.outputs["Color"], n_out.inputs["Normal Color"])
    return grp


# --------------------------------------------------------------------------- 1. Lighting & Material Calibration
def _is_hangar_or_helper_obj(obj) -> bool:
    if obj.name in (GROUND_NAME, CAMERA_NAME, PAINT_PROXY_NAME):
        return True
    if obj.get("wt_hangar_prop") or obj.get("wt_paint_proxy"):
        return True
    for c in obj.users_collection:
        if c.name == HANGAR_COLLECTION_NAME:
            return True
    return False


def _lock_hangar_selection(scene) -> None:
    """Prevent WT_Hangar_Ground and WT_Hangar props from stealing viewport clicks or Texture Paint focus."""
    for obj in scene.objects:
        if obj.name == GROUND_NAME or obj.get("wt_hangar_prop"):
            try:
                obj.hide_select = True
                obj.select_set(False)
            except Exception:
                pass
    coll = bpy.data.collections.get(HANGAR_COLLECTION_NAME)
    if coll is not None:
        for obj in coll.all_objects:
            try:
                obj.hide_select = True
                obj.select_set(False)
            except Exception:
                pass


def _vehicle_bounds(scene):
    """Return (min_vec, max_vec) of all imported vehicle meshes (excluding Hangar & helpers), or None."""
    pts = []
    for obj in scene.objects:
        if obj.type == "MESH" and not _is_hangar_or_helper_obj(obj) and not obj.hide_render:
            for c in obj.bound_box:
                pts.append(obj.matrix_world @ Vector(c))
    if not pts:
        return None
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return mn, mx


def setup_world(
    scene,
    preset: str = "HANGAR",
    sun_elev_deg: Optional[float] = None,
    sun_azim_deg: Optional[float] = None,
):
    cfg = PRESETS.get(preset, PRESETS["HANGAR"])
    elev = cfg["sun_elev_deg"] if sun_elev_deg is None else float(sun_elev_deg)
    azim = cfg["sun_azim_deg"] if sun_azim_deg is None else float(sun_azim_deg)

    world = bpy.data.worlds.get(WORLD_NAME) or bpy.data.worlds.new(WORLD_NAME)
    world.use_nodes = True
    scene.world = world

    nt = world.node_tree
    nt.nodes.clear()

    sky = nt.nodes.new("ShaderNodeTexSky")
    sky.location = (-360, 0)
    sky_items = {e.identifier for e in sky.bl_rna.properties["sky_type"].enum_items}
    if "MULTIPLE_SCATTERING" in sky_items:
        sky.sky_type = "MULTIPLE_SCATTERING"
    elif "NISHITA" in sky_items:
        sky.sky_type = "NISHITA"

    sky.sun_disc = True
    sky.sun_size = math.radians(cfg["sun_size_deg"])
    sky.sun_intensity = cfg["sun_intensity"]
    sky.sun_elevation = math.radians(elev)
    sky.sun_rotation = math.radians(azim)
    sky.altitude = cfg["altitude_m"]
    sky.air_density = cfg["air_density"]
    if hasattr(sky, "aerosol_density"):
        sky.aerosol_density = cfg["aerosol_density"]
    elif hasattr(sky, "dust_density"):
        sky.dust_density = cfg["aerosol_density"]
    sky.ozone_density = cfg["ozone_density"]
    if hasattr(sky, "ground_albedo"):
        sky.ground_albedo = cfg["ground_albedo"]

    bg_lit = nt.nodes.new("ShaderNodeBackground")
    bg_lit.name = "WT_Sky_Lighting"
    bg_lit.location = (80, 120)
    bg_lit.inputs["Strength"].default_value = cfg["world_strength"]
    nt.links.new(sky.outputs["Color"], bg_lit.inputs["Color"])

    # Camera-visible sky: brighter natural War Thunder afternoon blue + soft sunlit cumulus clouds
    # projected onto the upper hemisphere, leaving exact physical sun/sky lighting untouched on objects!
    tc = nt.nodes.new("ShaderNodeTexCoord")
    tc.location = (-1080, -280)
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    sep.location = (-880, -280)
    nt.links.new(tc.outputs["Generated"], sep.inputs["Vector"])

    # Project sky ray onto horizontal cloud plane (x/max(z,0.06), y/max(z,0.06))
    z_clamped = nt.nodes.new("ShaderNodeMath")
    z_clamped.operation = "MAXIMUM"
    z_clamped.inputs[1].default_value = 0.06
    z_clamped.location = (-680, -400)
    nt.links.new(sep.outputs["Z"], z_clamped.inputs[0])

    cx = nt.nodes.new("ShaderNodeMath")
    cx.operation = "DIVIDE"
    cx.location = (-480, -220)
    nt.links.new(sep.outputs["X"], cx.inputs[0])
    nt.links.new(z_clamped.outputs["Value"], cx.inputs[1])

    cy = nt.nodes.new("ShaderNodeMath")
    cy.operation = "DIVIDE"
    cy.location = (-480, -380)
    nt.links.new(sep.outputs["Y"], cy.inputs[0])
    nt.links.new(z_clamped.outputs["Value"], cy.inputs[1])

    comb_c = nt.nodes.new("ShaderNodeCombineXYZ")
    comb_c.location = (-300, -300)
    nt.links.new(cx.outputs["Value"], comb_c.inputs["X"])
    nt.links.new(cy.outputs["Value"], comb_c.inputs["Y"])

    n_cloud = nt.nodes.new("ShaderNodeTexNoise")
    n_cloud.location = (-120, -320)
    n_cloud.inputs["Scale"].default_value = 0.28
    n_cloud.inputs["Detail"].default_value = 7.0
    n_cloud.inputs["Roughness"].default_value = 0.62
    n_cloud.inputs["Distortion"].default_value = 0.14
    nt.links.new(comb_c.outputs["Vector"], n_cloud.inputs["Vector"])

    mr_cloud = nt.nodes.new("ShaderNodeMapRange")
    mr_cloud.interpolation_type = "SMOOTHSTEP"
    mr_cloud.location = (80, -320)
    mr_cloud.inputs["From Min"].default_value = 0.49
    mr_cloud.inputs["From Max"].default_value = 0.78
    mr_cloud.inputs["To Min"].default_value = 0.0
    mr_cloud.inputs["To Max"].default_value = 0.78
    nt.links.new(n_cloud.outputs["Fac"], mr_cloud.inputs["Value"])

    # Fade clouds smoothly near the horizon so they blend cleanly into atmospheric haze
    mr_horiz = nt.nodes.new("ShaderNodeMapRange")
    mr_horiz.interpolation_type = "SMOOTHSTEP"
    mr_horiz.location = (-120, -560)
    mr_horiz.inputs["From Min"].default_value = 0.03
    mr_horiz.inputs["From Max"].default_value = 0.24
    mr_horiz.inputs["To Min"].default_value = 0.0
    mr_horiz.inputs["To Max"].default_value = 1.0
    nt.links.new(sep.outputs["Z"], mr_horiz.inputs["Value"])

    cloud_fac = nt.nodes.new("ShaderNodeMath")
    cloud_fac.operation = "MULTIPLY"
    cloud_fac.location = (280, -360)
    nt.links.new(mr_cloud.outputs["Result"], cloud_fac.inputs[0])
    nt.links.new(mr_horiz.outputs["Result"], cloud_fac.inputs[1])

    # Mix Nishita sky with warm sunlit cumulus cloud radiance for camera view
    mix_sky = nt.nodes.new("ShaderNodeMix")
    mix_sky.data_type = "RGBA"
    mix_sky.location = (460, -140)
    mix_sky_fac, mix_sky_a, mix_sky_b, mix_sky_res = _mix_rgba_sockets(mix_sky)
    mix_sky_b.default_value = (14.5, 14.2, 13.6, 1.0)
    nt.links.new(cloud_fac.outputs["Value"], mix_sky_fac)
    nt.links.new(sky.outputs["Color"], mix_sky_a)

    bg_cam = nt.nodes.new("ShaderNodeBackground")
    bg_cam.name = "WT_Sky_Camera"
    bg_cam.location = (660, -140)
    bg_cam.inputs["Strength"].default_value = 0.15 if preset == "HANGAR" else 0.13
    nt.links.new(mix_sky_res, bg_cam.inputs["Color"])

    lp = nt.nodes.new("ShaderNodeLightPath")
    lp.location = (660, 260)

    mix_sh = nt.nodes.new("ShaderNodeMixShader")
    mix_sh.location = (880, 40)
    nt.links.new(lp.outputs["Is Camera Ray"], mix_sh.inputs["Fac"])
    nt.links.new(bg_lit.outputs["Background"], mix_sh.inputs[1])
    nt.links.new(bg_cam.outputs["Background"], mix_sh.inputs[2])

    out = nt.nodes.new("ShaderNodeOutputWorld")
    out.location = (1080, 40)
    nt.links.new(mix_sh.outputs["Shader"], out.inputs["Surface"])
    return world


def _sync_viewports_for_hangar() -> None:
    """Ensure 3D viewports show the WT world sky in Material Preview and don't clip distant mountains."""
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        scr = getattr(win, "screen", None)
        if scr is None:
            continue
        for area in scr.areas:
            if area.type != "VIEW_3D":
                continue
            for sp in area.spaces:
                if sp.type == "VIEW_3D":
                    if sp.clip_end < 25000.0:
                        sp.clip_end = 25000.0
                    sh = sp.shading
                    try:
                        sh.use_scene_world = True
                        sh.use_scene_lights = True
                    except Exception:
                        pass
                    try:
                        sh.use_scene_world_render = True
                        sh.use_scene_lights_render = True
                    except Exception:
                        pass


def setup_ground(scene, enabled: bool = True):
    obj = bpy.data.objects.get(GROUND_NAME)
    if not enabled:
        if obj is not None:
            obj.hide_viewport = True
            obj.hide_render = True
        return obj

    if obj is None:
        mesh = bpy.data.meshes.new(GROUND_NAME + "_Mesh")
        s = 80.0
        mesh.from_pydata([(-s, -s, 0.0), (s, -s, 0.0), (s, s, 0.0), (-s, s, 0.0)], [], [(0, 1, 2, 3)])
        mesh.update()
        obj = bpy.data.objects.new(GROUND_NAME, mesh)
        scene.collection.objects.link(obj)
    elif obj.name not in scene.collection.objects:
        scene.collection.objects.link(obj)

    obj.hide_viewport = False
    obj.hide_render = False
    obj.hide_select = True

    bounds = _vehicle_bounds(scene)
    obj.location = (0.0, 0.0, bounds[0].z - 0.002 if bounds is not None else 0.0)

    mat = bpy.data.materials.get(GROUND_MAT_NAME) or bpy.data.materials.new(GROUND_MAT_NAME)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.06, 0.062, 0.065, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.88
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.25
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (300, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    if len(obj.data.materials) == 0:
        obj.data.materials.append(mat)
    else:
        obj.data.materials[0] = mat
    return obj


def setup_camera(scene, focal_mm: float = 45.0):
    cam_obj = bpy.data.objects.get(CAMERA_NAME)
    if cam_obj is None or cam_obj.type != "CAMERA":
        cam_data = bpy.data.cameras.new(CAMERA_NAME)
        cam_obj = bpy.data.objects.new(CAMERA_NAME, cam_data)
        scene.collection.objects.link(cam_obj)
    elif cam_obj.name not in scene.collection.objects:
        scene.collection.objects.link(cam_obj)

    cam_obj.data.lens = float(focal_mm)
    cam_obj.data.sensor_width = 36.0
    cam_obj.data.clip_start = 0.05
    cam_obj.data.clip_end = 25000.0
    scene.camera = cam_obj

    bounds = _vehicle_bounds(scene)
    if bounds is not None:
        mn, mx = bounds
        center = (mn + mx) * 0.5
        radius = max((mx - mn).length * 0.5, 2.5)
    else:
        center = Vector((0.0, 0.0, 1.5))
        radius = 6.0

    dist = radius * 2.35
    az = math.radians(38.0)
    el = math.radians(7.5)
    offset = Vector((
        dist * math.cos(el) * math.cos(az),
        -dist * math.cos(el) * math.sin(az),
        dist * math.sin(el),
    ))
    cam_obj.location = center + offset
    direction = center - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return cam_obj


def setup_color_management(scene, preset: str = "HANGAR"):
    cfg = PRESETS.get(preset, PRESETS["HANGAR"])
    vs = scene.view_settings
    for vt in ("AgX", "Filmic", "Standard"):
        try:
            vs.view_transform = vt
            break
        except Exception:
            pass
    try:
        vs.look = cfg["look"]
    except Exception:
        try:
            vs.look = "None"
        except Exception:
            pass
    vs.exposure = 0.0
    vs.gamma = 1.0
    # Ensure stacked WT ground decals & pine/spruce alpha foliage never hit Cycles' default 8-bounce black cutoff
    if hasattr(scene, "cycles") and hasattr(scene.cycles, "transparent_max_bounces"):
        if scene.cycles.transparent_max_bounces < 32:
            scene.cycles.transparent_max_bounces = 32


def _is_glass_material(mat) -> bool:
    name = (mat.name or "").lower()
    if "glass" in name or "canopy" in name or "optic" in name:
        return True
    if mat.use_nodes and mat.node_tree:
        for n in mat.node_tree.nodes:
            if n.type == "TEX_IMAGE" and n.image and "_glass_mr" in n.image.name.lower():
                return True
    return False


def _set_image_colorspace_non_color(img) -> None:
    if img is None:
        return
    for cs in ("Non-Color", "Raw", "Linear"):
        try:
            img.colorspace_settings.name = cs
            return
        except Exception:
            pass


_TRACE_PASSTHROUGH_TYPES = {
    "SEPXYZ",
    "SEPRGB",
    "SEPARATE_COLOR",
    "GROUP",
    "MATH",
    "MAP_RANGE",
    "MIX",
    "MIX_RGB",
    "HUE_SAT",
    "REROUTE",
    "BRIGHTCONTRAST",
    "GAMMA",
}


def _trace_upstream_image(sock):
    if sock is None:
        return None
    visited = set()
    queue = [sock]
    while queue:
        cur = queue.pop(0)
        if cur is None or not cur.is_linked:
            continue
        for lnk in cur.links:
            node = lnk.from_node
            if node is None or node in visited:
                continue
            visited.add(node)
            if node.type == "TEX_IMAGE":
                return node
            if node.type in _TRACE_PASSTHROUGH_TYPES:
                # Prefer primary color/data inputs over Factor/Fac masks when branching through Mix nodes
                primary = [i for i in node.inputs if i.is_linked and i.name not in ("Factor", "Fac")]
                secondary = [i for i in node.inputs if i.is_linked and i.name in ("Factor", "Fac")]
                queue.extend(primary)
                queue.extend(secondary)
    return None


def calibrate_material(mat, flip_directx_g: bool = True, restore_raw_smoothness: bool = True) -> bool:
    if not mat or not mat.use_nodes or not mat.node_tree:
        return False
    if mat.name == GROUND_MAT_NAME or mat.get("wt_hangar_mat"):
        return False

    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        return False

    changed = False
    is_glass = _is_glass_material(mat)

    if not is_glass and "Specular IOR Level" in bsdf.inputs and not bsdf.inputs["Specular IOR Level"].is_linked:
        if abs(bsdf.inputs["Specular IOR Level"].default_value - 0.5) > 1e-4:
            bsdf.inputs["Specular IOR Level"].default_value = 0.5
            changed = True

    # Normal Map: DirectX (+Y down) -> OpenGL (+Y up)
    norm_in = bsdf.inputs.get("Normal")
    if norm_in and norm_in.is_linked:
        nmap = norm_in.links[0].from_node
        if nmap.type == "NORMAL_MAP":
            col_in = nmap.inputs.get("Color")
            if col_in and col_in.is_linked:
                src_link = col_in.links[0]
                src_node = src_link.from_node
                src_sock = src_link.from_socket
                tex_node = _trace_upstream_image(col_in)
                if tex_node and tex_node.image:
                    _set_image_colorspace_non_color(tex_node.image)
                if src_node.type == "GROUP" and src_node.node_tree and src_node.node_tree.name == GRP_DAGOR_N:
                    pass
                elif flip_directx_g:
                    if not (src_node.type == "GROUP" and src_node.node_tree and src_node.node_tree.name == GRP_FLIP_G):
                        flip_node = nodes.new("ShaderNodeGroup")
                        flip_node.node_tree = ensure_flip_normal_g_group()
                        flip_node.name = "WT_Flip_Normal_G_Node"
                        flip_node.location = (nmap.location.x - 200, nmap.location.y)
                        links.remove(src_link)
                        links.new(src_sock, flip_node.inputs["Color"])
                        links.new(flip_node.outputs["Color"], col_in)
                        changed = True
                else:
                    if src_node.type == "GROUP" and src_node.node_tree and src_node.node_tree.name == GRP_FLIP_G:
                        if src_node.inputs["Color"].is_linked:
                            orig_sock = src_node.inputs["Color"].links[0].from_socket
                            links.remove(src_link)
                            links.new(orig_sock, col_in)
                            nodes.remove(src_node)
                            changed = True

    # Roughness: undo exporter's 0.78 smoothness scale
    rough_in = bsdf.inputs.get("Roughness")
    if rough_in and rough_in.is_linked and not is_glass:
        r_link = rough_in.links[0]
        r_node = r_link.from_node
        r_sock = r_link.from_socket
        tex_node = _trace_upstream_image(rough_in)
        if tex_node and tex_node.image:
            _set_image_colorspace_non_color(tex_node.image)
        if r_node.type == "GROUP" and r_node.node_tree and r_node.node_tree.name == GRP_DAGOR_N:
            pass
        elif restore_raw_smoothness:
            if not (r_node.type == "GROUP" and r_node.node_tree and r_node.node_tree.name == GRP_RAW_ROUGH):
                raw_node = nodes.new("ShaderNodeGroup")
                raw_node.node_tree = ensure_raw_smoothness_group()
                raw_node.name = "WT_Raw_Smoothness_Node"
                raw_node.location = (bsdf.location.x - 220, bsdf.location.y - 180)
                links.remove(r_link)
                links.new(r_sock, raw_node.inputs["Roughness"])
                links.new(raw_node.outputs["Roughness"], rough_in)
                changed = True
        else:
            if r_node.type == "GROUP" and r_node.node_tree and r_node.node_tree.name == GRP_RAW_ROUGH:
                if r_node.inputs["Roughness"].is_linked:
                    orig_sock = r_node.inputs["Roughness"].links[0].from_socket
                    links.remove(r_link)
                    links.new(orig_sock, rough_in)
                    nodes.remove(r_node)
                    changed = True

    metal_in = bsdf.inputs.get("Metallic")
    if metal_in and metal_in.is_linked:
        tex_node = _trace_upstream_image(metal_in)
        if tex_node and tex_node.image:
            _set_image_colorspace_non_color(tex_node.image)

    return changed


def _unpack_disk_images() -> int:
    """Unpack glTF-imported images whose files already exist on disk (method='USE_ORIGINAL')
    so Blender's Image > Replace... and Reload actions are enabled instead of greyed out.
    Never touches dirty (user-painted) images or truly embedded-only images."""
    unpacked = 0
    for img in bpy.data.images:
        if img.packed_file is None or getattr(img, "is_dirty", False):
            continue
        fp = getattr(img, "filepath", "") or ""
        if not fp:
            continue
        try:
            absp = bpy.path.abspath(fp)
            if absp and os.path.isfile(absp):
                img.unpack(method="USE_ORIGINAL")
                unpacked += 1
        except Exception:
            pass
    return unpacked


def calibrate_all_materials(flip_directx_g: bool = True, restore_raw_smoothness: bool = True) -> int:
    _unpack_disk_images()
    count = 0
    for mat in bpy.data.materials:
        if calibrate_material(mat, flip_directx_g=flip_directx_g, restore_raw_smoothness=restore_raw_smoothness):
            count += 1
    return count


def apply_wt_lighting_only(
    scene,
    preset: str = "HANGAR",
    vehicle_type: str = "AIRCRAFT",
    flip_directx_g: bool = True,
    restore_raw_smoothness: bool = True,
    add_ground: bool = True,
    add_camera: bool = True,
    sun_elev_override: Optional[float] = None,
    sun_azim_override: Optional[float] = None,
) -> int:
    """Apply ONLY War Thunder Hangar sky lighting, color management, and material calibration."""
    ensure_flip_normal_g_group()
    ensure_raw_smoothness_group()
    ensure_dagor_n_unpack_group()

    azim = sun_azim_override
    if azim is None:
        azim = VEHICLE_SUN_OFFSETS.get(vehicle_type, PRESETS[preset]["sun_azim_deg"]) if preset == "HANGAR" else PRESETS[preset]["sun_azim_deg"]

    setup_world(scene, preset=preset, sun_elev_deg=sun_elev_override, sun_azim_deg=azim)
    setup_color_management(scene, preset=preset)

    has_3d_hangar = bpy.data.collections.get(HANGAR_COLLECTION_NAME) is not None and any(
        c.name == HANGAR_COLLECTION_NAME for c in scene.collection.children
    )
    setup_ground(scene, enabled=(add_ground and not has_3d_hangar))
    if add_camera:
        setup_camera(scene, focal_mm=45.0)
    _sync_viewports_for_hangar()
    return calibrate_all_materials(flip_directx_g=flip_directx_g, restore_raw_smoothness=restore_raw_smoothness)


# --------------------------------------------------------------------------- 2. Vehicle Animation Sliders
_ANIM_STATE = {"root_name": ""}
_ANIM_CACHE: dict[str, list[tuple[str, str, str, float, float]]] = {}  # clip -> [(obj_name, trk, stp, fs, fe)]
_OBJ_CLIPS: dict[str, set[str]] = {}  # obj_name -> {clip_keys}
_OBJ_ROWS: dict[str, list[tuple[str, str, str, float, float]]] = {}  # obj_name -> [(clip_key, trk, stp, fs, fe)]
_SLIDER_RESTORING = False


def _top_ancestor(o):
    while o.parent is not None:
        o = o.parent
    return o


def _find_vehicle_root(context):
    """Find the active/selected vehicle root (ignoring WT_Hangar, cameras, lights, ground)."""
    picked = list(context.selected_objects) or ([context.active_object] if context.active_object else [])
    roots = []
    for o in picked:
        if _is_hangar_or_helper_obj(o):
            continue
        r = _top_ancestor(o)
        if not _is_hangar_or_helper_obj(r) and r.children and all(r is not x for x in roots):
            roots.append(r)
    if len(roots) == 1:
        return roots[0], ""
    if len(roots) > 1:
        return None, f"Select parts of ONE vehicle (found {len(roots)}: {', '.join(r.name for r in roots[:3])})"

    cands = [
        o for o in context.scene.objects
        if o.parent is None and o.children and not _is_hangar_or_helper_obj(o)
    ]
    if len(cands) == 1:
        return cands[0], ""
    if not cands:
        return None, "No animated vehicle hierarchy found. Import a WT .glb with Animation enabled."
    return None, f"Multiple vehicles in scene ({', '.join(c.name for c in cands[:3])}): select one first."


def _is_master_clip(name: str) -> bool:
    low = name.lower()
    return any(w in low for w in SKIP_ANIM_WORDS)


def _orig_part_name(ob) -> str:
    v = ob.get("wt_name")
    if v:
        return str(v)
    m = re.search(r"\[([^\[\]]+)\](?:\.\d+)?\s*$", ob.name)
    return m.group(1) if m else re.sub(r"\.\d{3}$", "", ob.name)


def _fallback_group_for_part(part_name: str) -> str:
    """When a part is ONLY animated inside the combined *_anim clip (no named clip), group it by role."""
    n = re.sub(r"\.\d+$", "", part_name).lower()
    rules = (
        ("airbrake", "airbrakes"),
        ("air_brake", "airbrakes"),
        ("gear", "gear"),
        ("wheel", "gear"),
        ("blister", "blister"),
        ("canopy", "blister"),
        ("flap", "flaps"),
        ("slat", "slats"),
        ("hatch", "bomb_hatch"),
        ("bomb_bay", "bomb_hatch"),
        ("wing", "wing_fold"),
        ("hook", "hook"),
        ("nozzle", "nozzle"),
        ("radiator", "radiator"),
        ("blind", "radiator"),
        ("elevator", "elevator"),
        ("rudder", "rudder"),
        ("aileron", "aileron"),
        ("refuel", "refueling"),
        ("radar", "radar"),
        ("turret", "turret"),
        ("gun", "gun"),
        ("pylon_", "pylon_launchers"),
        ("pbs_pylon", "pylon_launchers"),
    )
    for prefix, grp in rules:
        if prefix in n:
            return grp
    return "other_full_clip"


def _friendly_clip_label(key: str) -> tuple[str, int]:
    low = key.lower()
    if low in _CLIP_LABELS:
        return _CLIP_LABELS[low]
    # Pretty-format unknown clip keys (e.g. "sweep_wing_l" -> "Sweep Wing L")
    pretty = re.sub(r"[_\-]+", " ", key).strip().title()
    return pretty or key, 150


def _get_persisted_anim_root(scene):
    rname = str(scene.get(_ANIM_ROOT_PROP) or _ANIM_STATE.get("root_name") or "")
    if rname:
        ob = scene.objects.get(rname) or bpy.data.objects.get(rname)
        if ob is not None:
            return ob
    return None


def _apply_anim_clip(clip_key: str, scene, refresh: bool = True) -> None:
    vals = {it.name: max(0.0, min(1.0, float(it.value))) for it in scene.wt_anim_clips}
    done = set()
    for obj_name, _, _, _, _ in _ANIM_CACHE.get(clip_key, ()):
        if obj_name in done:
            continue
        done.add(obj_name)
        ob = bpy.data.objects.get(obj_name)
        if ob is None or not ob.animation_data:
            continue
        rows = _OBJ_ROWS.get(obj_name, ())
        obj_clips = _OBJ_CLIPS.get(obj_name, {clip_key})
        if len(obj_clips) > 1:
            best_val = max(vals.get(k, 0.0) for k in obj_clips)
            if clip_key in obj_clips and vals.get(clip_key, 0.0) >= best_val - 1e-6:
                winner = clip_key
            else:
                winner = max(obj_clips, key=lambda k: vals.get(k, 0.0))
        else:
            winner = next(iter(obj_clips))

        for r_clip, tname, sname, fs, fe in rows:
            tr = ob.animation_data.nla_tracks.get(tname)
            if tr is None:
                continue
            v_row = vals.get(r_clip, 0.0)
            st = tr.strips.get(sname)
            if st is not None:
                st.strip_time = fs + v_row * (fe - fs)
            if len(obj_clips) > 1:
                tr.mute = (r_clip != winner)
            else:
                tr.mute = False
        ob.update_tag()
    if refresh:
        try:
            bpy.context.view_layer.update()
            scene.frame_set(scene.frame_current)
        except Exception:
            pass


def _save_slider_values(scene) -> None:
    root = _get_persisted_anim_root(scene)
    if root is not None:
        root[SLIDER_VALUES_KEY] = json.dumps({it.name: round(float(it.value), 4) for it in scene.wt_anim_clips})


def _on_anim_slider_update(self, context) -> None:
    if _SLIDER_RESTORING:
        return
    # Re-scan automatically if the .blend was reopened and in-memory cache is empty
    if not _ANIM_CACHE:
        root = _get_persisted_anim_root(context.scene)
        if root is None:
            root, _ = _find_vehicle_root(context)
        if root is not None:
            scan_vehicle_animations(context.scene, root, keep_existing_ui=True)
    _apply_anim_clip(self.name, context.scene, refresh=True)
    _save_slider_values(context.scene)


def scan_vehicle_animations(scene, root, keep_existing_ui: bool = False) -> tuple[int, str]:
    """Discover all NLA animations under `root`, isolate individual clips, and build 0..1 sliders."""
    global _SLIDER_RESTORING
    _ANIM_CACHE.clear()
    _OBJ_CLIPS.clear()
    _OBJ_ROWS.clear()
    _ANIM_STATE["root_name"] = root.name
    scene[_ANIM_ROOT_PROP] = root.name

    objs = [root] + list(root.children_recursive)
    has_any_nla = False

    for ob in objs:
        ad = ob.animation_data
        if not ad:
            continue
        # If an object has only an active action and no NLA track yet, push it down as a track
        if not ad.nla_tracks and ad.action is not None:
            act = ad.action
            trk = ad.nla_tracks.new()
            trk.name = act.name
            fs = int(round(act.frame_range[0]))
            st = trk.strips.new(act.name, fs, act)
            if hasattr(ad, "action_slot") and ad.action_slot is not None and hasattr(st, "action_slot"):
                try:
                    st.action_slot = ad.action_slot
                except Exception:
                    pass

        if not ad.nla_tracks:
            continue
        has_any_nla = True
        ad.use_nla = True
        try:
            ad.use_tweak_mode = False
        except Exception:
            pass

        has_named = any(not _is_master_clip(t.name) for t in ad.nla_tracks)
        for tr in ad.nla_tracks:
            key = tr.name
            if _is_master_clip(tr.name):
                if has_named:
                    tr.mute = True
                    continue
                key = _fallback_group_for_part(_orig_part_name(ob))
            tr.mute = False
            tr.is_solo = False
            for st in tr.strips:
                st.mute = False
                st.use_animated_time = True
                st.extrapolation = "HOLD"
                st.blend_type = "REPLACE"
                st.influence = 1.0
                fs, fe = float(st.action_frame_start), float(st.action_frame_end)
                if fe <= fs:
                    fe = fs + 1.0
                _ANIM_CACHE.setdefault(key, []).append((ob.name, tr.name, st.name, fs, fe))
                _OBJ_CLIPS.setdefault(ob.name, set()).add(key)
                _OBJ_ROWS.setdefault(ob.name, []).append((key, tr.name, st.name, fs, fe))

        if ad.action is not None:
            ob[STASH_ACTION_KEY] = ad.action.name
            slot = getattr(ad, "action_slot", None)
            slot_ident = getattr(slot, "identifier", None) if slot is not None else None
            if slot_ident:
                ob[STASH_ACTION_SLOT_KEY] = str(slot_ident)
            elif STASH_ACTION_SLOT_KEY in ob:
                del ob[STASH_ACTION_SLOT_KEY]
            ad.action = None

    if not has_any_nla or not _ANIM_CACHE:
        if not keep_existing_ui:
            scene.wt_anim_clips.clear()
        return 0, f"No animation tracks found on '{root.name}'. Export/import GLB with Animations enabled."

    if keep_existing_ui and len(scene.wt_anim_clips) > 0:
        return len(_ANIM_CACHE), f"Rebound {len(_ANIM_CACHE)} animation sliders on {root.name}."

    try:
        saved = json.loads(root.get(SLIDER_VALUES_KEY) or "{}")
    except Exception:
        saved = {}

    ordered = sorted(_ANIM_CACHE.keys(), key=lambda k: (_friendly_clip_label(k)[1], k.lower()))
    scene.wt_anim_clips.clear()
    _SLIDER_RESTORING = True
    try:
        for key in ordered:
            it = scene.wt_anim_clips.add()
            it.name = key
            it.label = _friendly_clip_label(key)[0]
            it.part_count = len({r[0] for r in _ANIM_CACHE[key]})
            it.value = min(1.0, max(0.0, float(saved.get(key, 0.0))))
    finally:
        _SLIDER_RESTORING = False

    # Apply initial/saved poses immediately
    for key in ordered:
        _apply_anim_clip(key, scene, refresh=False)
    try:
        bpy.context.view_layer.update()
        scene.frame_set(scene.frame_current)
    except Exception:
        pass

    return len(ordered), f"Ready: {len(ordered)} animation sliders for {root.name}."


def restore_timeline_playback(scene) -> int:
    """Release slider overrides so Spacebar plays the vehicle's full timeline animation normally."""
    restored = 0
    cand_objs: list = []
    seen_ids: set[int] = set()

    def _add_obj(ob):
        if ob is None or id(ob) in seen_ids or not ob.animation_data:
            return
        seen_ids.add(id(ob))
        cand_objs.append(ob)

    for rows in _ANIM_CACHE.values():
        for obj_name, _, _, _, _ in rows:
            _add_obj(bpy.data.objects.get(obj_name))

    root = _get_persisted_anim_root(scene)
    if root is not None:
        _add_obj(root)
        for ch in root.children_recursive:
            _add_obj(ch)

    # Also catch any scene objects with stashed actions or animated strip_time after reload
    for ob in scene.objects:
        if _is_hangar_or_helper_obj(ob) or not ob.animation_data:
            continue
        if STASH_ACTION_KEY in ob or any(
            st.use_animated_time for tr in ob.animation_data.nla_tracks for st in tr.strips
        ):
            _add_obj(ob)

    for ob in cand_objs:
        ad = ob.animation_data
        for tr in ad.nla_tracks:
            tr.mute = False
            for st in tr.strips:
                st.use_animated_time = False
        stashed = ob.get(STASH_ACTION_KEY)
        stashed_slot = ob.get(STASH_ACTION_SLOT_KEY)
        if stashed and stashed in bpy.data.actions:
            act = bpy.data.actions[stashed]
            ad.action = act
            if stashed_slot and hasattr(ad, "action_slot") and hasattr(act, "slots"):
                slot = act.slots.get(str(stashed_slot))
                if slot is not None:
                    try:
                        ad.action_slot = slot
                    except Exception:
                        pass
            del ob[STASH_ACTION_KEY]
            if STASH_ACTION_SLOT_KEY in ob:
                del ob[STASH_ACTION_SLOT_KEY]
            restored += 1

    _ANIM_CACHE.clear()
    _OBJ_CLIPS.clear()
    _OBJ_ROWS.clear()

    try:
        bpy.context.view_layer.update()
        scene.frame_set(scene.frame_current)
    except Exception:
        pass
    return restored


# --------------------------------------------------------------------------- 3. War Thunder 3D Hangar Extractor & Cache
def _dagor_pos_to_blender(dx: float, dy: float, dz: float) -> tuple[float, float, float]:
    """Convert Dagor world/local coordinates (X right, Y up, Z forward) -> Blender (X right, Y forward, Z up)
    matching glTF's Z-mirror convention used by WT Asset Explorer."""
    return (dx, dz, dy)


def _dagor_rot_to_blender_matrix(m3, tx: float, ty: float, tz: float) -> Matrix:
    """Convert Dagor 3x3 basis + offset (relative to pad) into a 4x4 Blender transform matrix.
    Change of basis P swaps Y and Z: P = [[1,0,0],[0,0,1],[0,1,0]], so M_bl = P @ M_dag @ P."""
    r = [
        [m3[0][0], m3[0][2], m3[0][1]],
        [m3[2][0], m3[2][2], m3[2][1]],
        [m3[1][0], m3[1][2], m3[1][1]],
    ]
    return Matrix((
        (r[0][0], r[0][1], r[0][2], tx),
        (r[1][0], r[1][1], r[1][2], tz),
        (r[2][0], r[2][1], r[2][2], ty),
        (0.0, 0.0, 0.0, 1.0),
    ))


def _parse_level_chunks(data: bytes) -> dict[str, tuple[int, int]]:
    """Index top-level chunks in a Dagor DBLD3x64 level binary."""
    if data[:8] != b"DBLD3x64":
        raise ValueError("Unexpected level header (expected DBLD3x64)")
    hdr_sz = struct.unpack_from("<I", data, 12)[0]
    pos = 16 + hdr_sz
    chunks: dict[str, tuple[int, int]] = {}
    while pos + 8 <= len(data):
        sz = struct.unpack_from("<I", data, pos)[0]
        tag = data[pos + 4 : pos + 8].decode("latin1", "replace").replace("\x00", "")
        if tag not in chunks:
            chunks[tag] = (pos + 8, sz - 4)
        if sz < 4:
            break
        pos += 4 + sz
    return chunks


def _parse_hangar_zone_instances(
    level_bin: Path,
    data: bytes,
    chunks: dict[str, tuple[int, int]],
    pad_pos: tuple[float, float, float],
    radius: float,
    tree_radius: float = 240.0,
):
    """Parse levels/hangar_field_premium.bin RIGz and return [(ri_name, rel_pos_xyz, m3)]
    for every non-clutter RendInst (buildings/props within `radius`, trees/bushes within `tree_radius`)."""
    import util.log as _log
    _log.log = lambda *a, **k: None
    from util.fileread import BinFile
    from util.decompression import CompressedData
    from parse.dbld import DagorBinaryLevelData, get_v482

    if "RIGz" not in chunks:
        raise RuntimeError(f"No RIGz RendInst placement chunk found in {level_bin}")
    r_ofs, r_sz = chunks["RIGz"]
    rigz_payload = data[r_ofs : r_ofs + r_sz]

    prim = CompressedData(BinFile(rigz_payload)).decompress()
    lvl = DagorBinaryLevelData(str(level_bin))
    lvl.processBin("RIGz", BinFile(rigz_payload), 0)
    rl = lvl.riGenLayers[0]
    raw_flags = [struct.unpack_from("<I", prim, pe.ofs + 28)[0] for pe in rl.pregenEnts]

    px, py, pz = pad_pos
    cell_xz_sz = rl.cellSz * rl.grid2world
    max_r = max(radius, tree_radius)
    out = []

    for c in rl.cells:
        if c.riDataRelOfs == 0xFFFFFFFF or c.riDataRelOfs not in rl.riDataRelFiles:
            continue
        cx = c.id % rl.numCellW
        cz = c.id // rl.numCellW
        cx0 = rl.grid2world * cx * rl.cellSz + rl.world0Vxz[0]
        cz0 = rl.grid2world * cz * rl.cellSz + rl.world0Vxz[1]
        if px < cx0 - max_r or px > cx0 + cell_xz_sz + max_r or pz < cz0 - max_r or pz > cz0 + cell_xz_sz + max_r:
            continue

        ri_data = rl.riDataRelFiles[c.riDataRelOfs]
        ri_data.seek(0, 0)
        ht_delta = 0x2000 if c.htDelta == 0 else c.htDelta
        v482 = (ctypes.c_float * 5)()
        get_v482(v482, cell_xz_sz, ht_delta)
        v482 = tuple(v482[:4])

        for sub in range(64):
            idx, nxt = c.entCnt[sub], c.entCnt[sub + 1]
            while idx < nxt:
                ri_idx, ri_cnt = rl.entCnt[idx].raw, rl.entCnt[idx + 1].raw
                idx += 2
                ent = rl.pregenEnts[ri_idx]
                f = raw_flags[ri_idx]
                pos_inst = f & 1
                zero_seeds = (f >> 2) & 1
                extra = 0 if zero_seeds else rl.perInstDataDwords * 4
                skip_name = ent.riName.lower().startswith(_HANGAR_SKIP_PREFIXES)

                if pos_inst == 0:
                    rec_sz = 24 + extra
                    if skip_name:
                        ri_data.seek(ri_cnt * rec_sz, 1)
                        continue
                    for _ in range(ri_cnt):
                        arr = struct.unpack("12h", ri_data.read(rec_sz)[:24])
                        ix = cx0 + arr[3] * v482[0]
                        iy = c.htMin + arr[7] * v482[1]
                        iz = cz0 + arr[11] * v482[2]
                        if math.hypot(ix - px, iz - pz) <= radius:
                            m3 = [[arr[i + j * 4] / 256.0 for i in range(3)] for j in range(3)]
                            out.append((ent.riName, (ix - px, iy - py, iz - pz), m3))
                else:
                    rec_sz = 8 + extra
                    if skip_name:
                        ri_data.seek(ri_cnt * rec_sz, 1)
                        continue
                    for _ in range(ri_cnt):
                        arr = struct.unpack("<4h", ri_data.read(rec_sz)[:8])
                        ix = cx0 + arr[0] * v482[0]
                        iy = c.htMin + arr[1] * v482[1]
                        iz = cz0 + arr[2] * v482[2]
                        if math.hypot(ix - px, iz - pz) <= tree_radius:
                            sc = max(0.35, min(2.0, abs(arr[3]) / 256.0)) if arr[3] != 0 else 1.0
                            # Deterministic yaw rotation from world cell position so forest looks organic
                            ang = ((arr[0] * 73856093 ^ arr[2] * 19349663) & 0xFFFF) * (2.0 * math.pi / 65536.0)
                            ca, sa = math.cos(ang) * sc, math.sin(ang) * sc
                            m3 = [
                                [ca, 0.0, sa],
                                [0.0, sc, 0.0],
                                [-sa, 0.0, ca],
                            ]
                            out.append((ent.riName, (ix - px, iy - py, iz - pz), m3))
    return out


def _index_hangar_grps(wt_dir: Path, needed_ris: set[str]) -> dict[str, object]:
    """Locate RealResEntry for every needed RendInst across patch/ and content/base/res/*.grp."""
    from parse.gameres import GameResourcePack

    remaining = set(needed_ris)
    found: dict[str, object] = {}

    # Priority order: patch hangar GRPs -> base hangar GRPs -> common building/prop GRPs -> all base GRPs
    ordered_grps: list[Path] = []
    seen_paths = set()

    def _add_glob(base: Path, pat: str):
        if not base.is_dir():
            return
        for p in sorted(base.glob(pat)):
            if p not in seen_paths:
                seen_paths.add(p)
                ordered_grps.append(p)

    for sub in ("patch/content/base/res", "content/base/res"):
        d = wt_dir / sub
        for pat in ("*hangar*.grp", "*airfield*.grp", "*buildings*.grp", "*destructible*.grp", "*props*.grp", "*.grp"):
            _add_glob(d, pat)

    for gpath in ordered_grps:
        if not remaining:
            break
        try:
            gp = GameResourcePack(str(gpath))
            for i in range(gp.getRealResEntryCnt()):
                e = gp.getRealResEntry(i)
                nm = e.getName()
                if nm in remaining and e.getClassId() == 0x77F8232F:
                    found[nm] = e
                    remaining.remove(nm)
        except Exception:
            pass
    return found


def _extract_needed_dds_textures(
    wt_dir: Path,
    needed_stems: set[str],
    tex_dir: Path,
    clear_existing: bool = False,
) -> dict[str, Path]:
    """Extract only the required .dds textures from War Thunder's .dxp.bin archives.
    Uses HQ (2K) for hero buildings/terrain/markings and crisp base resolution (512-1024px)
    for distant props/trees/normals to cut GPU VRAM by 6x-8x with zero visual loss."""
    from parse.dds_io import DDSx, DDSxTexturePack2
    from util.fileread import BinFile

    if clear_existing and tex_dir.is_dir():
        for old_f in tex_dir.glob("*.dds"):
            try:
                old_f.unlink()
            except Exception:
                pass
    tex_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {}
    remaining_hq: set[str] = set()
    remaining_base: set[str] = set()

    for s in needed_stems:
        clean = s.strip().replace("\\", "/").split("/")[-1].split("*")[0]
        if clean.lower().endswith(".dds"):
            clean = clean[:-4]
        if not clean:
            continue
        low = clean.lower()
        dst = tex_dir / f"{low}.dds"
        if dst.is_file():
            result[low] = dst
        elif low.startswith(_HANGAR_HQ_TEX_PREFIXES) and not low.endswith("_n"):
            remaining_hq.add(low)
        else:
            remaining_base.add(low)

    if not remaining_hq and not remaining_base:
        return result

    def _collect_dxps(dirs: list[Path]) -> list[Path]:
        cands: list[Path] = []
        seen = set()

        def _add(base: Path, pat: str):
            if not base.is_dir():
                return
            for p in sorted(base.glob(pat)):
                if p not in seen:
                    seen.add(p)
                    cands.append(p)

        for d in dirs:
            for pat in ("*hangar*.dxp.bin", "*airfield*.dxp.bin", "*buildings*.dxp.bin", "*destructible*.dxp.bin", "*props*.dxp.bin", "*trees*.dxp.bin", "*vegetation*.dxp.bin"):
                _add(d, pat)
        for d in dirs:
            _add(d, "*.dxp.bin")
        return cands

    hq_dirs = [
        wt_dir / "patch" / "content.hq" / "hq_tex" / "res",
        wt_dir / "content.hq" / "hq_tex" / "res",
    ]
    base_dirs = [
        wt_dir / "patch" / "content" / "base" / "res",
        wt_dir / "content" / "base" / "res",
    ]

    def _scan_packs(dxps: list[Path], targets: set[str], allow_hq_suffix: bool):
        for dxp_path in dxps:
            if not targets:
                break
            try:
                entries = DDSxTexturePack2.peekEntries(str(dxp_path))
            except Exception:
                continue
            for raw_name, data_ofs, hdr_bytes in entries:
                clean = raw_name.split("*")[0].split("?")[0]
                if clean.lower().endswith(".dds"):
                    clean = clean[:-4]
                low = clean.lower()
                if allow_hq_suffix and low.endswith("$hq"):
                    low = low[:-3]
                if low not in targets:
                    continue
                try:
                    hdr = DDSx.Header(BinFile(hdr_bytes))
                    ddsx = DDSx(str(dxp_path), low, hdr.memSz, data_ofs, hdr)
                    dds_bytes = ddsx.getDDS()
                    if dds_bytes and len(dds_bytes) > 128 and dds_bytes[:4] == b"DDS ":
                        dst = tex_dir / f"{low}.dds"
                        dst.write_bytes(dds_bytes)
                        result[low] = dst
                        targets.remove(low)
                except Exception:
                    pass

    # Pass 1: hero/terrain/marking textures from HQ packs first (fallback to base)
    if remaining_hq:
        _scan_packs(_collect_dxps(hq_dirs), remaining_hq, allow_hq_suffix=True)
    # Pass 2: all base textures + any remaining HQ fallbacks from base packs
    remaining_all = remaining_base | remaining_hq
    if remaining_all:
        _scan_packs(_collect_dxps(base_dirs), remaining_all, allow_hq_suffix=False)
    # Pass 3: any texture that ONLY exists inside HQ packs
    if remaining_all:
        _scan_packs(_collect_dxps(hq_dirs), remaining_all, allow_hq_suffix=True)
    return result


def _load_hangar_image(tex_path: Path):
    """Load a cached .dds image into Blender; return None if Blender cannot decode its DDS variant."""
    try:
        img = bpy.data.images.load(str(tex_path), check_existing=True)
        if img is not None and img.size[0] > 0 and img.size[1] > 0:
            return img
    except Exception:
        pass
    return None


def _clean_tex_stem(raw) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    s = raw.strip().replace("\\", "/").split("/")[-1].split("*")[0]
    if s.lower().endswith(".dds"):
        s = s[:-4]
    return s


def _build_hangar_material(mat_data, tex_paths: dict[str, Path], mat_cache: dict):
    raw_name = mat_data.getName() if hasattr(mat_data, "getName") else getattr(mat_data, "name", "Mat")
    cls_name = str(getattr(mat_data, "cls", "") or "").lower()
    params = mat_data.getParams() if hasattr(mat_data, "getParams") else {}
    slots = mat_data.getTextureSlots() if hasattr(mat_data, "getTextureSlots") else []

    diff_raw = getattr(mat_data, "diffuse", None) or (slots[0] if len(slots) > 0 else None)
    alpha_raw = slots[1] if len(slots) > 1 else None
    norm_raw = getattr(mat_data, "normal", None) or (slots[2] if len(slots) > 2 else None)
    diff_stem = _clean_tex_stem(diff_raw)
    alpha_stem = _clean_tex_stem(alpha_raw)
    norm_stem = _clean_tex_stem(norm_raw)
    # Tree foliage & atest shaders store a separate binary cutout mask (*_tex_a) in slot 1
    use_slot1_alpha = bool(
        alpha_stem
        and ("tree_colored" in cls_name or alpha_stem.lower().endswith("_a"))
        and alpha_stem.lower() in tex_paths
    )

    tile_u = 1.0
    tile_v = 1.0
    if hasattr(mat_data, "detail1IsDiffuse") and mat_data.detail1IsDiffuse():
        try:
            tile_u = float(params.get("detail1_tile_u", 1.0) or 1.0)
            tile_v = float(params.get("detail1_tile_v", 1.0) or 1.0)
        except Exception:
            tile_u, tile_v = 1.0, 1.0

    cache_key = (
        raw_name,
        cls_name,
        diff_stem.lower(),
        alpha_stem.lower() if use_slot1_alpha else "",
        norm_stem.lower(),
        str(params.get("atest", "")),
        round(tile_u, 3),
        round(tile_v, 3),
    )
    if cache_key in mat_cache:
        return mat_cache[cache_key]

    mname = f"WTH_{raw_name}"
    mat = bpy.data.materials.new(mname)
    mat["wt_hangar_mat"] = True
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (560, 0)

    # Dagor deferred G-buffer decals (oil stains / wall leaks) and far-LOD tree billboard impostors
    # have no standalone diffuse alpha; make them transparent so real walls/floors/foliage show cleanly.
    if (
        "deferred_modulate2x_decal" in cls_name
        or "deferred_decal" in cls_name
        or "baked_impostor" in cls_name
    ):
        tr = nodes.new("ShaderNodeBsdfTransparent")
        tr.location = (220, 0)
        links.new(tr.outputs["BSDF"], out.inputs["Surface"])
        mat_cache[cache_key] = mat
        return mat

    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (200, 0)
    bsdf.inputs["Roughness"].default_value = 0.78
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.5
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    # Optional UV tiling for layered RendInst shaders (detail1_tile_u / v)
    uv_sock = None
    if abs(tile_u - 1.0) > 1e-3 or abs(tile_v - 1.0) > 1e-3:
        tc = nodes.new("ShaderNodeTexCoord")
        tc.location = (-900, 40)
        mp = nodes.new("ShaderNodeMapping")
        mp.location = (-700, 40)
        mp.inputs["Scale"].default_value = (tile_u, tile_v, 1.0)
        links.new(tc.outputs["UV"], mp.inputs["Vector"])
        uv_sock = mp.outputs["Vector"]

    has_atest = (
        ("atest" in params and str(params.get("atest", "")).strip() not in ("", "0"))
        or "atest" in cls_name
        or "alpha_test" in cls_name
    )
    is_alpha_blend = any(k in cls_name for k in ("alpha_blend", "blend_diffuse_decal", "transparent"))
    is_glass = ("glass" in cls_name) or (raw_name.lower() == "glass") or ("_glass" in raw_name.lower())

    if diff_stem and diff_stem.lower() in tex_paths:
        img = _load_hangar_image(tex_paths[diff_stem.lower()])
        if img is not None:
            tex = nodes.new("ShaderNodeTexImage")
            tex.image = img
            tex.location = (-380, 200)
            if uv_sock is not None:
                links.new(uv_sock, tex.inputs["Vector"])
            if "tree_colored" in cls_name:
                # Dagor rendinst_tree_colored brightens/tints foliage and uses backlit translucency
                hsv = nodes.new("ShaderNodeHueSaturation")
                hsv.inputs["Saturation"].default_value = 1.15
                hsv.inputs["Value"].default_value = 1.45
                hsv.location = (-100, 200)
                links.new(tex.outputs["Color"], hsv.inputs["Color"])
                links.new(hsv.outputs["Color"], bsdf.inputs["Base Color"])
                bsdf.inputs["Roughness"].default_value = 0.72
                if "Subsurface Weight" in bsdf.inputs:
                    bsdf.inputs["Subsurface Weight"].default_value = 0.20
                if not use_slot1_alpha:
                    links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])
            else:
                links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
                if (has_atest or is_alpha_blend or is_glass) and not use_slot1_alpha:
                    links.new(tex.outputs["Alpha"], bsdf.inputs["Alpha"])

    # Separate *_tex_a leaf/needle cutout mask (slot 1): hard binary cutout (razor-sharp & fast!)
    if use_slot1_alpha:
        img_a = _load_hangar_image(tex_paths[alpha_stem.lower()])
        if img_a is not None:
            _set_image_colorspace_non_color(img_a)
            tex_a = nodes.new("ShaderNodeTexImage")
            tex_a.image = img_a
            tex_a.location = (-440, 20)
            if uv_sock is not None:
                links.new(uv_sock, tex_a.inputs["Vector"])
            gt = nodes.new("ShaderNodeMath")
            gt.operation = "GREATER_THAN"
            gt.inputs[1].default_value = 0.45
            gt.location = (-140, 20)
            links.new(tex_a.outputs["Color"], gt.inputs[0])
            links.new(gt.outputs["Value"], bsdf.inputs["Alpha"])
            if hasattr(mat, "surface_render_method"):
                mat.surface_render_method = "DITHERED"

    if is_glass:
        bsdf.inputs["Roughness"].default_value = 0.08
        if "IOR" in bsdf.inputs:
            bsdf.inputs["IOR"].default_value = 1.52
        if "Transmission Weight" in bsdf.inputs:
            bsdf.inputs["Transmission Weight"].default_value = 0.55
        if not bsdf.inputs["Alpha"].is_linked:
            bsdf.inputs["Alpha"].default_value = 0.30

    if norm_stem and norm_stem.lower() in tex_paths:
        img_n = _load_hangar_image(tex_paths[norm_stem.lower()])
        if img_n is not None:
            _set_image_colorspace_non_color(img_n)
            tex_n = nodes.new("ShaderNodeTexImage")
            tex_n.image = img_n
            tex_n.location = (-520, -140)
            if uv_sock is not None:
                links.new(uv_sock, tex_n.inputs["Vector"])

            unpack = nodes.new("ShaderNodeGroup")
            unpack.node_tree = ensure_dagor_n_unpack_group()
            unpack.location = (-220, -140)

            nmap = nodes.new("ShaderNodeNormalMap")
            nmap.location = (-20, -240)

            links.new(tex_n.outputs["Color"], unpack.inputs["Color"])
            links.new(tex_n.outputs["Alpha"], unpack.inputs["Alpha"])
            if not is_glass:
                links.new(unpack.outputs["Roughness"], bsdf.inputs["Roughness"])
                links.new(unpack.outputs["Metallic"], bsdf.inputs["Metallic"])
            links.new(unpack.outputs["Normal Color"], nmap.inputs["Color"])
            links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    # Emissive hangar ceiling/floor lamps
    if any(k in raw_name.lower() for k in ("_on", "lamp_glass", "light_on", "emissive")) or "emissive" in cls_name:
        if "Emission Strength" in bsdf.inputs:
            bsdf.inputs["Emission Strength"].default_value = 4.0
        if "Emission Color" in bsdf.inputs:
            bsdf.inputs["Emission Color"].default_value = (1.0, 0.96, 0.88, 1.0)

    mat_cache[cache_key] = mat
    return mat


def _parse_lmap_for_zone(
    data: bytes,
    chunks: dict[str, tuple[int, int]],
    pad_pos: tuple[float, float, float],
    decal_radius: float = 210.0,
):
    """Parse lmap (LandMesh) from hangar_field_premium.bin: returns full-map terrain cells +
    nearby ground decals (concrete apron, asphalt, puddles, yellow airfield markings) and required texture stems."""
    if "lmap" not in chunks:
        return None
    import util.log as _log
    _log.log = lambda *a, **k: None
    from util.fileread import BinFile, readInt
    from util.decompression import CompressedData
    from parse.mesh import MatVData
    from parse.dbld import DagorBinaryLevelData

    ofs, sz = chunks["lmap"]
    f = BinFile(data[ofs : ofs + sz])
    readInt(f)  # magic
    readInt(f)  # version
    f.read(8)   # gridCellSize, landCellSize
    map_w, map_h = readInt(f), readInt(f)
    f.read(8)   # origin
    readInt(f)  # hasTileData
    f.read(16)  # meshOfs, detOfs, tileOfs, rtOfs
    cell_cnt = map_w * map_h

    tex_cnt, mat_cnt, vd_cnt, mvd_hdr_sz = readInt(f), readInt(f), readInt(f), readInt(f)
    tex_map_sz, tex_idx_ofs, t_cnt2 = readInt(f), readInt(f), readInt(f)
    f.seek(8, 1)
    name_map_data = f.read(tex_idx_ofs - 0x10)
    prev = readInt(f) - 0x10
    name_map = []
    for i in range(t_cnt2):
        nxt = -1 if (i + 1 == t_cnt2) else (readInt(f) - 0x10)
        name_map.append(name_map_data[prev:nxt].decode("utf-8", "replace").rstrip("\x00"))
        prev = nxt

    mvd_bin = CompressedData(f).decompressToBin()
    mvd = MatVData(mvd_bin, "lmap.lmesh", tex_cnt, mat_cnt)
    mvd.computeData()

    sm_block = f.readBlock(readInt(f))
    cells = [
        DagorBinaryLevelData.LandMeshManager.LandMesh.CellData(sm_block.readBlock(readInt(sm_block)))
        for _ in range(cell_cnt)
    ]
    cb_block = sm_block.readBlock(readInt(sm_block))
    cell_bounds = [
        (struct.unpack("<fff", cb_block.read(12)), struct.unpack("<fff", cb_block.read(12)))
        for _ in range(cell_cnt)
    ]
    all_ymin = min(b[0][1] for b in cell_bounds)
    all_ymax = max(b[1][1] for b in cell_bounds)
    mats = mvd.getMaterials()

    # Collect required decal texture stems from cells within decal_radius of pad_pos
    px, py, pz = pad_pos
    needed_tex = {
        "hangar_field_premium_main_tex_d",
        "hangar_field_premium_detailed_tex_d",
        "hangar_field_premium_lawn_tile_tex_d",
        "mountain_large_a_tex_d",
        "mountain_large_a_tex_n",
    }
    decal_cells = []
    for ci, (b0, b1) in enumerate(cell_bounds):
        if b0[0] - decal_radius <= px <= b1[0] + decal_radius and b0[2] - decal_radius <= pz <= b1[2] + decal_radius:
            decal_cells.append(ci)
            for ei, el in enumerate(cells[ci].decal[1].elems):
                if 0 <= el.mat < len(mats):
                    m = mats[el.mat]
                    for attr in (m.diffuse, m.normal):
                        if attr is not None and str(attr).isdigit():
                            ti = int(attr)
                            if 0 <= ti < len(name_map):
                                st = _clean_tex_stem(name_map[ti])
                                if st:
                                    needed_tex.add(st)

    return {
        "mvd": mvd,
        "mvd_bin": mvd_bin,
        "mats": mats,
        "name_map": name_map,
        "cells": cells,
        "cell_bounds": cell_bounds,
        "all_ymin": all_ymin,
        "all_ymax": all_ymax,
        "decal_cells": decal_cells,
        "needed_tex": needed_tex,
    }


def _build_terrain_material(tex_paths: dict[str, Path]) -> bpy.types.Material:
    """Build dual-map War Thunder terrain material blending 2K HQ detailed apron/roads
    ([-1024..+1024]) seamlessly into the 8 km valley aerial colormap ([-4096..+4096])."""
    mat = bpy.data.materials.new("WTH_Terrain_Mat")
    mat["wt_hangar_mat"] = True
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (860, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (540, 0)
    bsdf.inputs["Base Color"].default_value = (0.15, 0.17, 0.11, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.90
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.28
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    uv_main = nodes.new("ShaderNodeUVMap")
    uv_main.uv_map = "UVMap_Main"
    uv_main.location = (-860, 260)

    uv_det = nodes.new("ShaderNodeUVMap")
    uv_det.uv_map = "UVMap_Detail"
    uv_det.location = (-860, -60)

    main_p = tex_paths.get("hangar_field_premium_main_tex_d")
    det_p = tex_paths.get("hangar_field_premium_detailed_tex_d")

    tex_main = None
    if main_p and main_p.is_file():
        img = _load_hangar_image(main_p)
        if img is not None:
            tex_main = nodes.new("ShaderNodeTexImage")
            tex_main.image = img
            tex_main.extension = "EXTEND"
            tex_main.location = (-500, 280)
            links.new(uv_main.outputs["UV"], tex_main.inputs["Vector"])

    tex_det = None
    if det_p and det_p.is_file():
        img = _load_hangar_image(det_p)
        if img is not None:
            tex_det = nodes.new("ShaderNodeTexImage")
            tex_det.image = img
            tex_det.extension = "EXTEND"
            tex_det.location = (-500, -40)
            links.new(uv_det.outputs["UV"], tex_det.inputs["Vector"])

    # Compute smooth mask: 1.0 inside UVMap_Detail [0.03..0.97], 0.0 outside [0..1]
    if tex_main is not None and tex_det is not None:
        sep = nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (-580, -340)
        links.new(uv_det.outputs["UV"], sep.inputs["Vector"])

        def _axis_mask(sock, y_ofs):
            sub = nodes.new("ShaderNodeMath")
            sub.operation = "SUBTRACT"
            sub.inputs[1].default_value = 0.5
            sub.location = (-360, y_ofs)
            links.new(sock, sub.inputs[0])
            ab = nodes.new("ShaderNodeMath")
            ab.operation = "ABSOLUTE"
            ab.location = (-180, y_ofs)
            links.new(sub.outputs["Value"], ab.inputs[0])
            mr = nodes.new("ShaderNodeMapRange")
            mr.interpolation_type = "SMOOTHSTEP"
            mr.inputs["From Min"].default_value = 0.44
            mr.inputs["From Max"].default_value = 0.495
            mr.inputs["To Min"].default_value = 1.0
            mr.inputs["To Max"].default_value = 0.0
            mr.location = (0, y_ofs)
            links.new(ab.outputs["Value"], mr.inputs["Value"])
            return mr.outputs["Result"]

        mx = _axis_mask(sep.outputs["X"], -320)
        my = _axis_mask(sep.outputs["Y"], -520)
        mul = nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.location = (180, -400)
        links.new(mx, mul.inputs[0])
        links.new(my, mul.inputs[1])

        mix = nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.location = (240, 140)
        m_fac, m_a, m_b, m_res = _mix_rgba_sockets(mix)
        links.new(mul.outputs["Value"], m_fac)
        links.new(tex_main.outputs["Color"], m_a)
        links.new(tex_det.outputs["Color"], m_b)
        links.new(m_res, bsdf.inputs["Base Color"])
    elif tex_det is not None:
        links.new(tex_det.outputs["Color"], bsdf.inputs["Base Color"])
    elif tex_main is not None:
        links.new(tex_main.outputs["Color"], bsdf.inputs["Base Color"])

    # Subtle world-space ground micro-grain bump so close-up terrain isn't flat
    tc = nodes.new("ShaderNodeTexCoord")
    tc.location = (-260, -680)
    n_gr = nodes.new("ShaderNodeTexNoise")
    n_gr.inputs["Scale"].default_value = 3.5
    n_gr.inputs["Detail"].default_value = 6.0
    n_gr.inputs["Roughness"].default_value = 0.72
    n_gr.location = (-40, -680)
    links.new(tc.outputs["Object"], n_gr.inputs["Vector"])
    bmp = nodes.new("ShaderNodeBump")
    bmp.inputs["Strength"].default_value = 0.18
    bmp.inputs["Distance"].default_value = 0.02
    bmp.location = (240, -640)
    links.new(n_gr.outputs["Fac"], bmp.inputs["Height"])
    links.new(bmp.outputs["Normal"], bsdf.inputs["Normal"])

    return mat


def _build_hangar_terrain_and_decals(
    lmap_info: dict,
    pad_pos: tuple[float, float, float],
    pad_rot: Matrix,
    zone_id: str,
    tex_paths: dict[str, Path],
    coll,
) -> int:
    """Build the real 8 km War Thunder terrain mesh, flat high-res airfield/tank pad apron,
    bay water surface, and real lmap ground decals (concrete, asphalt, oil, yellow markings)."""
    if not lmap_info:
        return 0

    mvd = lmap_info["mvd"]
    mvd_bin = lmap_info["mvd_bin"]
    mats = lmap_info["mats"]
    name_map = lmap_info["name_map"]
    cells = lmap_info["cells"]
    cell_bounds = lmap_info["cell_bounds"]
    all_ymin = lmap_info["all_ymin"]
    all_ymax = lmap_info["all_ymax"]
    y_span = all_ymax - all_ymin
    px, py, pz = pad_pos
    created = 0

    # --- 1. Full 8 km x 8 km 3D Terrain Mesh (lmap land0) ---
    t_verts = []
    t_tris = []
    t_uv_main = []
    t_uv_det = []
    gv_cache = {}
    is_tank_indoor = (zone_id == "TANK_PREMIUM")
    flat_r = 28.0 if is_tank_indoor else 135.0
    blend_r = 90.0 if is_tank_indoor else 260.0
    pad_z_sink = -0.35 if is_tank_indoor else -0.025

    for ci, (b0, b1) in enumerate(cell_bounds):
        # Distance-based terrain LOD: full land0 within 1.6 km, half-density land1 beyond,
        # skip flat submerged ocean-edge cells past 3.6 km (already covered by WTH_Water_Bay)
        ccx = 0.5 * (b0[0] + b1[0])
        ccz = 0.5 * (b0[2] + b1[2])
        cdist = math.hypot(ccx - px, ccz - pz)
        if cdist > 3600.0 and b1[1] < 2.0:
            continue
        elems = cells[ci].land[0][1].elems if cdist <= 1600.0 else (cells[ci].land[1][1].elems or cells[ci].land[0][1].elems)
        if not elems:
            continue
        for el in elems:
            vi = el.vData
            if vi not in gv_cache:
                gv = mvd.getGlobalVertexData(vi)
                vofs = mvd.getVertexDataOffset(vi)
                gv_cache[vi] = (vofs, vofs + gv.getVertexBlockSz())
            vofs, iofs = gv_cache[vi]

            mvd_bin.seek(vofs + el.startV * 8, 0)
            raw_v = mvd_bin.read(el.numV * 8)
            mvd_bin.seek(iofs + el.startI * 2, 0)
            idxs = struct.unpack(f"<{el.numFace * 3}H", mvd_bin.read(el.numFace * 3 * 2))

            base = len(t_verts)
            for k in range(el.numV):
                ix, iy, iz, _ = struct.unpack_from("<4h", raw_v, k * 8)
                wx = b0[0] + (ix + 32767.0) / 65534.0 * 512.0
                wy = all_ymin + (iy + 32767.0) / 65534.0 * y_span
                wz = b0[2] + (iz + 32767.0) / 65534.0 * 512.0
                rx, ry, rz = wx - px, wy - py, wz - pz
                dist = math.hypot(rx, rz)
                if dist < blend_r:
                    if dist <= flat_r:
                        ry = pad_z_sink
                    else:
                        t = (dist - flat_r) / (blend_r - flat_r)
                        s = t * t * (3.0 - 2.0 * t)
                        ry = pad_z_sink * (1.0 - s) + ry * s
                p_bl = pad_rot @ Vector((rx, rz, ry))
                t_verts.append((p_bl.x, p_bl.y, p_bl.z))
                t_uv_main.append(((wx + 4096.0) / 8192.0, (wz + 4096.0) / 8192.0))
                t_uv_det.append(((wx + 1024.0) / 2048.0, (wz + 1024.0) / 2048.0))

            sv = el.startV
            for ti in range(0, len(idxs), 3):
                a, b, c = idxs[ti] - sv, idxs[ti + 1] - sv, idxs[ti + 2] - sv
                if 0 <= a < el.numV and 0 <= b < el.numV and 0 <= c < el.numV and a != b and b != c and a != c:
                    t_tris.append((base + a, base + c, base + b))

    terrain_mat = _build_terrain_material(tex_paths)
    if t_verts and t_tris:
        tmesh = bpy.data.meshes.new("WTH_Terrain_Mesh")
        tmesh.from_pydata(t_verts, [], t_tris)
        tmesh.materials.append(terrain_mat)

        loop_v = np.empty(len(tmesh.loops), dtype=np.int64)
        tmesh.loops.foreach_get("vertex_index", loop_v)
        for uv_name, uv_src in (("UVMap_Main", t_uv_main), ("UVMap_Detail", t_uv_det)):
            uv_arr = np.asarray(uv_src, dtype=np.float32)
            uvl = tmesh.uv_layers.new(name=uv_name)
            uvl.data.foreach_set("uv", uv_arr[loop_v].ravel())

        tmesh.polygons.foreach_set("use_smooth", [True] * len(tmesh.polygons))
        tmesh.update()
        tob = bpy.data.objects.new("WTH_Terrain", tmesh)
        tob["wt_hangar_prop"] = True
        coll.objects.link(tob)
        created += 1

    # --- 2. Crisp Flat Apron Ground Mesh right under non-pit pads (pixel-exact HQ detailed_tex_d) ---
    if not is_tank_indoor:
        pad_half = 135.0
        n_seg = 16
        step = (pad_half * 2.0) / n_seg
        p_verts = []
        p_uv_m = []
        p_uv_d = []
        for gy in range(n_seg + 1):
            for gx in range(n_seg + 1):
                rx = -pad_half + gx * step
                rz = -pad_half + gy * step
                wx, wz = px + rx, pz + rz
                p_bl = pad_rot @ Vector((rx, rz, -0.014))
                p_verts.append((p_bl.x, p_bl.y, p_bl.z))
                p_uv_m.append(((wx + 4096.0) / 8192.0, (wz + 4096.0) / 8192.0))
                p_uv_d.append(((wx + 1024.0) / 2048.0, (wz + 1024.0) / 2048.0))
        p_quads = []
        stride_g = n_seg + 1
        for gy in range(n_seg):
            for gx in range(n_seg):
                i0 = gy * stride_g + gx
                p_quads.append((i0, i0 + 1, i0 + stride_g + 1, i0 + stride_g))
        pmesh = bpy.data.meshes.new("WTH_Terrain_Pad_Mesh")
        pmesh.from_pydata(p_verts, [], p_quads)
        pmesh.materials.append(terrain_mat)
        lv = np.empty(len(pmesh.loops), dtype=np.int64)
        pmesh.loops.foreach_get("vertex_index", lv)
        for uv_name, uv_src in (("UVMap_Main", p_uv_m), ("UVMap_Detail", p_uv_d)):
            ua = np.asarray(uv_src, dtype=np.float32)
            uvl = pmesh.uv_layers.new(name=uv_name)
            uvl.data.foreach_set("uv", ua[lv].ravel())
        pmesh.update()
        pob = bpy.data.objects.new("WTH_Terrain_Pad", pmesh)
        pob["wt_hangar_prop"] = True
        coll.objects.link(pob)
        created += 1

    # --- 3. Real War Thunder Ground Decals (concrete apron, asphalt, puddles, yellow runway markings) ---
    decal_r = 210.0
    decal_mats_cache: dict[str, bpy.types.Material] = {}
    gv4 = mvd.getGlobalVertexData(4) if mvd.getVDCount() > 4 else None
    if gv4 is not None:
        vofs4 = mvd.getVertexDataOffset(4)
        iofs4 = vofs4 + gv4.getVertexBlockSz()
        d_verts = []
        d_tris = []
        d_uvs = []
        d_face_mats = []
        d_mat_slots = []
        d_mat_slot_idx: dict[str, int] = {}

        def _decal_z_bias(tname: str) -> float:
            low = tname.lower()
            if "marking" in low or "paint" in low:
                return 0.011
            if "puddle" in low or "oil" in low or "track" in low:
                return 0.007
            if "asphalt" in low or "dirt" in low or "soil" in low:
                return 0.004
            return 0.001

        def _get_decal_mat(diff_stem: str, norm_stem: str) -> bpy.types.Material:
            key = f"{diff_stem.lower()}|{norm_stem.lower()}"
            if key in decal_mats_cache:
                return decal_mats_cache[key]
            dm = bpy.data.materials.new(f"WTH_Decal_{diff_stem[:40]}")
            dm["wt_hangar_mat"] = True
            dm.use_nodes = True
            nt = dm.node_tree
            nodes, links = nt.nodes, nt.links
            nodes.clear()
            out = nodes.new("ShaderNodeOutputMaterial")
            out.location = (520, 0)

            dp = tex_paths.get(diff_stem.lower())
            img = _load_hangar_image(dp) if (dp and dp.is_file()) else None
            if img is None:
                tr = nodes.new("ShaderNodeBsdfTransparent")
                tr.location = (180, 0)
                links.new(tr.outputs["BSDF"], out.inputs["Surface"])
                decal_mats_cache[key] = dm
                return dm

            bsdf = nodes.new("ShaderNodeBsdfPrincipled")
            bsdf.location = (180, 0)
            low = diff_stem.lower()
            bsdf.inputs["Roughness"].default_value = 0.14 if ("puddle" in low or "oil" in low) else 0.84
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.65 if "puddle" in low else 0.42
            links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

            tx = nodes.new("ShaderNodeTexImage")
            tx.image = img
            tx.location = (-360, 180)
            links.new(tx.outputs["Color"], bsdf.inputs["Base Color"])
            links.new(tx.outputs["Alpha"], bsdf.inputs["Alpha"])

            decal_mats_cache[key] = dm
            return dm

        for ci in lmap_info["decal_cells"]:
            b0, b1 = cell_bounds[ci]
            for ei, el in enumerate(cells[ci].decal[1].elems):
                if el.vData != 4 or el.numV == 0 or el.numFace == 0:
                    continue
                diff_stem, norm_stem = "", ""
                if 0 <= el.mat < len(mats):
                    m = mats[el.mat]
                    if m.diffuse is not None and str(m.diffuse).isdigit():
                        ti = int(m.diffuse)
                        if 0 <= ti < len(name_map):
                            diff_stem = _clean_tex_stem(name_map[ti])
                    if m.normal is not None and str(m.normal).isdigit():
                        ti = int(m.normal)
                        if 0 <= ti < len(name_map):
                            norm_stem = _clean_tex_stem(name_map[ti])
                if not diff_stem or diff_stem.lower() not in tex_paths:
                    continue
                low_stem = diff_stem.lower()
                # Skip embankment erosion / cliff / shoreline splines that belong on steep hillsides
                if any(k in low_stem for k in ("errosion", "erosion", "shoreline", "cliff")):
                    continue

                mvd_bin.seek(vofs4 + el.startV * 16, 0)
                raw_v = mvd_bin.read(el.numV * 16)
                pts_raw = []
                min_d = 1e9
                avg_ry = 0.0
                for k in range(el.numV):
                    ix, iy, iz, _, u, v = struct.unpack_from("<4h2f", raw_v, k * 16)
                    wx = b0[0] + (ix + 32767.0) / 65534.0 * 512.0
                    wy = all_ymin + (iy + 32767.0) / 65534.0 * y_span
                    wz = b0[2] + (iz + 32767.0) / 65534.0 * 512.0
                    rx, ry, rz = wx - px, wy - py, wz - pz
                    d = math.hypot(rx, rz)
                    if d < min_d:
                        min_d = d
                    avg_ry += ry
                    pts_raw.append((rx, ry, rz, u, v, d))
                avg_ry /= max(1, len(pts_raw))
                if min_d > decal_r:
                    continue
                # Skip decals inside indoor hangar floors (aircraft_zone_building_a & hangar_floor have their own floors)
                if (is_tank_indoor and min_d < 24.0) or (zone_id == "AIRCRAFT_PREMIUM" and min_d < 38.0):
                    continue
                # Skip elevated hillside decals whose average height is well above the flat apron pad
                if not is_tank_indoor and min_d < 90.0 and abs(avg_ry) > 1.5:
                    continue

                # Skip unloadable decal textures cleanly so they don't add wasted transparent bounces
                dp_check = tex_paths.get(low_stem)
                if dp_check is None or _load_hangar_image(dp_check) is None:
                    continue

                z_bias = _decal_z_bias(diff_stem) + (ei % 32) * 0.00012
                if diff_stem.lower() not in d_mat_slot_idx:
                    d_mat_slot_idx[diff_stem.lower()] = len(d_mat_slots)
                    d_mat_slots.append(_get_decal_mat(diff_stem, norm_stem))
                slot_i = d_mat_slot_idx[diff_stem.lower()]

                mvd_bin.seek(iofs4 + el.startI * 2, 0)
                idxs = struct.unpack(f"<{el.numFace * 3}H", mvd_bin.read(el.numFace * 3 * 2))

                base = len(d_verts)
                for rx, ry, rz, u, v, d in pts_raw:
                    # On the flat apron pad, project pad-level height-decals cleanly onto pad surface
                    if d < 138.0 and not is_tank_indoor and abs(ry) <= 1.5:
                        ry_use = -0.011 + z_bias
                    else:
                        ry_use = ry + z_bias
                    p_bl = pad_rot @ Vector((rx, rz, ry_use))
                    d_verts.append((p_bl.x, p_bl.y, p_bl.z))
                    d_uvs.append((u, 1.0 - v))

                sv = el.startV
                for ti in range(0, len(idxs), 3):
                    a, b, c = idxs[ti] - sv, idxs[ti + 1] - sv, idxs[ti + 2] - sv
                    if 0 <= a < el.numV and 0 <= b < el.numV and 0 <= c < el.numV and a != b and b != c and a != c:
                        d_tris.append((base + a, base + c, base + b))
                        d_face_mats.append(slot_i)

        if d_verts and d_tris:
            dmesh = bpy.data.meshes.new("WTH_Ground_Decals_Mesh")
            dmesh.from_pydata(d_verts, [], d_tris)
            for dm in d_mat_slots:
                dmesh.materials.append(dm)
            dmesh.polygons.foreach_set("material_index", d_face_mats)
            uv_arr = np.asarray(d_uvs, dtype=np.float32)
            lv = np.empty(len(dmesh.loops), dtype=np.int64)
            dmesh.loops.foreach_get("vertex_index", lv)
            uvl = dmesh.uv_layers.new(name="UVMap")
            uvl.data.foreach_set("uv", uv_arr[lv].ravel())
            dmesh.update()
            dob = bpy.data.objects.new("WTH_Ground_Decals", dmesh)
            dob["wt_hangar_prop"] = True
            coll.objects.link(dob)
            created += 1

    # --- 4. Distant Bay / Sea Water Plane at sea level (Y = 0.0 -> Z = -py) ---
    w_half = 5500.0
    wz_sea = -py
    wmesh = bpy.data.meshes.new("WTH_Water_Bay_Mesh")
    wmesh.from_pydata(
        [(-w_half, -w_half, wz_sea), (w_half, -w_half, wz_sea), (w_half, w_half, wz_sea), (-w_half, w_half, wz_sea)],
        [],
        [(0, 1, 2, 3)],
    )
    wmat = bpy.data.materials.new("WTH_Water_Bay_Mat")
    wmat["wt_hangar_mat"] = True
    wmat.use_nodes = True
    wbsdf = next((n for n in wmat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if wbsdf:
        wbsdf.inputs["Base Color"].default_value = (0.025, 0.055, 0.085, 1.0)
        wbsdf.inputs["Roughness"].default_value = 0.14
        if "IOR" in wbsdf.inputs:
            wbsdf.inputs["IOR"].default_value = 1.333
    wmesh.materials.append(wmat)
    wmesh.update()
    wob = bpy.data.objects.new("WTH_Water_Bay", wmesh)
    wob["wt_hangar_prop"] = True
    coll.objects.link(wob)
    created += 1

    return created


def _build_hangar_scn_mountains(
    level_bin: Path,
    data: bytes,
    chunks: dict[str, tuple[int, int]],
    pad_pos: tuple[float, float, float],
    pad_rot: Matrix,
    tex_paths: dict[str, Path],
    coll,
) -> int:
    """Build the real distant mountain range from hangar_field_premium.bin's SCN static scene chunk."""
    if "SCN" not in chunks:
        return 0
    try:
        import util.log as _log
        _log.log = lambda *a, **k: None
        from util.fileread import BinFile
        from parse.dbld import DagorBinaryLevelData

        ofs, sz = chunks["SCN"]
        lvl = DagorBinaryLevelData(str(level_bin))
        lvl.processBin("SCN", BinFile(data[ofs : ofs + sz]), ofs)
        vd = lvl.sceneMVD.getVertexData(0)
        raw_v = vd.getVertices()
        raw_f = vd.getFaces()
        raw_uv = vd.getUVs()
        if not raw_v or not raw_f:
            return 0

        px, py, pz = pad_pos
        rot3 = pad_rot.to_3x3()
        v_np = np.asarray(raw_v, dtype=np.float32)[:, :3]
        # Dagor (x, y, z) relative to pad -> Blender (x - px, z - pz, y - py), then rotate by pad_rot
        rel = np.empty_like(v_np)
        rel[:, 0] = v_np[:, 0] - px
        rel[:, 1] = v_np[:, 2] - pz
        rel[:, 2] = v_np[:, 1] - py
        r_mat = np.asarray([[rot3[r][c] for c in range(3)] for r in range(3)], dtype=np.float32)
        bl_v = rel @ r_mat.T

        tris = [(int(f[0]), int(f[2]), int(f[1])) for f in raw_f if len(f) == 3 and f[0] != f[1] and f[1] != f[2] and f[0] != f[2]]
        mesh = bpy.data.meshes.new("WTH_Mountains_Mesh")
        mesh.from_pydata(bl_v.tolist(), [], tris)

        mat = bpy.data.materials.new("WTH_Mountains_Mat")
        mat["wt_hangar_mat"] = True
        mat.use_nodes = True
        nt = mat.node_tree
        nodes, links = nt.nodes, nt.links
        nodes.clear()
        out = nodes.new("ShaderNodeOutputMaterial")
        out.location = (520, 0)
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.location = (180, 0)
        bsdf.inputs["Base Color"].default_value = (0.16, 0.18, 0.16, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.92
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.25
        links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

        dp = tex_paths.get("mountain_large_a_tex_d")
        if dp and dp.is_file():
            img = _load_hangar_image(dp)
            if img is not None:
                tx = nodes.new("ShaderNodeTexImage")
                tx.image = img
                tx.location = (-360, 180)
                links.new(tx.outputs["Color"], bsdf.inputs["Base Color"])

        np_p = tex_paths.get("mountain_large_a_tex_n")
        if np_p and np_p.is_file():
            img_n = _load_hangar_image(np_p)
            if img_n is not None:
                _set_image_colorspace_non_color(img_n)
                txn = nodes.new("ShaderNodeTexImage")
                txn.image = img_n
                txn.location = (-520, -140)
                unp = nodes.new("ShaderNodeGroup")
                unp.node_tree = ensure_dagor_n_unpack_group()
                unp.location = (-220, -140)
                nmap = nodes.new("ShaderNodeNormalMap")
                nmap.location = (-20, -240)
                links.new(txn.outputs["Color"], unp.inputs["Color"])
                links.new(txn.outputs["Alpha"], unp.inputs["Alpha"])
                links.new(unp.outputs["Normal Color"], nmap.inputs["Color"])
                links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

        mesh.materials.append(mat)
        if raw_uv is not None and len(raw_uv) == len(raw_v):
            uv_np = np.asarray(raw_uv, dtype=np.float32)[:, :2]
            lv = np.empty(len(mesh.loops), dtype=np.int64)
            mesh.loops.foreach_get("vertex_index", lv)
            luv = np.empty((len(lv), 2), dtype=np.float32)
            luv[:, 0] = uv_np[lv, 0]
            luv[:, 1] = 1.0 - uv_np[lv, 1]
            uvl = mesh.uv_layers.new(name="UVMap")
            uvl.data.foreach_set("uv", luv.ravel())

        mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
        mesh.update()
        ob = bpy.data.objects.new("WTH_Mountains", mesh)
        ob["wt_hangar_prop"] = True
        coll.objects.link(ob)
        return 1
    except Exception as e:
        print(f"[WT Hangar] Mountains SCN warning: {e}")
        return 0


def _extract_rendinst_geom(mdl, tex_paths: dict[str, Path], mat_cache: dict):
    """Extract a parsed dae_core RendInst Model into compact NumPy arrays + resolved Blender materials
    for fast vectorized batch-merging into a handful of static scene objects."""
    raw_v = getattr(mdl, "_Model__vertices", None)
    raw_uv = getattr(mdl, "_Model__uvs", None)
    if raw_v is None or len(raw_v) == 0:
        return None

    v_arr = np.asarray(raw_v, dtype=np.float32)[:, :3]
    uv_arr = np.asarray(raw_uv, dtype=np.float32)[:, :2] if (raw_uv is not None and len(raw_uv) > 0) else None

    all_faces = []
    face_mats = []
    mat_slots = []
    mat_idx_map = {}
    mdl_mats = list(mdl.materials or [])

    for obj in mdl:
        faces = obj.faces
        if not faces:
            continue
        mat_dict = getattr(obj, "materials", None) or {}
        mat_id_dict = getattr(obj, "material_ids", None) or {}
        if isinstance(mat_dict, dict) and mat_dict:
            starts = sorted(mat_dict.keys())
            for r_i, f_start in enumerate(starts):
                f_end = starts[r_i + 1] if r_i + 1 < len(starts) else len(faces)
                m_idx_raw = mat_id_dict.get(f_start, 0)
                if m_idx_raw not in mat_idx_map:
                    slot_i = len(mat_slots)
                    mat_idx_map[m_idx_raw] = slot_i
                    if isinstance(m_idx_raw, int) and 0 <= m_idx_raw < len(mdl_mats):
                        mat_slots.append(_build_hangar_material(mdl_mats[m_idx_raw], tex_paths, mat_cache))
                    else:
                        mat_slots.append(None)
                slot_i = mat_idx_map[m_idx_raw]
                for f in faces[f_start:f_end]:
                    if len(f) == 3 and f[0] != f[1] and f[1] != f[2] and f[0] != f[2]:
                        # Flip winding because Dagor (x, y, z) -> Blender (x, z, y) is a reflection
                        all_faces.append((int(f[0]), int(f[2]), int(f[1])))
                        face_mats.append(slot_i)
        else:
            for f in faces:
                if len(f) == 3 and f[0] != f[1] and f[1] != f[2] and f[0] != f[2]:
                    all_faces.append((int(f[0]), int(f[2]), int(f[1])))
                    face_mats.append(0)

    if not all_faces:
        return None

    flat = np.fromiter(chain.from_iterable(all_faces), dtype=np.int64)
    uniq, inv = np.unique(flat, return_inverse=True)
    sub_v = v_arr[uniq]
    # Dagor (x, y, z) -> Blender (x, z, y)
    verts_bl = np.empty((len(sub_v), 3), dtype=np.float32)
    verts_bl[:, 0] = sub_v[:, 0]
    verts_bl[:, 1] = sub_v[:, 2]
    verts_bl[:, 2] = sub_v[:, 1]

    tris = inv.reshape(-1, 3).astype(np.int32)
    if uv_arr is not None and len(uv_arr) > 0:
        sub_uv = uv_arr[uniq].copy()
        sub_uv[:, 1] = 1.0 - sub_uv[:, 1]
    else:
        sub_uv = np.zeros((len(verts_bl), 2), dtype=np.float32)

    return {
        "verts": verts_bl,
        "tris": tris,
        "uvs": sub_uv,
        "face_mats": np.asarray(face_mats, dtype=np.int32),
        "mats": mat_slots,
    }


def _classify_ri_group(ri_name: str) -> str:
    low = ri_name.lower()
    if low.startswith("tree_") or "bush" in low:
        return "WTH_Trees"
    if any(k in low for k in (
        "building", "hangar_floor", "tank_interior", "hangar_gate", "pavilion",
        "tower", "shelter", "shed", "gas_deflector", "aircraft_zone_", "checkpoint",
    )):
        return "WTH_Buildings"
    return "WTH_Props"


def _select_lod_for_instance(ri_name: str, dist: float, avail_lods: list[tuple[int, int]]) -> int:
    """Choose the lightest War Thunder native LOD that looks identical at `dist` meters from the pad."""
    low = ri_name.lower()
    if not avail_lods:
        return 0
    # Hero structures & trees stay at LOD 0 (tree LOD 2 is a 6-poly billboard card)
    if low.startswith(_HERO_RI_PREFIXES) or low.startswith("tree_") or "bush" in low:
        return avail_lods[0][0]
    if dist < 28.0:
        return avail_lods[0][0]
    # Mid distance (28m..72m): prefer LOD 1 when it has real geometry (>= 24 faces)
    if dist < 72.0:
        for li, fcnt in avail_lods:
            if li == 1 and fcnt >= 24:
                return 1
        return avail_lods[0][0]
    # Far distance (>= 72m): prefer LOD 2 (>= 80 faces) else LOD 1 (>= 24 faces)
    for li, fcnt in avail_lods:
        if li == 2 and fcnt >= 80:
            return 2
    for li, fcnt in avail_lods:
        if li == 1 and fcnt >= 24:
            return 1
    return avail_lods[0][0]


def _build_merged_group_object(group_name: str, batch_items: list[tuple[dict, Matrix]], coll) -> int:
    """Merge hundreds of static RendInst instances into ONE clean Blender Mesh object using NumPy.
    Cuts Blender depsgraph/draw-call overhead 100x+ with zero visual change."""
    if not batch_items:
        return 0

    all_v = []
    all_t = []
    all_uv = []
    all_fm = []
    merged_mats: list[Optional[bpy.types.Material]] = []
    mat_to_slot: dict[int, int] = {}
    v_offset = 0

    for geom, world_mat in batch_items:
        gv = geom["verts"]
        gt = geom["tris"]
        guv = geom["uvs"]
        gfm = geom["face_mats"]
        gmats = geom["mats"]

        # Map local material slots -> merged mesh material slots
        slot_remap = np.zeros(max(1, len(gmats)), dtype=np.int32)
        for local_i, mat in enumerate(gmats):
            key = id(mat) if mat is not None else 0
            if key not in mat_to_slot:
                mat_to_slot[key] = len(merged_mats)
                merged_mats.append(mat)
            slot_remap[local_i] = mat_to_slot[key]

        # Vectorized world transform: v_world = v @ R^T + T
        m_np = np.asarray(world_mat, dtype=np.float32)
        r3 = m_np[:3, :3]
        t3 = m_np[:3, 3]
        v_w = gv @ r3.T + t3

        all_v.append(v_w)
        tris_i = gt + v_offset
        if float(np.linalg.det(r3)) < 0.0:
            tris_i = tris_i[:, [0, 2, 1]]
        all_t.append(tris_i)
        all_uv.append(guv)
        if len(gmats) > 0:
            all_fm.append(slot_remap[np.clip(gfm, 0, len(slot_remap) - 1)])
        else:
            all_fm.append(np.zeros(len(gt), dtype=np.int32))
        v_offset += len(gv)

    verts_cat = np.concatenate(all_v, axis=0)
    tris_cat = np.concatenate(all_t, axis=0)
    uvs_cat = np.concatenate(all_uv, axis=0)
    fms_cat = np.concatenate(all_fm, axis=0)

    n_v = len(verts_cat)
    n_f = len(tris_cat)
    mesh = bpy.data.meshes.new(f"{group_name}_Mesh")
    mesh.vertices.add(n_v)
    mesh.vertices.foreach_set("co", verts_cat.ravel())

    mesh.loops.add(n_f * 3)
    mesh.loops.foreach_set("vertex_index", tris_cat.ravel())

    mesh.polygons.add(n_f)
    mesh.polygons.foreach_set("loop_start", np.arange(0, n_f * 3, 3, dtype=np.int32))
    mesh.polygons.foreach_set("loop_total", np.full(n_f, 3, dtype=np.int32))
    mesh.polygons.foreach_set("use_smooth", np.ones(n_f, dtype=bool))

    for m in merged_mats:
        mesh.materials.append(m)
    mesh.polygons.foreach_set("material_index", fms_cat)

    uv_layer = mesh.uv_layers.new(name="UVMap")
    uv_layer.data.foreach_set("uv", uvs_cat[tris_cat.ravel()].ravel())
    mesh.update()

    ob = bpy.data.objects.new(group_name, mesh)
    ob["wt_hangar_prop"] = True
    coll.objects.link(ob)
    return 1


def _remove_existing_hangar(scene) -> None:
    coll = bpy.data.collections.get(HANGAR_COLLECTION_NAME)
    if coll is not None:
        for obj in list(coll.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        if coll.name in scene.collection.children:
            scene.collection.children.unlink(coll)
        bpy.data.collections.remove(coll)
    # Purge 0-user hangar datablocks so switching zones never leaks VRAM or .001 duplicates
    for pool in (bpy.data.meshes, bpy.data.materials, bpy.data.lights):
        for db in list(pool):
            if db.users == 0 and (db.name.startswith("WTH_") or db.get("wt_hangar_mat")):
                try:
                    pool.remove(db)
                except Exception:
                    pass
    for img in list(bpy.data.images):
        if img.users == 0 and "hangar_cache" in (img.filepath or "").replace("\\", "/").lower():
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass


def _snap_vehicle_to_pad(scene, z_floor: float = 0.0) -> None:
    """Place the imported vehicle root so its lowest mesh point rests cleanly on z_floor."""
    bounds = _vehicle_bounds(scene)
    if bounds is None:
        return
    dz = z_floor - bounds[0].z
    if abs(dz) < 1e-4:
        return
    roots = [
        o for o in scene.objects
        if o.parent is None and not _is_hangar_or_helper_obj(o) and o.type in ("EMPTY", "MESH", "ARMATURE")
    ]
    for r in roots:
        r.location.z += dz


def _add_indoor_hangar_lights(coll, zone_id: str) -> None:
    """Add soft overhead fill area lights matching the hangar's ceiling light rows."""
    if zone_id == "AIRCRAFT_PREMIUM":
        specs = [
            ((0.0, 0.0, 17.5), (16.0, 8.0), 14000.0, (1.0, 0.98, 0.94)),
            ((0.0, 15.0, 17.5), (16.0, 7.0), 10000.0, (1.0, 0.98, 0.94)),
            ((0.0, -15.0, 17.5), (16.0, 7.0), 10000.0, (1.0, 0.98, 0.94)),
            ((18.0, 0.0, 15.0), (10.0, 14.0), 8000.0, (0.95, 0.98, 1.0)),
        ]
    elif zone_id == "TANK_PREMIUM":
        specs = [
            ((0.0, 0.0, 9.5), (10.0, 4.0), 6500.0, (1.0, 0.96, 0.90)),
            ((0.0, 8.0, 9.5), (8.0, 3.5), 4500.0, (1.0, 0.96, 0.90)),
            ((0.0, -8.0, 9.5), (8.0, 3.5), 4500.0, (1.0, 0.96, 0.90)),
        ]
    else:
        return
    for idx, (loc, (sx, sy), energy, col) in enumerate(specs):
        ld = bpy.data.lights.new(f"WTH_Light_{idx}", type="AREA")
        ld.shape = "RECTANGLE"
        ld.size = sx
        ld.size_y = sy
        ld.energy = energy
        ld.color = col
        lo = bpy.data.objects.new(f"WTH_Light_{idx}", ld)
        lo.location = loc
        lo["wt_hangar_prop"] = True
        coll.objects.link(lo)


def import_wt_hangar(
    scene,
    wt_game_dir: str,
    wtx_repo_dir: str,
    zone_id: str = "AIRCRAFT_PREMIUM",
    force_rebuild: bool = False,
    apply_lighting: bool = True,
    flip_directx_g: bool = True,
    restore_raw_smoothness: bool = True,
) -> tuple[int, bool, str]:
    """Import the real 3D War Thunder hangar (using cached .blend when available, or extracting
    from War Thunder's game files on first run), snap vehicle onto the pad, and apply lighting."""
    zone = HANGAR_ZONES.get(zone_id, HANGAR_ZONES["AIRCRAFT_PREMIUM"])
    cache_dir = _default_cache_root() / zone_id.lower()
    cache_blend = cache_dir / "hangar.blend"
    meta_file = cache_dir / "cache_meta.json"
    tex_dir = cache_dir / "textures"

    ensure_dagor_n_unpack_group()

    # Check if valid cache exists
    cache_hit = False
    if not force_rebuild and cache_blend.is_file() and meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if meta.get("version") == CACHE_SCHEMA_VERSION:
                cache_hit = True
        except Exception:
            cache_hit = False

    _remove_existing_hangar(scene)

    if cache_hit:
        with bpy.data.libraries.load(str(cache_blend), link=False) as (data_from, data_to):
            if HANGAR_COLLECTION_NAME in data_from.collections:
                data_to.collections = [HANGAR_COLLECTION_NAME]
        coll = bpy.data.collections.get(HANGAR_COLLECTION_NAME)
        if coll is not None:
            scene.collection.children.link(coll)
            n_objs = len(coll.objects)
            _snap_vehicle_to_pad(scene, z_floor=0.0)
            _lock_hangar_selection(scene)
            _unpack_disk_images()
            if apply_lighting:
                apply_wt_lighting_only(
                    scene,
                    preset="HANGAR",
                    vehicle_type=zone["sun_vehicle"],
                    flip_directx_g=flip_directx_g,
                    restore_raw_smoothness=restore_raw_smoothness,
                    add_ground=False,
                    add_camera=True,
                )
            return n_objs, True, f"Loaded {zone['label']} from cache ({n_objs} objects)."

    # Cache miss -> extract directly from War Thunder game files!
    wt_resolved = bpy.path.abspath(wt_game_dir) if wt_game_dir else ""
    wt_path = Path(wt_resolved) if wt_resolved else Path(_auto_detect_wt_dir())
    level_bin = wt_path / "levels" / "hangar_field_premium.bin"
    if not level_bin.is_file():
        raise FileNotFoundError(
            f"War Thunder level file not found: {level_bin}\n"
            "Set your War Thunder game folder in the WT Explorer panel."
        )

    with _dae_core_import_scope(wtx_repo_dir):
        import util.log as _log
        _log.log = lambda *a, **k: None
        from util.assetcacher import AssetCacher
        from parse.gameres import GameResDesc

        # Load riDesc.bin into AssetCacher so RendInst materials resolve cleanly
        for rd in (wt_path / "patch/content/base/res/riDesc.bin", wt_path / "content/base/res/riDesc.bin"):
            if rd.is_file():
                grd = GameResDesc(str(rd))
                grd.loadDataBlock()
                AssetCacher.appendGameResDesc(grd)

        level_bytes = level_bin.read_bytes()
        chunks = _parse_level_chunks(level_bytes)

        instances = _parse_hangar_zone_instances(
            level_bin,
            level_bytes,
            chunks,
            zone["pos"],
            zone["radius"],
            tree_radius=zone.get("tree_radius", 240.0),
        )
        if not instances:
            raise RuntimeError(f"No hangar RendInst instances found near {zone['label']}.")

        # War Thunder places aircraft_zone_building_a (main 24m hangar hall shell) dynamically
        # at the exact same anchor transform as aircraft_zone_building_b; include it automatically!
        present_names = {nm for nm, _, _ in instances}
        if "aircraft_zone_building_b" in present_names and "aircraft_zone_building_a" not in present_names:
            for nm, rel_pos, m3 in list(instances):
                if nm == "aircraft_zone_building_b":
                    instances.append(("aircraft_zone_building_a", rel_pos, m3))
                    break

        # Cull tiny outdoor clutter hidden behind solid walls for indoor hangars
        if zone.get("indoor"):
            filtered = []
            for nm, (rx, ry, rz), m3 in instances:
                low = nm.lower()
                if math.hypot(rx, rz) > 45.0 and any(k in low for k in _INDOOR_FAR_CLUTTER_KEYWORDS):
                    continue
                filtered.append((nm, (rx, ry, rz), m3))
            instances = filtered

        lmap_info = _parse_lmap_for_zone(level_bytes, chunks, zone["pos"], decal_radius=210.0)

        unique_ris = {nm for nm, _, _ in instances}
        ri_entries = _index_hangar_grps(wt_path, unique_ris)

        # Probe available War Thunder LODs per RendInst so distant objects automatically use lighter LODs
        ri_data_cache: dict[str, object] = {}
        ri_avail_lods: dict[str, list[tuple[int, int]]] = {}
        ri_parsed_lods: dict[tuple[str, int], object] = {}
        for ri_name, entry in ri_entries.items():
            try:
                ri = entry.getRealResData()
                ri_data_cache[ri_name] = ri
                lods = []
                for li in range(3):
                    try:
                        m = ri.getModel(li)
                        if m is None:
                            break
                        fcnt = sum(len(o.faces) for o in m)
                        if fcnt > 0:
                            lods.append((li, fcnt))
                            ri_parsed_lods[(ri_name, li)] = m
                    except Exception:
                        break
                if lods:
                    ri_avail_lods[ri_name] = lods
            except Exception as e:
                print(f"[WT Hangar] Skipping RendInst {ri_name}: {e}")

        # Assign exact optimal LOD per instance based on distance from pad
        resolved_instances = []
        used_ri_lods: set[tuple[str, int]] = set()
        for ri_name, (rx, ry, rz), m3 in instances:
            lods = ri_avail_lods.get(ri_name)
            if not lods:
                continue
            dist = math.hypot(rx, rz)
            chosen_lod = _select_lod_for_instance(ri_name, dist, lods)
            if (ri_name, chosen_lod) not in ri_parsed_lods:
                chosen_lod = lods[0][0]
            resolved_instances.append((ri_name, chosen_lod, (rx, ry, rz), m3))
            used_ri_lods.add((ri_name, chosen_lod))

        # Collect only the textures referenced by the actually-used LODs
        needed_tex_stems = set(lmap_info["needed_tex"]) if lmap_info else set()
        for key in used_ri_lods:
            mdl = ri_parsed_lods.get(key)
            if mdl is None:
                continue
            for m in (mdl.materials or []):
                for cand in (
                    getattr(m, "diffuse", None),
                    getattr(m, "normal", None),
                    *(m.getTextureSlots() if hasattr(m, "getTextureSlots") else []),
                ):
                    stem = _clean_tex_stem(cand)
                    if stem:
                        needed_tex_stems.add(stem)

        tex_paths = _extract_needed_dds_textures(wt_path, needed_tex_stems, tex_dir, clear_existing=True)

        # Build Blender collection + extract compact NumPy geometry per (ri_name, lod)
        coll = bpy.data.collections.new(HANGAR_COLLECTION_NAME)
        scene.collection.children.link(coll)

        mat_cache: dict = {}
        geom_cache: dict[tuple[str, int], Optional[dict]] = {}
        for key in used_ri_lods:
            mdl = ri_parsed_lods.get(key)
            if mdl is None:
                continue
            try:
                geom_cache[key] = _extract_rendinst_geom(mdl, tex_paths, mat_cache)
            except Exception as e:
                print(f"[WT Hangar] Mesh build skipped for {key[0]} LOD{key[1]}: {e}")
                geom_cache[key] = None

        # Rotate whole hangar around Z by -rot_deg so vehicle at world origin faces +X / forward
        pad_rot = Matrix.Rotation(math.radians(-zone["rot_deg"]), 4, "Z")

        # Group all instances into 3 ultra-fast merged static meshes (Buildings / Props / Trees)
        batches: dict[str, list[tuple[dict, Matrix]]] = {
            "WTH_Buildings": [],
            "WTH_Props": [],
            "WTH_Trees": [],
        }
        inst_count = 0
        for ri_name, chosen_lod, (rx, ry, rz), m3 in resolved_instances:
            geom = geom_cache.get((ri_name, chosen_lod))
            if geom is None:
                continue
            world_m = pad_rot @ _dagor_rot_to_blender_matrix(m3, rx, ry, rz)
            batches[_classify_ri_group(ri_name)].append((geom, world_m))
            inst_count += 1

        created = 0
        for grp_name, items in batches.items():
            created += _build_merged_group_object(grp_name, items, coll)

        # Add real War Thunder 3D terrain, ground decals, bay water, and distant mountains
        created += _build_hangar_terrain_and_decals(lmap_info, zone["pos"], pad_rot, zone_id, tex_paths, coll)
        created += _build_hangar_scn_mountains(level_bin, level_bytes, chunks, zone["pos"], pad_rot, tex_paths, coll)

    if zone.get("indoor"):
        _add_indoor_hangar_lights(coll, zone_id)

    # Save native .blend cache for instant subsequent imports!
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        bpy.data.libraries.write(str(cache_blend), {coll}, fake_user=True)
        meta_file.write_text(
            json.dumps({
                "version": CACHE_SCHEMA_VERSION,
                "zone": zone_id,
                "objects": created,
                "merged_instances": inst_count,
                "textures": len(tex_paths),
            }, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[WT Hangar] Cache write warning: {e}")

    _snap_vehicle_to_pad(scene, z_floor=0.0)
    _lock_hangar_selection(scene)
    _unpack_disk_images()
    if apply_lighting:
        apply_wt_lighting_only(
            scene,
            preset="HANGAR",
            vehicle_type=zone["sun_vehicle"],
            flip_directx_g=flip_directx_g,
            restore_raw_smoothness=restore_raw_smoothness,
            add_ground=False,
            add_camera=True,
        )

    return created, False, f"Extracted & cached {zone['label']} ({created} optimized meshes from {inst_count} parts, {len(tex_paths)} textures)."


# --------------------------------------------------------------------------- 3b. Auto Seamless Texture Paint Mode
def _find_scene_paint_proxy(scene):
    """Locate the Seamless Paint proxy strictly within `scene` (never touching another scene's proxy)."""
    if scene is None:
        return None
    ob = scene.objects.get(PAINT_PROXY_NAME)
    if ob is not None:
        return ob
    for o in scene.objects:
        if o.get("wt_paint_proxy"):
            return o
    return None


def _is_paint_proxy_active(scene) -> bool:
    if scene is None:
        return False
    return bool(_find_scene_paint_proxy(scene) is not None or scene.get(_PAINT_HIDDEN_PROP))


def _target_base_color_paint_slot(obj) -> None:
    """Activate each material's Base Color image node (targeting _c, not _n) and default to the main skin slot."""
    if obj is None:
        return
    best_mat_idx = None
    for idx, slot in enumerate(obj.material_slots):
        mat = slot.material
        if mat is None or not mat.use_nodes or not mat.node_tree:
            continue
        bsdf = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is None:
            continue
        base_tex = _trace_upstream_image(bsdf.inputs.get("Base Color"))
        if base_tex is not None and base_tex.image is not None:
            mat.node_tree.nodes.active = base_tex
            if best_mat_idx is None:
                low = mat.name.lower()
                if "dynamic" not in low and "glass" not in low and "canopy" not in low:
                    best_mat_idx = idx
    if best_mat_idx is not None:
        obj.active_material_index = best_mat_idx


def _find_view3d_override(context):
    """Return a `temp_override` kwargs dict targeting a VIEW_3D area/region if available."""
    wm = getattr(context, "window_manager", None) or bpy.context.window_manager
    if wm is None:
        return {}
    win = getattr(context, "window", None) or (wm.windows[0] if wm.windows else None)
    if win is None or getattr(win, "screen", None) is None:
        return {}
    for area in win.screen.areas:
        if area.type == "VIEW_3D":
            region = next((r for r in area.regions if r.type == "WINDOW"), None)
            if region is not None:
                return {"window": win, "screen": win.screen, "area": area, "region": region}
    return {"window": win, "screen": win.screen}


def _safe_set_mode(context, mode: str) -> None:
    ov = _find_view3d_override(context)
    try:
        if ov:
            with context.temp_override(**ov):
                bpy.ops.object.mode_set(mode=mode)
        else:
            bpy.ops.object.mode_set(mode=mode)
    except Exception:
        pass


def enter_seamless_paint_mode(context, auto_created: bool = False) -> tuple[bool, str]:
    """Create a temporary joined `WT_Paint_Proxy` mesh (in the vehicle's current posed state) sharing
    all original materials & images, hide the original animated meshes, and enter Texture Paint mode."""
    global _PAINT_PROXY_BUSY
    if _PAINT_PROXY_BUSY:
        return False, "Busy"
    scene = getattr(context, "scene", None)
    view_layer = getattr(context, "view_layer", None)
    if scene is None or view_layer is None:
        return False, "No active scene"

    _lock_hangar_selection(scene)
    _unpack_disk_images()

    existing = _find_scene_paint_proxy(scene)
    if existing is not None:
        try:
            view_layer.objects.active = existing
            existing.select_set(True)
            _safe_set_mode(context, "TEXTURE_PAINT")
        except Exception:
            pass
        return True, "Seamless Paint Mode already active."

    if scene.get(_PAINT_HIDDEN_PROP):
        return False, "Paint proxy was removed manually — click Exit Paint Proxy (Restore Rig) to unhide parts."

    src_objs = [
        obj for obj in view_layer.objects
        if obj.type == "MESH"
        and obj.name != PAINT_PROXY_NAME
        and not _is_hangar_or_helper_obj(obj)
        and obj.visible_get(view_layer=view_layer)
        and obj.data is not None
        and len(obj.data.polygons) > 0
    ]
    if not src_objs:
        return False, "No visible vehicle meshes found to paint."

    # Single-mesh vehicle: no proxy needed, just make sure it (not WT_Hangar_Ground) is active in Texture Paint
    if len(src_objs) == 1:
        _safe_set_mode(context, "OBJECT")
        for o in view_layer.objects:
            try:
                o.select_set(False)
            except Exception:
                pass
        src_objs[0].select_set(True)
        view_layer.objects.active = src_objs[0]
        _target_base_color_paint_slot(src_objs[0])
        _safe_set_mode(context, "TEXTURE_PAINT")
        return True, f"Selected {src_objs[0].name} for Texture Paint."

    _PAINT_PROXY_BUSY = True
    copies = []
    try:
        if getattr(context, "mode", "OBJECT") != "OBJECT":
            _safe_set_mode(context, "OBJECT")

        depsgraph = context.evaluated_depsgraph_get()
        for obj in src_objs:
            eval_obj = obj.evaluated_get(depsgraph)
            me = bpy.data.meshes.new_from_object(
                eval_obj, preserve_all_data_layers=True, depsgraph=depsgraph
            )
            # Copy OBJECT-linked material slots from original Main object (never evaluated COW material!)
            for slot_i, src_slot in enumerate(obj.material_slots):
                if src_slot.link == "OBJECT":
                    while len(me.materials) <= slot_i:
                        me.materials.append(None)
                    me.materials[slot_i] = src_slot.material

            mw = eval_obj.matrix_world
            neg_det = mw.determinant() < 0.0
            saved_custom_normals = None
            p_starts = p_totals = v_before = None
            if neg_det and me.has_custom_normals and len(me.loops) > 0:
                saved_custom_normals = np.empty(len(me.loops) * 3, dtype=np.float32)
                me.corner_normals.foreach_get("vector", saved_custom_normals)
                saved_custom_normals = saved_custom_normals.reshape(-1, 3)
                p_starts = np.empty(len(me.polygons), dtype=np.int32)
                p_totals = np.empty(len(me.polygons), dtype=np.int32)
                me.polygons.foreach_get("loop_start", p_starts)
                me.polygons.foreach_get("loop_total", p_totals)
                v_before = np.empty(len(me.loops), dtype=np.int32)
                me.loops.foreach_get("vertex_index", v_before)

            me.transform(mw)
            if neg_det:
                me.flip_normals()
                if saved_custom_normals is not None:
                    n_mat = mw.to_3x3().inverted_safe().transposed()
                    r3 = np.asarray(n_mat, dtype=np.float32)
                    n_xform = saved_custom_normals @ r3.T
                    lens = np.linalg.norm(n_xform, axis=1, keepdims=True)
                    n_xform = np.where(
                        lens > 1e-8,
                        n_xform / np.maximum(lens, 1e-8),
                        np.array([0.0, 0.0, 1.0], dtype=np.float32),
                    )
                    v_after = np.empty(len(me.loops), dtype=np.int32)
                    me.loops.foreach_get("vertex_index", v_after)
                    n_reordered = n_xform.copy()
                    for s, t in zip(p_starts, p_totals):
                        if t > 1:
                            if v_after[s] == v_before[s]:
                                n_reordered[s + 1 : s + t] = n_xform[s + 1 : s + t][::-1]
                            else:
                                n_reordered[s : s + t] = n_xform[s : s + t][::-1]
                    me.normals_split_custom_set(n_reordered)

            c_obj = bpy.data.objects.new(f"__wt_paint_{obj.name}", me)
            scene.collection.objects.link(c_obj)
            copies.append(c_obj)

        extra_meshes = [c.data for c in copies[1:] if c.data is not None]

        for o in view_layer.objects:
            try:
                o.select_set(False)
            except Exception:
                pass
        for c in copies:
            c.select_set(True)
        view_layer.objects.active = copies[0]

        ov = _find_view3d_override(context)
        ov["active_object"] = copies[0]
        ov["selected_objects"] = copies
        ov["selected_editable_objects"] = copies
        with context.temp_override(**ov):
            bpy.ops.object.join()

        # Remove 0-user orphan meshes left behind by copies[1:] after join()
        for em in extra_meshes:
            try:
                if em.users == 0:
                    bpy.data.meshes.remove(em)
            except Exception:
                pass

        proxy = copies[0]
        proxy.name = PAINT_PROXY_NAME
        if proxy.data is not None:
            proxy.data.name = f"{PAINT_PROXY_NAME}_Mesh"
        proxy["wt_paint_proxy"] = True

        _target_base_color_paint_slot(proxy)

        # Persist hidden original names & per-object hide_render on the Scene so they survive save/reload
        hidden_records = [{"name": o.name, "hide_render": bool(o.hide_render)} for o in src_objs]
        scene[_PAINT_HIDDEN_PROP] = json.dumps(hidden_records)
        scene[_PAINT_AUTO_PROP] = bool(auto_created)
        for obj in src_objs:
            obj.hide_viewport = True
            obj.hide_render = True

        proxy.select_set(True)
        view_layer.objects.active = proxy
        _safe_set_mode(context, "TEXTURE_PAINT")
        return True, f"Seamless Paint Mode ON ({len(src_objs)} parts merged into paint proxy; animations preserved)."
    except Exception as e:
        # Clean up any partial copies on failure
        for c in copies:
            try:
                me = c.data
                if c.name in bpy.data.objects:
                    bpy.data.objects.remove(c, do_unlink=True)
                if me is not None and me.users == 0:
                    bpy.data.meshes.remove(me)
            except Exception:
                pass
        return False, f"Seamless Paint Mode failed: {e}"
    finally:
        _PAINT_PROXY_BUSY = False


def exit_seamless_paint_mode(context) -> tuple[bool, str]:
    """Delete `WT_Paint_Proxy` and unhide the untouched animated vehicle meshes (keeping all painted textures)."""
    global _PAINT_PROXY_BUSY
    if _PAINT_PROXY_BUSY:
        return False, "Busy"
    scene = getattr(context, "scene", None)
    view_layer = getattr(context, "view_layer", None)
    if scene is None:
        return False, "No active scene"

    proxy = _find_scene_paint_proxy(scene)
    raw_hidden = scene.get(_PAINT_HIDDEN_PROP)
    if proxy is None and not raw_hidden:
        return False, "Seamless Paint Mode is not active."

    _PAINT_PROXY_BUSY = True
    try:
        if getattr(context, "mode", "OBJECT") != "OBJECT":
            _safe_set_mode(context, "OBJECT")

        if proxy is not None:
            me = proxy.data
            bpy.data.objects.remove(proxy, do_unlink=True)
            if me is not None and me.users == 0:
                try:
                    bpy.data.meshes.remove(me)
                except Exception:
                    pass

        restored = 0
        first_restored = None
        if raw_hidden:
            try:
                records = json.loads(str(raw_hidden))
            except Exception:
                records = []
            for rec in records:
                if isinstance(rec, dict):
                    nm = str(rec.get("name") or "")
                    orig_hide_render = bool(rec.get("hide_render", False))
                else:
                    nm = str(rec)
                    orig_hide_render = False
                obj = scene.objects.get(nm) or bpy.data.objects.get(nm)
                if obj is not None:
                    obj.hide_viewport = False
                    obj.hide_render = orig_hide_render
                    restored += 1
                    if first_restored is None:
                        first_restored = obj
            try:
                del scene[_PAINT_HIDDEN_PROP]
            except Exception:
                pass
        if _PAINT_AUTO_PROP in scene:
            try:
                del scene[_PAINT_AUTO_PROP]
            except Exception:
                pass

        if first_restored is not None and view_layer is not None:
            try:
                view_layer.objects.active = first_restored
            except Exception:
                pass
        return True, f"Seamless Paint Mode OFF — restored {restored} animated vehicle part(s)."
    finally:
        _PAINT_PROXY_BUSY = False


def _is_texture_paint_workspace(ws) -> bool:
    ws_name = (getattr(ws, "name", "") or "").lower()
    return "texture paint" in ws_name


def _sync_workspace_paint_mode() -> None:
    """Timer callback: auto-enable Seamless Paint Mode on 'Texture Paint' workspace, auto-exit on others."""
    ctx = bpy.context
    wm = getattr(ctx, "window_manager", None)
    if wm is None or not wm.windows:
        return

    # Group all open windows by Scene so another window still on Texture Paint never gets pulled out
    scenes_to_wins: dict[int, tuple[object, list]] = {}
    for w in wm.windows:
        sc = getattr(w, "scene", None)
        if sc is None:
            continue
        entry = scenes_to_wins.get(id(sc))
        if entry is None:
            scenes_to_wins[id(sc)] = (sc, [w])
        else:
            entry[1].append(w)

    for scene, wins in scenes_to_wins.values():
        tp_wins = [w for w in wins if _is_texture_paint_workspace(getattr(w, "workspace", None))]
        in_tex_paint_ws = bool(tp_wins)
        win = tp_wins[0] if tp_wins else wins[0]
        view_layer = getattr(win, "view_layer", None)
        if view_layer is None:
            continue

        props = getattr(scene, "wt_explorer", None)
        auto_on = bool(getattr(props, "auto_seamless_paint", True)) if props is not None else True

        ov = {"window": win, "screen": win.screen, "scene": scene, "view_layer": view_layer}
        with ctx.temp_override(**ov):
            if in_tex_paint_ws:
                if auto_on and not _is_paint_proxy_active(scene):
                    ok, msg = enter_seamless_paint_mode(bpy.context, auto_created=True)
                    if ok:
                        if props is not None:
                            props.status_msg = msg
                        try:
                            bpy.ops.ed.undo_push(message="Auto Enter Seamless Paint Mode")
                        except Exception:
                            pass
            else:
                if (auto_on or bool(scene.get(_PAINT_AUTO_PROP))) and _is_paint_proxy_active(scene):
                    ok, msg = exit_seamless_paint_mode(bpy.context)
                    if ok:
                        if props is not None:
                            props.status_msg = msg
                        try:
                            bpy.ops.ed.undo_push(message="Auto Exit Seamless Paint Mode")
                        except Exception:
                            pass


def _on_workspace_changed() -> None:
    """bpy.msgbus callback when the active Window.workspace changes."""
    if _PAINT_PROXY_BUSY:
        return
    try:
        if not bpy.app.timers.is_registered(_sync_workspace_paint_mode):
            bpy.app.timers.register(_sync_workspace_paint_mode, first_interval=0.05)
    except Exception:
        pass


def _subscribe_workspace_watcher() -> None:
    try:
        bpy.msgbus.clear_by_owner(_MSGBUS_OWNER)
    except Exception:
        pass
    try:
        bpy.msgbus.subscribe_rna(
            key=(bpy.types.Window, "workspace"),
            owner=_MSGBUS_OWNER,
            args=(),
            notify=_on_workspace_changed,
        )
    except Exception as e:
        print(f"[WT Explorer] Workspace watcher note: {e}")


@bpy.app.handlers.persistent
def _on_blend_load_post(_dummy) -> None:
    global _PAINT_PROXY_BUSY
    _ANIM_CACHE.clear()
    _OBJ_CLIPS.clear()
    _OBJ_ROWS.clear()
    _ANIM_STATE["root_name"] = ""
    _PAINT_PROXY_BUSY = False
    _subscribe_workspace_watcher()


# --------------------------------------------------------------------------- 4. Blender Properties, Operators & UI
class WT_AnimClipItem(bpy.types.PropertyGroup):
    name: bpy.props.StringProperty()
    label: bpy.props.StringProperty()
    part_count: bpy.props.IntProperty(default=0)
    value: bpy.props.FloatProperty(
        name="",
        description="Pose this animation independently (0% = retracted/closed, 100% = deployed/open)",
        min=0.0,
        max=1.0,
        default=0.0,
        subtype="FACTOR",
        update=_on_anim_slider_update,
    )


class WT_ExplorerProps(bpy.types.PropertyGroup):
    wt_game_dir: bpy.props.StringProperty(
        name="War Thunder Folder",
        description="Path to your War Thunder game installation (contains levels/hangar_field_premium.bin)",
        subtype="DIR_PATH",
        default=_auto_detect_wt_dir(),
    )
    wtx_repo_dir: bpy.props.StringProperty(
        name="WT Asset Explorer Folder",
        description="Path to WT Asset Explorer (contains dae_core/)",
        subtype="DIR_PATH",
        default=_auto_detect_dae_core(),
    )
    hangar_zone: bpy.props.EnumProperty(
        name="Hangar Zone",
        items=[
            ("AIRCRAFT_PREMIUM", "Aircraft Hangar (Premium)", "Indoor/open-door aircraft hangar + lights & apron"),
            ("TANK_PREMIUM", "Tank Workshop (Premium)", "Indoor tank workshop + service pit & cranes"),
            ("AIRCRAFT_OUTDOOR", "Outdoor Airfield Pad", "Outdoor concrete aircraft apron"),
            ("TANK_OUTDOOR", "Outdoor Tank Pad", "Outdoor concrete tank pad"),
        ],
        default="AIRCRAFT_PREMIUM",
    )
    preset: bpy.props.EnumProperty(
        name="Lighting Preset",
        items=[
            ("HANGAR", "Premium Hangar (13:45 Clear)", "Exact hangar_field_premium.blk sky, sun & Lottes AgX look"),
            ("BATTLE", "Battle Midday (Clear)", "Exact global.blk clear midday battle sky"),
        ],
        default="HANGAR",
    )
    vehicle_type: bpy.props.EnumProperty(
        name="Vehicle Angle",
        items=[
            ("AIRCRAFT", "Aircraft (hangar -10°)", "Matches WT hangar aircraft orientation"),
            ("TANK", "Ground Vehicle (hangar -102°)", "Matches WT hangar tank orientation"),
            ("SHIP", "Naval Vessel (hangar -152°)", "Matches WT hangar ship orientation"),
            ("HANGAR_RAW", "Raw Sun Azimuth (211.4°)", "Unrotated hangar world sun"),
        ],
        default="AIRCRAFT",
    )
    flip_directx_g: bpy.props.BoolProperty(
        name="Flip DirectX Normal G",
        description="Convert WT DirectX (+Y down) normal maps to Blender OpenGL (+Y up)",
        default=True,
    )
    restore_raw_smoothness: bpy.props.BoolProperty(
        name="Restore Raw WT Smoothness",
        description="Undo exporter's 0.78 smoothness damping for exact Dagor specular gloss",
        default=True,
    )
    add_ground: bpy.props.BoolProperty(
        name="Simple Ground Plane (No Hangar)",
        description="Add matte tarmac ground plane when applying lighting without 3D hangar",
        default=True,
    )
    add_camera: bpy.props.BoolProperty(
        name="Setup 45mm Hangar Camera",
        default=True,
    )
    custom_sun: bpy.props.BoolProperty(name="Custom Sun Angle", default=False)
    sun_elev: bpy.props.FloatProperty(
        name="Sun Elevation",
        default=math.radians(35.45),
        min=math.radians(1.0),
        max=math.radians(89.0),
        subtype="ANGLE",
    )
    sun_azim: bpy.props.FloatProperty(name="Sun Azimuth", default=221.4, min=0.0, max=360.0)
    auto_seamless_paint: bpy.props.BoolProperty(
        name="Auto Seamless Paint in Texture Paint Tab",
        description=(
            "Automatically merge visible vehicle parts into a temporary paint proxy when switching "
            "to the Texture Paint workspace, and restore the untouched animated rig when leaving it"
        ),
        default=True,
    )
    status_msg: bpy.props.StringProperty(name="Status", default="")


class WT_OT_ImportHangar(bpy.types.Operator):
    bl_idname = "wt_explorer.import_hangar"
    bl_label = "Import War Thunder Hangar"
    bl_description = "Extract (and cache) the real 3D War Thunder hangar from game files, snap vehicle to pad, and apply lighting & shading"
    bl_options = {"REGISTER", "UNDO"}

    force_rebuild: bpy.props.BoolProperty(default=False)

    def execute(self, context):
        p = context.scene.wt_explorer
        try:
            _, from_cache, msg = import_wt_hangar(
                context.scene,
                wt_game_dir=p.wt_game_dir,
                wtx_repo_dir=p.wtx_repo_dir,
                zone_id=p.hangar_zone,
                force_rebuild=self.force_rebuild,
                apply_lighting=True,
                flip_directx_g=p.flip_directx_g,
                restore_raw_smoothness=p.restore_raw_smoothness,
            )
            p.status_msg = msg
            self.report({"INFO"}, msg)
            return {"FINISHED"}
        except Exception as e:
            p.status_msg = f"Hangar error: {e}"
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}


class WT_OT_RemoveHangar(bpy.types.Operator):
    bl_idname = "wt_explorer.remove_hangar"
    bl_label = "Remove 3D Hangar"
    bl_description = "Remove the imported WT_Hangar collection from the current scene (keeps cache on disk)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        _remove_existing_hangar(context.scene)
        context.scene.wt_explorer.status_msg = "Removed 3D Hangar from scene."
        self.report({"INFO"}, "Removed WT_Hangar from scene")
        return {"FINISHED"}


class WT_OT_ApplyLightingOnly(bpy.types.Operator):
    bl_idname = "wt_explorer.apply_lighting_only"
    bl_label = "Apply Lighting & Shading Only"
    bl_description = "Apply War Thunder Hangar sky, color management, camera, and material calibration without importing the 3D hangar"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        p = context.scene.wt_explorer
        n_mats = apply_wt_lighting_only(
            context.scene,
            preset=p.preset,
            vehicle_type=p.vehicle_type,
            flip_directx_g=p.flip_directx_g,
            restore_raw_smoothness=p.restore_raw_smoothness,
            add_ground=p.add_ground,
            add_camera=p.add_camera,
            sun_elev_override=math.degrees(p.sun_elev) if p.custom_sun else None,
            sun_azim_override=p.sun_azim if p.custom_sun else None,
        )
        msg = f"Applied {PRESETS[p.preset]['label']} lighting & calibrated {n_mats} material(s)."
        p.status_msg = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class WT_OT_CalibrateMaterials(bpy.types.Operator):
    bl_idname = "wt_explorer.calibrate_materials"
    bl_label = "Calibrate Vehicle Materials"
    bl_description = "Fix DirectX normal G-flip and raw Dagor smoothness on all imported vehicle materials"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        p = context.scene.wt_explorer
        n = calibrate_all_materials(
            flip_directx_g=p.flip_directx_g,
            restore_raw_smoothness=p.restore_raw_smoothness,
        )
        self.report({"INFO"}, f"Calibrated {n} vehicle material(s)")
        return {"FINISHED"}


class WT_OT_ScanAnimations(bpy.types.Operator):
    bl_idname = "wt_explorer.scan_animations"
    bl_label = "Scan Vehicle Animations"
    bl_description = "Detect all War Thunder animation clips on the selected (or single) vehicle and build independent sliders"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        root, err = _find_vehicle_root(context)
        if root is None:
            self.report({"WARNING"}, err)
            return {"CANCELLED"}
        cnt, msg = scan_vehicle_animations(context.scene, root)
        context.scene.wt_explorer.status_msg = msg
        self.report({"INFO" if cnt > 0 else "WARNING"}, msg)
        return {"FINISHED"}


class WT_OT_SetAllSliders(bpy.types.Operator):
    bl_idname = "wt_explorer.set_all_sliders"
    bl_label = "Set All Sliders"
    bl_description = "Set every animation slider to the target value"
    bl_options = {"REGISTER", "UNDO"}

    target_value: bpy.props.FloatProperty(default=0.0, min=0.0, max=1.0)

    def execute(self, context):
        global _SLIDER_RESTORING
        sc = context.scene
        if not sc.wt_anim_clips:
            return {"CANCELLED"}
        if not _ANIM_CACHE:
            root = _get_persisted_anim_root(sc)
            if root is None:
                root, _ = _find_vehicle_root(context)
            if root is not None:
                scan_vehicle_animations(sc, root, keep_existing_ui=True)
        _SLIDER_RESTORING = True
        try:
            for it in sc.wt_anim_clips:
                it.value = self.target_value
        finally:
            _SLIDER_RESTORING = False
        for it in sc.wt_anim_clips:
            _apply_anim_clip(it.name, sc, refresh=False)
        _save_slider_values(sc)
        try:
            context.view_layer.update()
            sc.frame_set(sc.frame_current)
        except Exception:
            pass
        return {"FINISHED"}


class WT_OT_RestoreTimeline(bpy.types.Operator):
    bl_idname = "wt_explorer.restore_timeline"
    bl_label = "Timeline Playback"
    bl_description = "Return vehicle from manual sliders back to standard Blender Timeline playback (Spacebar)"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        n = restore_timeline_playback(context.scene)
        context.scene.wt_explorer.status_msg = f"Restored timeline playback ({n} actions)."
        self.report({"INFO"}, f"Restored timeline playback ({n} actions)")
        return {"FINISHED"}


class WT_OT_ToggleSeamlessPaint(bpy.types.Operator):
    bl_idname = "wt_explorer.toggle_seamless_paint"
    bl_label = "Toggle Seamless Paint Mode"
    bl_description = (
        "Non-destructively merge visible vehicle parts into a temporary paint proxy sharing the exact "
        "same textures, or delete the proxy to restore the untouched animated rig"
    )
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        sc = context.scene
        if _is_paint_proxy_active(sc):
            ok, msg = exit_seamless_paint_mode(context)
        else:
            ok, msg = enter_seamless_paint_mode(context)
        sc.wt_explorer.status_msg = msg
        self.report({"INFO" if ok else "WARNING"}, msg)
        return {"FINISHED" if ok else "CANCELLED"}


class WT_PT_HangarPanel(bpy.types.Panel):
    bl_label = "WT Hangar & Lighting"
    bl_idname = "WT_PT_hangar_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "WT Explorer"

    def draw(self, context):
        layout = self.layout
        p = context.scene.wt_explorer

        # --- 3D Hangar Import (Cached) ---
        box = layout.box()
        box.label(text="War Thunder 3D Hangar", icon="HOME")
        box.prop(p, "hangar_zone", text="")
        row = box.row(align=True)
        row.scale_y = 1.35
        op = row.operator("wt_explorer.import_hangar", text="Import War Thunder Hangar", icon="IMPORT")
        op.force_rebuild = False

        sub = box.row(align=True)
        op_reb = sub.operator("wt_explorer.import_hangar", text="Rebuild Cache", icon="FILE_REFRESH")
        op_reb.force_rebuild = True
        sub.operator("wt_explorer.remove_hangar", text="Remove", icon="TRASH")

        cache_file = _default_cache_root() / p.hangar_zone.lower() / "hangar.blend"
        box.label(
            text="Cache: Ready (instant load)" if cache_file.is_file() else "Cache: Not built yet (extracts from game)",
            icon="CHECKMARK" if cache_file.is_file() else "INFO",
        )

        # --- Lighting & Shading Only ---
        box_l = layout.box()
        box_l.label(text="Lighting & Shading Only", icon="WORLD")
        box_l.prop(p, "preset", text="")
        if p.preset == "HANGAR":
            box_l.prop(p, "vehicle_type", text="")
        box_l.prop(p, "flip_directx_g")
        box_l.prop(p, "restore_raw_smoothness")
        box_l.prop(p, "add_ground")
        box_l.prop(p, "add_camera")
        box_l.prop(p, "custom_sun")
        if p.custom_sun:
            box_l.prop(p, "sun_elev")
            box_l.prop(p, "sun_azim")

        row_l = box_l.row(align=True)
        row_l.scale_y = 1.25
        row_l.operator("wt_explorer.apply_lighting_only", icon="SHADING_RENDERED")
        box_l.operator("wt_explorer.calibrate_materials", icon="MATERIAL")

        # --- Seamless Texture Paint ---
        box_tp = layout.box()
        box_tp.label(text="Seamless Texture Paint", icon="BRUSH_DATA")
        box_tp.prop(p, "auto_seamless_paint")
        paint_on = _is_paint_proxy_active(context.scene)
        row_tp = box_tp.row(align=True)
        row_tp.scale_y = 1.2
        row_tp.operator(
            "wt_explorer.toggle_seamless_paint",
            text="Exit Paint Proxy (Restore Rig)" if paint_on else "Enter Seamless Paint Mode",
            icon="CHECKMARK" if paint_on else "TPAINT_HLT",
            depress=paint_on,
        )

        # --- Paths ---
        box_p = layout.box()
        box_p.label(text="Game & Tool Paths", icon="FILE_FOLDER")
        box_p.prop(p, "wt_game_dir", text="WT Game")
        box_p.prop(p, "wtx_repo_dir", text="WTX Tool")

        if p.status_msg:
            layout.label(text=p.status_msg, icon="INFO")


class WT_PT_AnimationsPanel(bpy.types.Panel):
    bl_label = "Vehicle Animation Sliders"
    bl_idname = "WT_PT_animations_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "WT Explorer"

    def draw(self, context):
        layout = self.layout
        sc = context.scene

        row = layout.row(align=True)
        row.scale_y = 1.25
        row.operator("wt_explorer.scan_animations", text="Scan Vehicle Animations", icon="ARMATURE_DATA")

        if not sc.wt_anim_clips:
            layout.label(text="Click 'Scan Vehicle Animations' after importing a .glb.", icon="INFO")
            return

        root_label = str(sc.get(_ANIM_ROOT_PROP) or _ANIM_STATE.get("root_name") or "")
        if root_label:
            layout.label(text=f"Vehicle: {root_label}", icon="OBJECT_DATA")

        box = layout.box()
        for it in sc.wt_anim_clips:
            r = box.row(align=True)
            split = r.split(factor=0.52, align=True)
            split.label(text=it.label or it.name)
            split.prop(it, "value", slider=True)

        ctrls = layout.row(align=True)
        op0 = ctrls.operator("wt_explorer.set_all_sliders", text="Reset All (0%)", icon="LOOP_BACK")
        op0.target_value = 0.0
        op1 = ctrls.operator("wt_explorer.set_all_sliders", text="Deploy All (100%)", icon="PLAY")
        op1.target_value = 1.0
        layout.operator("wt_explorer.restore_timeline", icon="TIME")


_CLASSES = (
    WT_AnimClipItem,
    WT_ExplorerProps,
    WT_OT_ImportHangar,
    WT_OT_RemoveHangar,
    WT_OT_ApplyLightingOnly,
    WT_OT_CalibrateMaterials,
    WT_OT_ScanAnimations,
    WT_OT_SetAllSliders,
    WT_OT_RestoreTimeline,
    WT_OT_ToggleSeamlessPaint,
    WT_PT_HangarPanel,
    WT_PT_AnimationsPanel,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.wt_explorer = bpy.props.PointerProperty(type=WT_ExplorerProps)
    bpy.types.Scene.wt_anim_clips = bpy.props.CollectionProperty(type=WT_AnimClipItem)
    _subscribe_workspace_watcher()
    if _on_blend_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_blend_load_post)


def unregister():
    try:
        if bpy.app.timers.is_registered(_sync_workspace_paint_mode):
            bpy.app.timers.unregister(_sync_workspace_paint_mode)
    except Exception:
        pass
    try:
        bpy.msgbus.clear_by_owner(_MSGBUS_OWNER)
    except Exception:
        pass
    if _on_blend_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_blend_load_post)
    if hasattr(bpy.types.Scene, "wt_anim_clips"):
        del bpy.types.Scene.wt_anim_clips
    if hasattr(bpy.types.Scene, "wt_explorer"):
        del bpy.types.Scene.wt_explorer
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    try:
        unregister()
    except Exception:
        pass
    register()
