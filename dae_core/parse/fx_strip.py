"""
fx_strip.py - remove the in-game effect geometry (jet flames, gun fire, flares ...) from an exported model.

The game spawns these as quads / cards that only make sense with its shaders and particle system. In Blender they
are just flat orange planes sticking out of the aircraft, so they are cut from the export; effects are then
animated by hand.

What counts as an effect is decided by two regexes, matched case-insensitively:
  FX_NODE_RE  on the node / object name       (flare1, jet_flame1, gunfire2 ...)
  FX_MAT_RE   on the material name            (gunfire, jet_flame_diamonds, multi_blade_slow_propmask_fan_... ...)
A mesh is dropped when its node matches, or when every primitive / face group uses an fx material.
Add more words to FX_WORDS to cover more effects (e.g. "contrail"). Every removal is reported through `say`.

GLB: the mesh is detached from the node. The node itself stays, so animation channels that target it and the
     hierarchy below it are untouched. (The mesh data stays inside the file but nothing references it.)
OBJ: faces of matching objects / materials are removed. Vertex lines stay, so the remaining face indices are valid.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

try:
    from parse.a2d_anim import read_glb, write_glb
except ImportError:                      # running outside the app (tests)
    from a2d_anim import read_glb, write_glb

Say = Callable[[str], None]

FX_WORDS = ["flare", "jet_flame", "gunfire", "propmask"]
_alt = "|".join(re.escape(w) for w in FX_WORDS)
FX_NODE_RE = re.compile(
    rf"^(?:(?:{_alt})\d*(?:[._]\d+)*|prop(?:0[2-9]|[2-9]\d*)(?:[._]\d+)*|prop_side\d*(?:[._]\d+)*|prop\d+.*_dmg)$",
    re.I,
)
_FX_MAT_WORDS = [w for w in FX_WORDS if w != "flare"] + ["rb2_m", "rb3_m", "prop_circle", "prop_side"]
FX_MAT_RE = re.compile(rf"(?:{'|'.join(re.escape(w) for w in _FX_MAT_WORDS)})", re.I)

# Cockpit-only damage / FX / HUD-card stripping (keeps dynamic_mfd screens intact).
COCKPIT_STRIP_SHADERS = frozenset({
    "glass_crack",
    "aces_weapon_fire",
    "collimator",
    "dynamic_mfd_trans",
    "propeller_front",
    "propeller_side",
    "propeller_helicopter",
})
COCKPIT_STRIP_TEX_SUBSTRS = (
    "bulletholes",
    "bullet_glass_holes",
    "armored_glass_hole",
    "damaged_gauges",
    "glass_dirt",
    "zflare_",
    "enginefire",
    "gunfire",
    "jet_flame",
    "propmask",
)
_COCKPIT_FX_NODE_RE = re.compile(r"^(?:holes|glass_dirt|fire\d+_\d+)$|.+_dmg$", re.I)


def is_cockpit_fx_node(name) -> bool:
    return bool(name) and (is_fx_node(name) or bool(_COCKPIT_FX_NODE_RE.match(str(name))))


def is_cockpit_fx_material(mat) -> bool:
    """True when a MaterialData belongs to cockpit bullet holes, glass cracks, dirt, flares, fire, or HUD projection cards.
    Explicitly preserves `dynamic_mfd` display screens."""
    cls = str(getattr(mat, "cls", "") or "").lower()
    if cls == "dynamic_mfd":
        return False
    if cls in COCKPIT_STRIP_SHADERS:
        return True
    texs = getattr(mat, "textures", None) or ()
    for t in texs:
        if not t:
            continue
        low = str(t).lower()
        if any(s in low for s in COCKPIT_STRIP_TEX_SUBSTRS):
            return True
    return False


def strip_cockpit_model(mdl, say: Say = print) -> int:
    """Strip bullet holes, glass cracks, dirt, damaged gauges, flare cards, fire FX, and HUD projection
    planes from a loaded HQ cockpit Model in place (before textures/OBJ/GLB are written).

    Mixed-material objects (e.g. `blister` canopy with a `glass_dirt` sub-primitive) keep all clean faces
    and drop only the stripped material ranges. Returns total objects dropped or trimmed."""
    mats = list(getattr(mdl, "materials", None) or ())
    bad_mat_ids = {i for i, mt in enumerate(mats) if is_cockpit_fx_material(mt)}

    old_objs = list(getattr(mdl, "_Model__objects", None) or ())
    kept_objs = []
    removed_names: list[str] = []

    for obj in old_objs:
        if is_cockpit_fx_node(obj.name):
            removed_names.append(obj.name)
            continue

        faces = list(obj.faces)
        n_faces = len(faces)
        if not n_faces or not bad_mat_ids:
            kept_objs.append(obj)
            continue

        mat_ids = getattr(obj, "material_ids", {}) or {}
        starts = sorted(obj.materials.keys())
        if not starts:
            kept_objs.append(obj)
            continue

        has_bad = any(mat_ids.get(s) in bad_mat_ids for s in starts)
        if not has_bad:
            kept_objs.append(obj)
            continue

        new_faces = []
        new_mats = {}
        new_mids = {}
        for i, s in enumerate(starts):
            e = min(starts[i + 1] if i + 1 < len(starts) else n_faces, n_faces)
            if e <= s:
                continue
            mid = mat_ids.get(s)
            if mid in bad_mat_ids:
                continue
            new_start = len(new_faces)
            new_faces.extend(faces[s:e])
            new_mats[new_start] = obj.materials[s]
            if mid is not None:
                new_mids[new_start] = mid

        if not new_faces:
            removed_names.append(obj.name)
            continue

        obj.faces = new_faces
        obj.materials = new_mats
        obj.material_ids = new_mids
        kept_objs.append(obj)
        removed_names.append(f"{obj.name} (fx/damage part only)")

    mdl._Model__objects = kept_objs

    # Compact materials so stripped damage/FX textures are never loaded or exported.
    if mats and bad_mat_ids:
        remap: dict[int, int] = {}
        new_mat_list = []
        for i, mt in enumerate(mats):
            if i not in bad_mat_ids:
                remap[i] = len(new_mat_list)
                new_mat_list.append(mt)
        mdl._Model__materials = tuple(new_mat_list)
        for obj in kept_objs:
            mids = getattr(obj, "material_ids", None)
            if mids:
                obj.material_ids = {k: remap[v] for k, v in mids.items() if v in remap}

    if removed_names:
        uniq = sorted(set(removed_names))
        say(f"  [cockpit] stripped {len(removed_names)} damage/FX mesh(es): "
            + ", ".join(uniq[:20]) + (" ..." if len(uniq) > 20 else ""))
    else:
        say("  [cockpit] no damage/FX meshes found")
    return len(removed_names)


def is_fx_node(name) -> bool:
    return bool(name) and bool(FX_NODE_RE.match(name))


def is_fx_material(name) -> bool:
    return bool(name) and bool(FX_MAT_RE.search(name))


def strip_glb(path, say: Say = print) -> int:
    """Remove effect geometry from a .glb in place. Returns the number of nodes / primitives removed.

    A node whose NAME is an effect loses its mesh. Otherwise only the primitives that use an effect material are
    dropped (a part that mixes real geometry with an effect card keeps the real geometry)."""
    js, binb = read_glb(path)
    mats = [m.get("name") for m in js.get("materials", [])]
    meshes = js.get("meshes", [])
    removed = []
    for n in js.get("nodes", []):
        mi = n.get("mesh")
        if mi is None:
            continue
        label = n.get("name") or f"mesh{mi}"
        mesh_name = meshes[mi].get("name") if 0 <= mi < len(meshes) else None
        if is_fx_node(n.get("name")) or is_fx_node(mesh_name):
            del n["mesh"]; n.pop("skin", None)
            removed.append(label)
            continue
        prims = meshes[mi].get("primitives", [])
        keep = [p for p in prims if not (p.get("material") is not None and is_fx_material(mats[p["material"]]))]
        if len(keep) == len(prims):
            continue
        if not keep:
            del n["mesh"]; n.pop("skin", None)
            removed.append(label)
        else:                                          # private mesh without the effect primitives
            m2 = dict(meshes[mi]); m2["primitives"] = keep
            meshes.append(m2)
            n["mesh"] = len(meshes) - 1
            removed.append(label + " (effect part only)")
    if removed:
        write_glb(path, js, binb)
        say(f"  removed {len(removed)} effect mesh(es) from the GLB: " + ", ".join(sorted(set(removed))[:20])
            + (" ..." if len(set(removed)) > 20 else ""))
    else:
        say("  no effect meshes found in the GLB")
    return len(removed)


def strip_obj(path, say: Say = print) -> int:
    """Remove the faces of effect objects / materials from a .obj in place. Returns the number of face lines dropped."""
    p = Path(path)
    raw = p.read_bytes()
    nl = "\r\n" if b"\r\n" in raw else "\n"
    out, dropped, names = [], 0, set()
    obj, mat = "", ""
    for line in raw.decode("utf-8", "replace").splitlines():
        tag = line.split(None, 1)
        key = tag[0] if tag else ""
        arg = tag[1].strip() if len(tag) > 1 else ""
        if key in ("o", "g"):
            obj = arg
        elif key == "usemtl":
            mat = arg
        elif key in ("f", "l", "p") and (is_fx_node(obj) or is_fx_material(mat)):
            dropped += 1
            names.add(obj or mat)
            continue
        out.append(line)
    if dropped:
        p.write_bytes((nl.join(out) + nl).encode("utf-8"))
        say(f"  removed {dropped} effect face(s) from the OBJ: " + ", ".join(sorted(names)[:20]))
    else:
        say("  no effect faces found in the OBJ")
    return dropped