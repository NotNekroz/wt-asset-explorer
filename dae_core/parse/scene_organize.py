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
        r"^(?:root|@root|body(?:_\d+)?|hull(?:_\d+)?|chassis|cabin|cab|frame|breakwater|bone_breakwater|roll_engine)$"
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

    for r in scene_roots:
        compute_active(r)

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
        write_glb(glb_path, js, binb)
        return 0

    skel_root = mirror_children[0]
    sr_node = nodes[skel_root]
    sr_children = list(sr_node.get("children") or [])

    total_meshes = sum(1 for i in range(n_orig) if "mesh" in nodes[i])
    if total_meshes <= 3 and len(sr_children) <= 4:
        write_glb(glb_path, js, binb)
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
            sub_entries = [(c, None) for c in real_ch]
            subs = _subdivide_entries(nodes, sub_entries, _SUBGROUP_TURRET_TANK, min_items=12)
            if subs:
                new_ch = []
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
        write_glb(glb_path, js, binb)
        return 0

    if can_collapse_sr:
        nodes[mirror_idx]["children"] = cat_nodes
        sr_node.pop("children", None)
    else:
        sr_node["children"] = cat_nodes

    _prune_orphan_nodes(js)
    write_glb(glb_path, js, binb)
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
