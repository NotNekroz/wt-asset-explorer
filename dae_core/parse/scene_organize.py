"""
scene_organize.py - Organize exported GLB node hierarchies and OBJ group names into
clean, human-readable vehicle part categories (Main Body, Left Wing, Right Wing,
Landing Gear, Turret, Tracks, Suspension & Wheels, Engines, Weapons & Pylons, etc.).

Design invariants (verified against animations, weapon mounts, and mirrored roots):
  * GLB: every moved child keeps the EXACT same parent world transform (0.0000 drift,
    all .a2d animations and negative-det mirrors stay bit-for-bit intact).
  * GLB: orphan/collapsed placeholder nodes are pruned and every scene/children/animation/skin
    node index is remapped cleanly so Blender imports zero "Orphan Nodes".
  * GLB: renames the top `wt_mirror_z` node to the clean vehicle display name, unpacks static
    multi-category `tail_dm` / hull `root` wrappers, adds tidy sub-folders inside large groups
    (Engines, Armor & ERA, bone_turret), and collects unused empties under `Helpers & Emitters`.
  * OBJ: prefixes flat `g <part>` lines with `<Category>/<part>` (spaces -> `_`), leaving
    already-grouped paths (`internal_modules/...`) intact.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from pathlib import Path
from typing import Callable, Optional

Say = Callable[[str], None]

_ICON_STRIP_RE = re.compile(
    r"^[\s\u2400-\u27bf\u2900-\u2bff\u2e00-\u2e7f\ue000-\uf8ff\U0001f000-\U0001ffff]+"
)
_INLINE_PUA_RE = re.compile(r"[\ue000-\uf8ff]+")


def clean_display_name(name: str, fallback: str = "Vehicle") -> str:
    """Strip War Thunder symbol-font glyphs and collapse whitespace."""
    s = _INLINE_PUA_RE.sub("", str(name or ""))
    s = _ICON_STRIP_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or fallback


def _detect_kind(vehicle_type: Optional[str], grp_hint: str, sample_names: list[str]) -> str:
    """Return one of: 'tank', 'air', 'heli', 'ship'."""
    vt = (vehicle_type or "").lower()
    if "tank" in vt:
        return "tank"
    if "heli" in vt:
        return "heli"
    if "plane" in vt or "air" in vt:
        return "air"
    if "ship" in vt or "navy" in vt or "boat" in vt:
        return "ship"

    gh = (grp_hint or "").lower().replace("\\", "/")
    if "/tanks/" in gh:
        return "tank"
    if "heli" in gh:
        return "heli"
    if "/ships/" in gh or "/boats/" in gh:
        return "ship"
    if "/aircrafts/" in gh:
        return "air"

    joined = " ".join(n.lower() for n in sample_names)
    if any(k in joined for k in ("main_caliber", "superstructure", "auxiliary_caliber", "depth_charge", "tt_head")):
        return "ship"
    if any(k in joined for k in ("bone_turret", "bone_suspension", "track_l", "ex_era_")):
        return "tank"
    if any(k in joined for k in ("optic1_turret", "tail_rotor", "swashplate")) or (
        "prop01_1" in joined and "prop01_2" in joined and "wing_l" in joined
    ):
        return "heli"
    if any(k in joined for k in ("spar_l", "aileron", "flaperon", "airbrake", "nozzle1_", "gear_l_dm", "wing_l")):
        return "air"
    return "tank"


# ---------------------------------------------------------------------------
# Category ordering & rule tables per vehicle kind
# ---------------------------------------------------------------------------
_CATEGORY_ORDER: dict[str, list[str]] = {
    "air": [
        "Main Body",
        "Left Wing",
        "Right Wing",
        "Tail",
        "Landing Gear",
        "Engines",
        "Airbrakes",
        "Cockpit",
        "Weapons & Pylons",
        "Exterior & Details",
        "Helpers & Emitters",
    ],
    "heli": [
        "Main Body",
        "Rotors",
        "Left Wing",
        "Right Wing",
        "Tail",
        "Landing Gear",
        "Engines",
        "Cockpit",
        "Turrets & Optics",
        "Weapons & Pylons",
        "Exterior & Details",
        "Helpers & Emitters",
    ],
    "tank": [
        "Main Body",
        "Turret",
        "Tracks",
        "Suspension & Wheels",
        "Armor & ERA",
        "Hatches & Exterior",
        "Helpers & Emitters",
    ],
    "ship": [
        "Hull",
        "Superstructure",
        "Main Armament",
        "Secondary & AA Armament",
        "Torpedoes & Depth Charges",
        "Sensors & Fire Control",
        "Propulsion & Steering",
        "Armor",
        "Deck Equipment & Flags",
        "Helpers & Emitters",
    ],
}

_RULES_AIR: list[tuple[str, re.Pattern]] = [
    ("Landing Gear", re.compile(
        r"(?:^|_)(?:gear|wheel|maingear|nosegear|tailgear|strut|skid|pontoon|float\d)"
    )),
    ("Left Wing", re.compile(
        r"(?:^|_)(?:wing\d*_l|spar\d*_l|flap\d*_l|flaperon_l|aileron\d*_l|slat\d*_l|spoiler\d*_l|wingtip_l|wingcontrol_l)"
    )),
    ("Right Wing", re.compile(
        r"(?:^|_)(?:wing\d*_r|spar\d*_r|flap\d*_r|flaperon_r|aileron\d*_r|slat\d*_r|spoiler\d*_r|wingtip_r|wingcontrol_r)"
    )),
    ("Tail", re.compile(
        r"(?:^|_)(?:tail|fin\d*|rudder|elevator|stab|keel|vstab|hstab|hook|_cliphookroot)(?:$|_|\d)"
    )),
    ("Airbrakes", re.compile(
        r"(?:^|_)(?:airbrake|speedbrake|brake_[lr]|dragchute|chute|parachut)"
    )),
    ("Cockpit", re.compile(
        r"(?:^|_)(?:cockpit|blister|canopy|pilot|gunner|seat|stick|throttle|hud|mfd|collimator|glass|windscreen|headrest|eject)"
    )),
    ("Engines", re.compile(
        r"(?:^|_)(?:engine|nozzle|prop\d|spinner|radiator|oilcooler|oil\d|cooler|turbine|afterburner|exhaust|intake_cone|cowl_flap|supercharger|blind\d)"
    )),
    ("Weapons & Pylons", re.compile(
        r"(?:^|_)(?:pylon|launcher|rack|pod|bomb|rocket|missile|gun|cannon|mg\d|turret|tank\d|ptb|drop_tank|fuel_tank|fueltank|"
        r"lau[_0-9]|mer[_0-9]|ter[_0-9]|bru[_0-9]|apu[_0-9]|aku[_0-9]|bd3[_0-9]|bol[_0-9]|sniper|litening|lantirn|tgp|atp|optic|radar|flare|chaff|countermeasure|"
        r"aim\d|r_\d|kh_\d|agm|gbu|mk\d|fab_|ofab|kab_|m61|vulcan|aden|defa|gsh|ns_|nr_|shvak|hispano|browning|ffar|hydra|crv7|matra|brimstone|s_\d)"
    )),
    ("Main Body", re.compile(
        r"(?:^|_)(?:fuse|fuselage|body|hull|root|@root|nose|intake|spine|cowling|bay|bomb_bay|hatch|door|belly|cover|radar_cone|radome)"
    )),
]

_RULES_HELI: list[tuple[str, re.Pattern]] = [
    ("Rotors", re.compile(r"(?:^|_)(?:prop\d|rotor|swashplate|blade)")),
    ("Landing Gear", re.compile(r"(?:^|_)(?:gear|wheel|skid|strut)")),
    ("Left Wing", re.compile(r"(?:^|_)(?:wing\d*_l|spar\d*_l|stub_l)")),
    ("Right Wing", re.compile(r"(?:^|_)(?:wing\d*_r|spar\d*_r|stub_r)")),
    ("Tail", re.compile(r"(?:^|_)(?:tail|fin\d*|rudder|elevator|stab|boom)")),
    ("Cockpit", re.compile(r"(?:^|_)(?:cockpit|blister|canopy|pilot|gunner|seat|stick|throttle|door|glass|mfd|hud)")),
    ("Turrets & Optics", re.compile(r"(?:^|_)(?:turret|gun\d|cannon|optic|radar|flir|tads|pnvs|shkval|goes|target)")),
    ("Engines", re.compile(r"(?:^|_)(?:engine|nozzle|exhaust|turbine|hirss|evu|radiator)")),
    ("Weapons & Pylons", re.compile(
        r"(?:^|_)(?:pylon|launcher|rack|pod|bomb|rocket|missile|flare|chaff|adase|lipa|atgm|hellfire|vikhr|vyihr|ataka|stinger|igla|hydra|ffar|s_\d|martlet|tank|apu[_0-9]|tpk|lau[_0-9]|bd3[_0-9])"
    )),
    ("Main Body", re.compile(r"(?:^|_)(?:fuse|fuselage|body|hull|root|@root|nose|cover|hatch)")),
]

_RULES_TANK: list[tuple[str, re.Pattern]] = [
    ("Tracks", re.compile(r"(?:^|_)(?:track_[lr]|phx_track|bone_phx_track)")),
    ("Main Body", re.compile(
        r"^(?:root|@root|body(?:_\d+)?|hull(?:_\d+)?|chassis|cabin|cab|frame|breakwater|bone_breakwater|roll_engine)(?:_mesh)?$"
    )),
    ("Suspension & Wheels", re.compile(
        r"(?:^|_)(?:suspension|wheel|roll\d|bone_roll|idler|sprocket|axle|bogie|steering|torsion|shock|damper|drive_wheel)"
    )),
    ("Turret", re.compile(
        r"(?:^|_)(?:turret|gun|barrel|breech|mantlet|mask|piston|mg_|mg\d|machinegun|coax|radar|optic|sight|rangefinder|"
        r"grenade|smoke_grenade|launcher|atgm|missile|rocket|cannon|autoloader|cupola|commander|gunner|loader)"
    )),
    ("Armor & ERA", re.compile(
        r"(?:^|_)(?:ex_armor|ex_era|armor|era_|skirt|shield|screen|cage|slat|composite|dozer|blade|appliqué|applique|addon)"
    )),
    ("Hatches & Exterior", re.compile(
        r"(?:^|_)(?:hatch|door|ex_decor|ex_lantern|lantern|light|headlight|antenna|net|camo|shovel|log|spare|fuel|jerrycan|"
        r"exhaust|muffler|mirror|wiper|fender|mudguard|tow|hook|box|stowage|rack|snorkel|radiator|grille|engine_deck)"
    )),
]

_RULES_SHIP_WITH_MAIN_CALIBER: list[tuple[str, re.Pattern]] = [
    ("Secondary & AA Armament", re.compile(
        r"(?:^|_)(?:auxiliary_caliber|aux_|aa_turret|aa_gun|aa_|mg_|mgun)|^turret_\d"
    )),
    ("Main Armament", re.compile(r"(?:^|_)(?:main_caliber|gun_barrel|gun_mask)")),
    ("Torpedoes & Depth Charges", re.compile(r"(?:^|_)(?:tt_|torpedo|depth_charge|mine|mortar|hedgehog|rocket|bomb)")),
    ("Sensors & Fire Control", re.compile(r"(?:^|_)(?:radar|fire_director|rangefinder|director|optic|antenna|searchlight|sonar)")),
    ("Propulsion & Steering", re.compile(r"(?:^|_)(?:propeller|rudder|shaft|screw)")),
    ("Superstructure", re.compile(r"(?:^|_)(?:superstructure|bridge|funnel|chimney|mast|tower|conning|catapult|crane|hangar)")),
    ("Armor", re.compile(r"(?:^|_)(?:ex_armor|armor|bulge|shield)")),
    ("Hull", re.compile(r"^(?:body|hull|root|@root|bow|stern|deck|keel|framing).*")),
    ("Deck Equipment & Flags", re.compile(
        r"(?:^|_)(?:ex_decor|hatch|flag|boat|lifeboat|raft|anchor|chain|railing|cable|winch|bitts|vent|lantern|light|davits|cover|holder)"
    )),
]

_RULES_SHIP_PLAIN: list[tuple[str, re.Pattern]] = [
    ("Secondary & AA Armament", re.compile(r"(?:^|_)(?:auxiliary_caliber|aux_|aa_turret|aa_gun|aa_|mg_|mgun)")),
    ("Main Armament", re.compile(r"(?:^|_)(?:main_caliber|gun_barrel|gun_mask|turret_\d)")),
    *_RULES_SHIP_WITH_MAIN_CALIBER[2:],
]

_FALLBACK_BY_KIND = {
    "air": "Exterior & Details",
    "heli": "Exterior & Details",
    "tank": "Hatches & Exterior",
    "ship": "Deck Equipment & Flags",
}

# Sub-grouping rules for large flat categories
_SUBGROUP_ENGINES_AIR: list[tuple[str, re.Pattern]] = [
    ("Nozzles", re.compile(r"(?:^|_)nozzle")),
    ("Intakes", re.compile(r"(?:^|_)(?:blind\d|intake)")),
    ("Radiators", re.compile(r"(?:^|_)(?:radiator|oilcooler|cooler)")),
    ("Turbines & Props", re.compile(r"(?:^|_)(?:engine\d|prop\d|turbine|spinner|afterburner|exhaust)")),
]

_SUBGROUP_ARMOR_TANK: list[tuple[str, re.Pattern]] = [
    ("ERA", re.compile(r"(?:^|_)(?:ex_era|era_)")),
    ("Left Armor & Skirts", re.compile(r"(?:_l(?:_|$|\d))")),
    ("Right Armor & Skirts", re.compile(r"(?:_r(?:_|$|\d))")),
    ("Hull Armor", re.compile(r".")),
]

_SUBGROUP_TURRET_TANK: list[tuple[str, re.Pattern]] = [
    ("Gun & Mantlet", re.compile(r"(?:^|_)(?:bone_gun|gun_|gun\d|barrel|breech|mantlet|mask|piston|autoloader|ammo)")),
    ("Machine Guns", re.compile(r"(?:^|_)(?:bone_mg|mg_|mg\d|machinegun|coax)")),
    ("Turret ERA", re.compile(r"(?:^|_)(?:ex_era|era_)")),
    ("Turret Armor", re.compile(r"(?:^|_)(?:ex_armor|armor|shield|screen|cage|slat|composite)")),
    ("Turret Hatches & Optics", re.compile(
        r"(?:^|_)(?:hatch|optic|sight|radar|rangefinder|lantern|light|antenna|grenade|smoke|ex_decor|cupola|net|camo|skin)"
    )),
    ("Turret Body", re.compile(r".")),
]

_HARDPOINT_HELPER_RE = re.compile(
    r"(?:^|_)(?:aim|r_\d|kh_\d|agm|gbu|mk\d|\d+lb|fab|ofab|kab|bomb|rocket|missile|pylon|launcher|pod|ter|mer|lau|bru|apu|aku|tpk|drop_tank|ptb|b13_|s_\d|9m\d|ffar|hydra|crv7|hellfire|stinger|igla|bone_bomb)"
)


def classify_part(
    name: str,
    kind: str,
    child_names: Optional[list[str]] = None,
    ship_has_main_caliber: bool = False,
) -> str:
    """Map a part name (and optionally its mesh-bearing child names) to a category label."""
    if kind == "ship":
        rules = _RULES_SHIP_WITH_MAIN_CALIBER if ship_has_main_caliber else _RULES_SHIP_PLAIN
    elif kind == "air":
        rules = _RULES_AIR
    elif kind == "heli":
        rules = _RULES_HELI
    else:
        rules = _RULES_TANK

    candidates = [name or ""]
    if child_names:
        candidates.extend(child_names)

    for raw in candidates:
        low = raw.strip().lower()
        if not low:
            continue
        for cat, rx in rules:
            if rx.search(low):
                return cat
    return _FALLBACK_BY_KIND.get(kind, "Exterior & Details")


# ---------------------------------------------------------------------------
# GLB helpers
# ---------------------------------------------------------------------------
def _is_identity_node(nd: dict) -> bool:
    if "matrix" in nd:
        m = nd["matrix"]
        ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        return all(abs(float(a) - b) < 1e-6 for a, b in zip(m, ident))
    t = nd.get("translation")
    if t and any(abs(float(v)) > 1e-6 for v in t):
        return False
    r = nd.get("rotation")
    if r and (any(abs(float(v)) > 1e-6 for v in r[:3]) or abs(abs(float(r[3])) - 1.0) > 1e-6):
        return False
    s = nd.get("scale")
    if s and any(abs(float(v) - 1.0) > 1e-6 for v in s):
        return False
    return True


def _copy_transform(src: dict, dst: dict) -> None:
    for k in ("matrix", "translation", "rotation", "scale"):
        if k in src:
            dst[k] = list(src[k])


def _make_group_node(
    nodes: list[dict],
    title: str,
    entries: list[tuple[int, Optional[int]]],
    src_labels: Optional[dict[int, str]] = None,
) -> int:
    """Create a folder node named `title` containing `entries = [(node_idx, transform_src_or_None), ...]`,
    preserving each child's exact parent transform."""
    by_src: "OrderedDict[Optional[int], list[int]]" = OrderedDict()
    for ni, src in entries:
        by_src.setdefault(src, []).append(ni)

    if len(by_src) == 1:
        only_src, ch_list = next(iter(by_src.items()))
        nd: dict = {"name": title, "children": ch_list}
        if only_src is not None:
            _copy_transform(nodes[only_src], nd)
        idx = len(nodes)
        nodes.append(nd)
        return idx

    direct_ch = list(by_src.pop(None, []))
    for src, ch_list in by_src.items():
        tag = (src_labels or {}).get(src) or (nodes[src].get("name") or "Frame")
        sub_nd: dict = {"name": f"{title} ({tag})", "children": ch_list}
        _copy_transform(nodes[src], sub_nd)
        sub_idx = len(nodes)
        nodes.append(sub_nd)
        direct_ch.append(sub_idx)
    idx = len(nodes)
    nodes.append({"name": title, "children": direct_ch})
    return idx


def _subdivide_entries(
    nodes: list[dict],
    entries: list[tuple[int, Optional[int]]],
    sub_rules: list[tuple[str, re.Pattern]],
    min_items: int = 10,
) -> Optional["OrderedDict[str, list[tuple[int, Optional[int]]]]"]:
    """Partition `entries` into sub-buckets if there are enough items and >= 2 distinct buckets."""
    if len(entries) < min_items:
        return None
    buckets: "OrderedDict[str, list[tuple[int, Optional[int]]]]" = OrderedDict((lbl, []) for lbl, _ in sub_rules)
    other: list[tuple[int, Optional[int]]] = []
    for ni, src in entries:
        low = (nodes[ni].get("name") or "").strip().lower()
        placed = False
        for lbl, rx in sub_rules:
            if rx.search(low):
                buckets[lbl].append((ni, src))
                placed = True
                break
        if not placed:
            other.append((ni, src))
    out: "OrderedDict[str, list[tuple[int, Optional[int]]]]" = OrderedDict(
        (lbl, lst) for lbl, lst in buckets.items() if lst
    )
    if other:
        out["Other"] = other
    return out if len(out) >= 2 else None


def _prune_orphan_nodes(js: dict) -> None:
    """Remove unreferenced nodes from `js["nodes"]` and remap all scene/child/animation/skin indices
    so Blender does not create an 'Orphan Nodes' collection."""
    nodes: list[dict] = js.get("nodes") or []
    scenes = js.get("scenes") or []
    if not nodes or not scenes:
        return

    reachable: set[int] = set()
    stack: list[int] = []
    for sc in scenes:
        stack.extend(sc.get("nodes") or ())
    for sk in js.get("skins") or ():
        stack.extend(sk.get("joints") or ())
        if isinstance(sk.get("skeleton"), int):
            stack.append(sk["skeleton"])

    while stack:
        idx = stack.pop()
        if idx in reachable or not (0 <= idx < len(nodes)):
            continue
        reachable.add(idx)
        stack.extend(nodes[idx].get("children") or ())

    if len(reachable) == len(nodes):
        return

    old_to_new: dict[int, int] = {}
    new_nodes: list[dict] = []
    for old_i, nd in enumerate(nodes):
        if old_i in reachable:
            old_to_new[old_i] = len(new_nodes)
            new_nodes.append(nd)

    for nd in new_nodes:
        if "children" in nd:
            nd["children"] = [old_to_new[c] for c in nd["children"] if c in old_to_new]
            if not nd["children"]:
                del nd["children"]

    for sc in scenes:
        if "nodes" in sc:
            sc["nodes"] = [old_to_new[r] for r in sc["nodes"] if r in old_to_new]

    for anim in js.get("animations") or ():
        new_ch = []
        for ch in anim.get("channels") or ():
            tgt = ch.get("target")
            if isinstance(tgt, dict) and isinstance(tgt.get("node"), int):
                if tgt["node"] in old_to_new:
                    tgt["node"] = old_to_new[tgt["node"]]
                    new_ch.append(ch)
            else:
                new_ch.append(ch)
        anim["channels"] = new_ch

    for sk in js.get("skins") or ():
        if "joints" in sk:
            sk["joints"] = [old_to_new[j] for j in sk["joints"] if j in old_to_new]
        if isinstance(sk.get("skeleton"), int) and sk["skeleton"] in old_to_new:
            sk["skeleton"] = old_to_new[sk["skeleton"]]

    js["nodes"] = new_nodes


def _fix_negative_det_skins(js: dict, binb: bytearray) -> None:
    """Ensure every glTF skin's root joint sits under a positive-determinant Armature parent.

    When a skin's root joint (e.g. `bone_turret`) sits under `wt_mirror_z` (det = -1), Blender creates
    the Armature object at that parent with det = -1, giving all skinned meshes negative determinant and
    red backfacing. Pushing S = diag(1, 1, -1) into/above the root joint's parent, left-multiplying the
    root joint's local transform and its animation T/R/S channels by S, negating Z on the skinned mesh
    vertices (recomputing outward smooth_normals), and right-multiplying IBMs by S yields:
      * exact same world pose at every animation frame,
      * det_world = +1.0 and positive local volume on every skinned mesh,
      * outward normals without relying on negative-det hacks.
    """
    skins = js.get("skins") or []
    nodes = js.get("nodes") or []
    if not skins or not nodes or not binb:
        return

    import copy
    import numpy as np

    try:
        from parse.a2d_anim import (
            _build_rest_pose,
            _decompose_mat3,
            _mats_trs,
            _trs_to_mat4_batch,
        )
        from parse.smooth_normals import smooth_normals
    except ImportError:
        from a2d_anim import (
            _build_rest_pose,
            _decompose_mat3,
            _mats_trs,
            _trs_to_mat4_batch,
        )
        from smooth_normals import smooth_normals

    S4 = np.diag([1.0, 1.0, -1.0, 1.0])
    S3 = np.diag([1.0, 1.0, -1.0])

    parent, rest_t, rest_r, rest_s, local_m, world_m = _build_rest_pose(nodes)

    all_joints: set[int] = set()
    for sk in skins:
        all_joints.update(sk.get("joints") or ())
        if isinstance(sk.get("skeleton"), int):
            all_joints.add(sk["skeleton"])

    def _root_joint_of(idx: int) -> int:
        cur = idx
        top = idx
        seen: set[int] = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            if cur in all_joints:
                top = cur
            cur = parent[cur] if 0 <= cur < len(parent) else None
        return top

    root_joints: set[int] = {_root_joint_of(j) for j in all_joints if 0 <= j < len(nodes)}
    flipped_roots: set[int] = set()
    for jr in root_joints:
        p = parent[jr]
        wp_det = float(np.linalg.det(world_m[p][:3, :3])) if p is not None else 1.0
        if wp_det < 0.0:
            flipped_roots.add(jr)
    if not flipped_roots:
        return

    anim_nodes: set[int] = set()
    for anim in js.get("animations") or ():
        for ch in anim.get("channels") or ():
            ni = (ch.get("target") or {}).get("node")
            if isinstance(ni, int):
                anim_nodes.add(ni)

    def _append_bin(data: bytes) -> int:
        while len(binb) % 4:
            binb.append(0)
        off = len(binb)
        binb.extend(data)
        return off

    def _add_accessor(arr: np.ndarray, comp_type: int, typ: str, target: Optional[int] = None, with_bounds: bool = False) -> int:
        raw = np.ascontiguousarray(arr)
        off = _append_bin(raw.tobytes())
        bv: dict = {"buffer": 0, "byteOffset": off, "byteLength": int(raw.nbytes)}
        if target is not None:
            bv["target"] = target
        bv_i = len(js.setdefault("bufferViews", []))
        js["bufferViews"].append(bv)
        acc: dict = {"bufferView": bv_i, "componentType": comp_type, "count": int(len(raw)), "type": typ}
        if with_bounds and len(raw) > 0:
            acc["min"] = np.atleast_1d(raw.min(axis=0)).tolist()
            acc["max"] = np.atleast_1d(raw.max(axis=0)).tolist()
        acc_i = len(js.setdefault("accessors", []))
        js["accessors"].append(acc)
        return acc_i

    _COMP_DT = {5120: ("<i1", 1), 5121: ("<u1", 1), 5122: ("<i2", 2), 5123: ("<u2", 2), 5125: ("<u4", 4), 5126: ("<f4", 4)}
    _TYPE_N = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

    def _read_acc(acc_i: int) -> Optional[np.ndarray]:
        acc = js["accessors"][acc_i]
        ct = acc.get("componentType")
        typ = acc.get("type")
        if ct not in _COMP_DT or typ not in _TYPE_N or "bufferView" not in acc:
            return None
        dt, esz = _COMP_DT[ct]
        nc = _TYPE_N[typ]
        cnt = int(acc["count"])
        bv = js["bufferViews"][acc["bufferView"]]
        base = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        row_bytes = esz * nc
        stride = int(bv.get("byteStride") or row_bytes)
        if stride == row_bytes:
            raw = bytes(binb[base : base + cnt * row_bytes])
            if len(raw) != cnt * row_bytes:
                return None
            arr = np.frombuffer(raw, dtype=dt).copy()
        else:
            arr = np.empty(cnt * nc, dtype=dt)
            for k in range(cnt):
                o = base + k * stride
                arr[k * nc : (k + 1) * nc] = np.frombuffer(binb[o : o + row_bytes], dtype=dt)
        return arr.reshape((cnt, nc)) if nc > 1 else arr

    def _set_node_trs_from_mat4(nd: dict, M: np.ndarray) -> None:
        nd.pop("matrix", None)
        q, sc = _decompose_mat3(M[:3, :3])
        nd["translation"] = [float(v) for v in M[:3, 3]]
        nd["rotation"] = [float(v) for v in q]
        nd["scale"] = [float(v) for v in sc]

    # 1. Push S = diag(1, 1, -1) into/above each flipped root joint's parent and left-multiply root joint + its anims
    scenes = js.get("scenes") or []
    scene_roots = scenes[js.get("scene", 0)].get("nodes") if scenes else None

    for jr in sorted(flipped_roots):
        p = parent[jr]
        p_nd = nodes[p] if p is not None else None
        can_absorb_in_parent = (
            p_nd is not None
            and "mesh" not in p_nd
            and p not in anim_nodes
            and p not in all_joints
            and all((c == jr or "skin" in nodes[c]) for c in (p_nd.get("children") or ()))
        )
        if can_absorb_in_parent:
            _set_node_trs_from_mat4(p_nd, local_m[p] @ S4)
        else:
            wrap_idx = len(nodes)
            wrap_name = f"{nodes[jr].get('name') or 'armature'}_frame"
            nodes.append({"name": wrap_name, "scale": [1.0, 1.0, -1.0], "children": [jr]})
            if p_nd is not None:
                p_nd["children"] = [wrap_idx if c == jr else c for c in (p_nd.get("children") or ())]
            elif scene_roots is not None:
                scenes[js.get("scene", 0)]["nodes"] = [wrap_idx if c == jr else c for c in scene_roots]

        # Left-multiply jr's static local transform by S
        L_old = local_m[jr]
        L_new = S4 @ L_old
        _set_node_trs_from_mat4(nodes[jr], L_new)
        new_q_rest, new_s_rest = _decompose_mat3(L_new[:3, :3])

        # Left-multiply any animation channels targeting jr by S
        for anim in js.get("animations") or ():
            samplers = anim.get("samplers") or []
            channels = anim.get("channels") or []
            by_path: dict[str, tuple[int, dict]] = {}
            for ci, ch in enumerate(channels):
                tgt = ch.get("target") or {}
                if tgt.get("node") == jr and tgt.get("path") in ("translation", "rotation", "scale"):
                    by_path[tgt["path"]] = (ci, ch)
            if not by_path:
                continue

            if "translation" in by_path:
                _, ch_t = by_path["translation"]
                smp_t = samplers[ch_t["sampler"]]
                arr_t = _read_acc(smp_t["output"])
                if arr_t is not None and arr_t.ndim == 2 and arr_t.shape[1] == 3:
                    arr_t = arr_t.astype(np.float32, copy=True)
                    arr_t[:, 2] *= -1.0
                    smp_t["output"] = _add_accessor(arr_t, 5126, "VEC3")

            has_r = "rotation" in by_path
            has_s = "scale" in by_path
            if has_r or has_s:
                smp_r = samplers[by_path["rotation"][1]["sampler"]] if has_r else None
                smp_s = samplers[by_path["scale"][1]["sampler"]] if has_s else None
                arr_r = _read_acc(smp_r["output"]) if smp_r is not None else None
                arr_s = _read_acc(smp_s["output"]) if smp_s is not None else None
                if arr_r is not None and arr_s is not None and len(arr_r) != len(arr_s):
                    # Different keyframe counts: interpolate on rotation timestamps
                    t_r = _read_acc(smp_r["input"])
                    t_s = _read_acc(smp_s["input"])
                    if t_r is not None and t_s is not None:
                        arr_s = np.column_stack([np.interp(t_r, t_s, arr_s[:, k]) for k in range(3)])
                nf = len(arr_r) if arr_r is not None else (len(arr_s) if arr_s is not None else 0)
                if nf > 0:
                    R_in = arr_r.astype(np.float64) if arr_r is not None else np.broadcast_to(rest_r[jr], (nf, 4))
                    S_in = arr_s.astype(np.float64) if arr_s is not None else np.broadcast_to(rest_s[jr], (nf, 3))
                    T_zero = np.zeros((nf, 3), dtype=np.float64)
                    M_old = _trs_to_mat4_batch(T_zero, R_in, S_in)[:, :3, :3]
                    M_new = S3[None, :, :] @ M_old
                    q_new, s_new = _mats_trs(M_new)
                    if smp_r is not None:
                        smp_r["output"] = _add_accessor(q_new.astype("<f4"), 5126, "VEC4")
                    elif float(np.max(np.abs(q_new - new_q_rest[None, :]))) > 1e-5:
                        in_acc = smp_s["input"]
                        samplers.append({"input": in_acc, "output": _add_accessor(q_new.astype("<f4"), 5126, "VEC4"), "interpolation": "LINEAR"})
                        channels.append({"sampler": len(samplers) - 1, "target": {"node": jr, "path": "rotation"}})
                    if smp_s is not None:
                        smp_s["output"] = _add_accessor(s_new.astype("<f4"), 5126, "VEC3")
                    elif float(np.max(np.abs(s_new - new_s_rest[None, :]))) > 1e-5:
                        in_acc = smp_r["input"]
                        samplers.append({"input": in_acc, "output": _add_accessor(s_new.astype("<f4"), 5126, "VEC3"), "interpolation": "LINEAR"})
                        channels.append({"sampler": len(samplers) - 1, "target": {"node": jr, "path": "scale"}})

    # 2. Identify every skin belonging to a flipped root joint
    affected_skins: set[int] = set()
    for si, sk in enumerate(skins):
        jlist = sk.get("joints") or ()
        skel_j = sk.get("skeleton")
        sample_j = skel_j if isinstance(skel_j, int) else (jlist[0] if jlist else None)
        if sample_j is not None and _root_joint_of(sample_j) in flipped_roots:
            affected_skins.add(si)

    # Right-multiply every affected skin's IBMs by S = diag(1, 1, -1, 1)
    fixed_ibms: dict[int, int] = {}
    for si in sorted(affected_skins):
        sk = skins[si]
        ibm_i = sk.get("inverseBindMatrices")
        if ibm_i is None:
            continue
        if ibm_i not in fixed_ibms:
            arr = _read_acc(ibm_i)
            if arr is not None and arr.ndim == 2 and arr.shape[1] == 16:
                cnt = len(arr)
                M_row = arr.reshape(cnt, 4, 4).transpose(0, 2, 1).astype(np.float64)
                M_row[:, :, 2] *= -1.0
                out_ibm = np.ascontiguousarray(M_row.transpose(0, 2, 1).reshape(cnt, 16), dtype="<f4")
                fixed_ibms[ibm_i] = _add_accessor(out_ibm, 5126, "MAT4")
            else:
                fixed_ibms[ibm_i] = ibm_i
        sk["inverseBindMatrices"] = fixed_ibms[ibm_i]

    # 3. Transform vertices by S (z -> -z) and recompute outward smooth_normals on every affected skinned mesh
    affected_meshes: set[int] = set()
    other_meshes: set[int] = set()
    for nd in nodes:
        if "mesh" not in nd:
            continue
        mi = nd["mesh"]
        if nd.get("skin") in affected_skins:
            affected_meshes.add(mi)
        else:
            other_meshes.add(mi)

    meshes = js.get("meshes") or []
    other_accs: set[int] = set()
    for mi in other_meshes:
        if 0 <= mi < len(meshes):
            for pr in meshes[mi].get("primitives") or ():
                for ai in (pr.get("attributes") or {}).values():
                    other_accs.add(ai)

    pos_remap: dict[int, int] = {}
    nrm_remap: dict[int, int] = {}
    pos_arrays: dict[int, np.ndarray] = {}

    for mi in sorted(affected_meshes):
        if not (0 <= mi < len(meshes)):
            continue
        mesh = meshes[mi]
        # Group primitives by (pos_acc, nrm_acc) so smooth_normals sees all triangles of the mesh
        groups: dict[tuple[int, Optional[int]], list[dict]] = {}
        for pr in mesh.get("primitives") or ():
            attrs = pr.get("attributes") or {}
            if "POSITION" not in attrs:
                continue
            groups.setdefault((attrs["POSITION"], attrs.get("NORMAL")), []).append(pr)

        for (pos_i, nrm_i), prims in groups.items():
            if pos_i not in pos_remap:
                verts = _read_acc(pos_i)
                if verts is None or verts.ndim != 2 or verts.shape[1] != 3:
                    pos_remap[pos_i] = pos_i
                    continue
                verts = np.ascontiguousarray(verts, dtype="<f4")
                verts[:, 2] *= -1.0
                pos_arrays[pos_i] = verts
                acc = js["accessors"][pos_i]
                bv = js["bufferViews"][acc["bufferView"]]
                stride = int(bv.get("byteStride") or 12)
                if pos_i not in other_accs and stride == 12:
                    base = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
                    raw = verts.tobytes()
                    binb[base : base + len(raw)] = raw
                    acc["min"] = verts.min(axis=0).tolist()
                    acc["max"] = verts.max(axis=0).tolist()
                    pos_remap[pos_i] = pos_i
                else:
                    pos_remap[pos_i] = _add_accessor(verts, 5126, "VEC3", target=34962, with_bounds=True)

            verts_new = pos_arrays.get(pos_i)
            if nrm_i is not None and verts_new is not None and nrm_i not in nrm_remap:
                idx_parts = []
                for pr in prims:
                    if pr.get("mode", 4) != 4:
                        continue
                    if "indices" in pr:
                        idx_arr = _read_acc(pr["indices"])
                        if idx_arr is not None:
                            idx_parts.append(idx_arr.astype(np.int64).ravel())
                    else:
                        idx_parts.append(np.arange(len(verts_new), dtype=np.int64))
                if idx_parts:
                    all_idx = np.concatenate(idx_parts)
                    if len(all_idx) >= 3:
                        all_idx = all_idx[: (len(all_idx) // 3) * 3]
                        norms = smooth_normals(verts_new, all_idx)
                        acc_n = js["accessors"][nrm_i]
                        bv_n = js["bufferViews"][acc_n["bufferView"]]
                        stride_n = int(bv_n.get("byteStride") or 12)
                        if nrm_i not in other_accs and stride_n == 12 and len(norms) == int(acc_n["count"]):
                            base_n = int(bv_n.get("byteOffset", 0)) + int(acc_n.get("byteOffset", 0))
                            raw_n = norms.tobytes()
                            binb[base_n : base_n + len(raw_n)] = raw_n
                            nrm_remap[nrm_i] = nrm_i
                        else:
                            nrm_remap[nrm_i] = _add_accessor(norms, 5126, "VEC3", target=34962)

            for pr in prims:
                attrs = pr["attributes"]
                attrs["POSITION"] = pos_remap[pos_i]
                if nrm_i is not None and nrm_i in nrm_remap:
                    attrs["NORMAL"] = nrm_remap[nrm_i]

    if js.get("buffers"):
        js["buffers"][0]["byteLength"] = len(binb)


# ---------------------------------------------------------------------------
# GLB organizer
# ---------------------------------------------------------------------------
def organize_glb(
    glb_path: Path,
    vehicle_name: Optional[str] = None,
    vehicle_type: Optional[str] = None,
    grp_hint: str = "",
    say: Say = lambda _s: None,
) -> int:
    """Re-organize a finished vehicle GLB in place into clean category folders under `<vehicle_name>`.
    Returns the number of category folders created (0 if skipped, e.g. tiny weapon models)."""
    from parse.a2d_anim import read_glb, write_glb

    glb_path = Path(glb_path)
    js, binb = read_glb(glb_path)
    nodes: list[dict] = js.get("nodes") or []
    scenes = js.get("scenes") or []
    if not nodes or not scenes:
        return 0

    scene = scenes[js.get("scene", 0)]
    scene_roots: list[int] = list(scene.get("nodes") or [])
    if not scene_roots:
        return 0

    mirror_idx = next((r for r in scene_roots if nodes[r].get("name") == "wt_mirror_z"), None)
    if mirror_idx is None:
        return 0

    # Trim stray trailing/leading whitespace on node names (safe: glTF animations target indices, not names)
    for nd in nodes:
        nm = nd.get("name")
        if isinstance(nm, str):
            stripped = nm.strip()
            if stripped != nm:
                nd["name"] = stripped

    display_name = clean_display_name(vehicle_name or glb_path.stem, fallback=glb_path.stem)
    nodes[mirror_idx]["name"] = display_name

    for r in scene_roots:
        if r != mirror_idx and nodes[r].get("name") == "internal_modules":
            nodes[r]["name"] = "Internal Modules"

    anim_nodes: set[int] = set()
    for anim in js.get("animations") or ():
        for ch in anim.get("channels") or ():
            ni = (ch.get("target") or {}).get("node")
            if isinstance(ni, int):
                anim_nodes.add(ni)

    skin_nodes: set[int] = set()
    for sk in js.get("skins") or ():
        for j in sk.get("joints") or ():
            skin_nodes.add(j)
        if isinstance(sk.get("skeleton"), int):
            skin_nodes.add(sk["skeleton"])

    n_orig = len(nodes)
    active_sub = [False] * n_orig
    visited = [False] * n_orig

    def compute_active(idx: int) -> bool:
        if visited[idx]:
            return active_sub[idx]
        visited[idx] = True
        nd = nodes[idx]
        act = ("mesh" in nd) or (idx in anim_nodes) or (idx in skin_nodes)
        for c in nd.get("children") or ():
            if 0 <= c < n_orig and compute_active(c):
                act = True
        active_sub[idx] = act
        return act

    skin_sub = [False] * n_orig
    skin_vis = [False] * n_orig

    def compute_skin_sub(idx: int) -> bool:
        if skin_vis[idx]:
            return skin_sub[idx]
        skin_vis[idx] = True
        has_sk = idx in skin_nodes
        for c in nodes[idx].get("children") or ():
            if 0 <= c < n_orig and compute_skin_sub(c):
                has_sk = True
        skin_sub[idx] = has_sk
        return has_sk

    for r in scene_roots:
        compute_active(r)
        compute_skin_sub(r)

    def _finish_glb() -> None:
        _fix_negative_det_skins(js, binb)
        _prune_orphan_nodes(js)
        write_glb(glb_path, js, binb)

    def collect_mesh_names(idx: int, limit: int = 8) -> list[str]:
        out: list[str] = []
        stack = [idx]
        seen = set()
        while stack and len(out) < limit:
            cur = stack.pop(0)
            if cur in seen or not (0 <= cur < n_orig):
                continue
            seen.add(cur)
            nd = nodes[cur]
            if "mesh" in nd and nd.get("name"):
                out.append(nd["name"])
            stack.extend(nd.get("children") or ())
        return out

    mirror_children = list(nodes[mirror_idx].get("children") or [])
    if len(mirror_children) != 1:
        _finish_glb()
        return 0

    skel_root = mirror_children[0]
    sr_node = nodes[skel_root]
    sr_children = list(sr_node.get("children") or [])

    total_meshes = sum(1 for i in range(n_orig) if "mesh" in nodes[i])
    if total_meshes <= 3 and len(sr_children) <= 4:
        _finish_glb()
        return 0

    all_names = [nd.get("name") or "" for nd in nodes]
    kind = _detect_kind(vehicle_type, grp_hint, all_names)
    ship_has_main_caliber = (kind == "ship") and any("main_caliber" in n.lower() for n in all_names)

    can_collapse_sr = _is_identity_node(sr_node) and (skel_root not in anim_nodes) and (skel_root not in skin_nodes)

    items: list[tuple[int, Optional[int]]] = []
    src_labels: dict[int, str] = {}

    if can_collapse_sr and "mesh" in sr_node:
        hull_idx = len(nodes)
        hull_name = "hull" if kind in ("tank", "ship") else "fuselage"
        nd_leaf = {"name": hull_name, "mesh": sr_node.pop("mesh")}
        if "skin" in sr_node:
            nd_leaf["skin"] = sr_node.pop("skin")
        nodes.append(nd_leaf)
        items.append((hull_idx, None))
    elif can_collapse_sr:
        hull_name = "hull" if kind in ("tank", "ship") else "fuselage"
        for ci in sr_children:
            cn = nodes[ci]
            if (cn.get("name") or "").strip().lower() in ("@root", "@root_mesh") and "mesh" in cn and not cn.get("children"):
                cn["name"] = hull_name
                break

    # Unpack a single tank-style hull container (`root`/`body`/`hull`) when static & un-animated
    hull_holder_idx: Optional[int] = None
    if can_collapse_sr:
        for ci in sr_children:
            cn = nodes[ci]
            cname = (cn.get("name") or "").strip().lower()
            cch = cn.get("children") or []
            if (
                cname in ("root", "body", "hull")
                and len(cch) >= 1
                and ci not in anim_nodes
                and ci not in skin_nodes
            ):
                hull_holder_idx = ci
                break

    raw_top: list[tuple[int, Optional[int]]] = []
    if hull_holder_idx is not None:
        hh = nodes[hull_holder_idx]
        hh_src = None if _is_identity_node(hh) else hull_holder_idx
        if hh_src is not None:
            src_labels[hh_src] = "Hull Frame"
        if "mesh" in hh:
            leaf_idx = len(nodes)
            nd_leaf = {"name": hh.get("name") or "hull", "mesh": hh.pop("mesh")}
            if "skin" in hh:
                nd_leaf["skin"] = hh.pop("skin")
            nodes.append(nd_leaf)
            raw_top.append((leaf_idx, hh_src))
        for gc in hh.pop("children", []):
            raw_top.append((gc, hh_src))
        for ci in sr_children:
            if ci != hull_holder_idx:
                raw_top.append((ci, None))
    else:
        for ci in sr_children:
            raw_top.append((ci, None))

    # Unpack static, mesh-less, non-animated `tail_dm` on aircraft/helis when it holds mixed-category
    # children (e.g. F-14B's `airbrake_l/r` and `engine1_dm/2_dm`, or AH-64D's `gear_c_dm`), preserving
    # `tail_dm`'s exact static TRS via `src` so every animation and transform stays bit-for-bit identical.
    for ni, src in raw_top:
        nd = nodes[ni]
        nm_low = (nd.get("name") or "").strip().lower()
        ch = nd.get("children") or []
        if (
            kind in ("air", "heli")
            and src is None
            and nm_low == "tail_dm"
            and "mesh" not in nd
            and ni not in anim_nodes
            and ni not in skin_nodes
            and len(ch) >= 2
        ):
            child_cats = {
                classify_part(nodes[c].get("name") or "", kind, collect_mesh_names(c))
                for c in ch
                if c < n_orig and active_sub[c]
            }
            if len(child_cats) >= 2:
                td_src = None if _is_identity_node(nd) else ni
                if td_src is not None:
                    src_labels[td_src] = "Tail Frame"
                for gc in nd.pop("children", []):
                    items.append((gc, td_src))
                continue
        items.append((ni, src))

    def is_active(idx: int) -> bool:
        return True if idx >= n_orig else active_sub[idx]

    # Organize internal children of active subtrees:
    #  * fold >= 3 unused empty children into a uniquely named `<Parent> Helpers` node (never collides
    #    with top-level `Helpers & Emitters`)
    #  * on tanks, organize a busy `bone_turret` (>= 12 real children) into tidy identity sub-folders
    def organize_subtree(idx: int) -> None:
        if idx >= n_orig:
            return
        nd = nodes[idx]
        ch = nd.get("children") or []
        if not ch:
            return
        real_ch = [c for c in ch if is_active(c)]
        empty_ch = [c for c in ch if not is_active(c)]
        p_label = clean_display_name(nd.get("name") or "", fallback="Node")

        helper_node: Optional[int] = None
        if len(empty_ch) >= 3 and (real_ch or "mesh" in nd):
            helper_node = len(nodes)
            nodes.append({"name": f"{p_label} Helpers", "children": empty_ch})
        else:
            real_ch = real_ch + empty_ch

        if kind == "tank" and (nd.get("name") or "").strip().lower() == "bone_turret" and len(real_ch) >= 12:
            skin_ch = [c for c in real_ch if c in skin_nodes or (c < n_orig and skin_sub[c])]
            non_skin_ch = [c for c in real_ch if c not in skin_nodes and not (c < n_orig and skin_sub[c])]
            sub_entries = [(c, None) for c in non_skin_ch]
            subs = _subdivide_entries(nodes, sub_entries, _SUBGROUP_TURRET_TANK, min_items=12)
            if subs:
                new_ch = list(skin_ch)
                for s_lbl, s_list in subs.items():
                    s_idx = len(nodes)
                    nodes.append({"name": s_lbl, "children": [c for c, _ in s_list]})
                    new_ch.append(s_idx)
                if helper_node is not None:
                    new_ch.append(helper_node)
                nd["children"] = new_ch
                for c in real_ch:
                    if is_active(c):
                        organize_subtree(c)
                return

        if helper_node is not None:
            nd["children"] = real_ch + [helper_node]
        for c in real_ch:
            if is_active(c):
                organize_subtree(c)

    for ni, _src in items:
        if is_active(ni):
            organize_subtree(ni)

    # Assign each top-level item to a category
    order = _CATEGORY_ORDER.get(kind, _CATEGORY_ORDER["tank"])
    grouped: "OrderedDict[str, list[tuple[int, Optional[int]]]]" = OrderedDict((c, []) for c in order)

    for ni, src in items:
        if not is_active(ni):
            grouped["Helpers & Emitters"].append((ni, src))
            continue
        nm = nodes[ni].get("name") or ""
        sub_meshes = collect_mesh_names(ni) if ni < n_orig else [nm]
        cat = classify_part(nm, kind, sub_meshes, ship_has_main_caliber=ship_has_main_caliber)
        grouped.setdefault(cat, []).append((ni, src))

    # Build category folder nodes (with sub-folders for large Engines, Armor & ERA, and Helpers & Emitters)
    cat_nodes: list[int] = []
    for cat, entries in grouped.items():
        if not entries:
            continue

        # Optional sub-folder partitioning for huge flat categories
        sub_map = None
        if kind == "air" and cat == "Engines":
            sub_map = _subdivide_entries(nodes, entries, _SUBGROUP_ENGINES_AIR, min_items=10)
        elif kind == "tank" and cat == "Armor & ERA":
            sub_map = _subdivide_entries(nodes, entries, _SUBGROUP_ARMOR_TANK, min_items=10)
        elif cat == "Helpers & Emitters" and len(entries) >= 8:
            hp = [(ni, src) for ni, src in entries if _HARDPOINT_HELPER_RE.search((nodes[ni].get("name") or "").lower())]
            em = [(ni, src) for ni, src in entries if not _HARDPOINT_HELPER_RE.search((nodes[ni].get("name") or "").lower())]
            if hp and em:
                sub_map = OrderedDict([("Empty Hardpoints", hp), ("Emitters & Rig", em)])

        if sub_map is not None:
            sub_indices = [
                _make_group_node(nodes, sub_lbl, sub_entries, src_labels)
                for sub_lbl, sub_entries in sub_map.items()
            ]
            cat_idx = len(nodes)
            nodes.append({"name": cat, "children": sub_indices})
            cat_nodes.append(cat_idx)
        else:
            cat_nodes.append(_make_group_node(nodes, cat, entries, src_labels))

    if not cat_nodes:
        _finish_glb()
        return 0

    if can_collapse_sr:
        nodes[mirror_idx]["children"] = cat_nodes
        sr_node.pop("children", None)
    else:
        sr_node["children"] = cat_nodes

    _finish_glb()
    say(f"  organized scene '{display_name}' ({kind}): {len(cat_nodes)} groups")
    return len(cat_nodes)


# ---------------------------------------------------------------------------
# OBJ organizer
# ---------------------------------------------------------------------------
def _obj_cat_token(cat: str) -> str:
    """Safe whitespace-free OBJ group prefix: 'Weapons & Pylons' -> 'Weapons_and_Pylons'."""
    s = cat.replace("&", "and")
    s = re.sub(r"[^A-Za-z0-9_]+", "_", s).strip("_")
    return s or "Other"


def organize_obj(
    obj_path: Path,
    vehicle_type: Optional[str] = None,
    grp_hint: str = "",
    say: Say = lambda _s: None,
) -> int:
    """Prefix flat `g <part>` lines in an exported OBJ with `<Category>/<part>`.
    Leaves already-nested paths (e.g. `internal_modules/...`) intact. Returns unique categories used."""
    obj_path = Path(obj_path)
    raw = obj_path.read_bytes()
    eol = "\r\n" if b"\r\n" in raw else "\n"
    lines = raw.decode("utf-8", "replace").splitlines()

    plain_groups = []
    for ln in lines:
        if ln.startswith("g "):
            nm = ln[2:].strip()
            if nm and "/" not in nm:
                plain_groups.append(nm)

    if len(plain_groups) <= 3:
        return 0

    kind = _detect_kind(vehicle_type, grp_hint, plain_groups)
    ship_has_main_caliber = (kind == "ship") and any("main_caliber" in n.lower() for n in plain_groups)
    used_cats: set[str] = set()
    changed = False
    out_lines = []
    for ln in lines:
        if ln.startswith("g "):
            nm = ln[2:].strip()
            if nm and "/" not in nm:
                cat = classify_part(nm, kind, ship_has_main_caliber=ship_has_main_caliber)
                tok = _obj_cat_token(cat)
                used_cats.add(tok)
                out_lines.append(f"g {tok}/{nm}")
                changed = True
                continue
        out_lines.append(ln)

    if changed:
        obj_path.write_bytes((eol.join(out_lines) + eol).encode("utf-8"))
        say(f"  organized OBJ groups ({kind}): {len(used_cats)} categories")
    return len(used_cats)
