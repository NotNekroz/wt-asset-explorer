"""
anm_graph.py - extract the animation graph from a Dagor "animtree" (*.anm, magic b"\\0ac2") compiled from an *.animTree.blk.

What is VERIFIED (checked against the CDK sample sources and values decoded from the F/A-18E file):
  * header: 72 bytes; u32[1]=payload size, u32[2]=offset of the parameter table, u32[14]=end of the name table
  * name table: NUL-separated block/param names starting at 0x48 (50 names for the F/A-18E)
  * parameter table (at u32[2]+8): 8-byte entries (u32 value, u16 name_index, u16 type)
        type 1=string  2=int  3=float  4=point2  5=point3  9=bool   (the same letters as t/i/r/p2/p3/b in a .blk)
        string / point2 / point3 values are offsets: absolute = value + 0x38
  * the entries are the .blk params in source (depth-first) order, so the stream reads like the source file.

What is NOT decoded: the block tree (which block owns which params / children). Only the parameter
stream is used here, so grouping is by key patterns, not by real parent blocks. See "confidence" in the output.

usage: python anm_graph.py <file.anm> [out.json]
"""
import json, re, struct, sys
from pathlib import Path

STR, INT, REAL, P2, P3, BOOL = 1, 2, 3, 4, 5, 9


def unwrap(raw: bytes) -> bytes:
    """GRP resource bytes -> plain 'ac2' animtree. Plain bytes pass through; a CompressedData wrapper (3-byte size +
    method byte, same as the .a2d resources) is unpacked with the app's own decompressor."""
    if raw[:4] == b"\x00ac2":
        return bytes(raw)
    from util.decompression import CompressedData
    from util.fileread import BinFile
    out = CompressedData(BinFile(raw)).decompress()
    if not out or bytes(out[:4]) != b"\x00ac2":
        raise ValueError("animtree resource did not unpack to an ac2 block")
    return bytes(out)


def load(path):
    return load_bytes(Path(path).read_bytes())


def load_bytes(d):
    d = bytes(d)
    if d[:4] != b"\x00ac2":
        raise ValueError("not an ac2 animtree")
    h = struct.unpack_from("<18I", d, 0)
    names = [s.decode() for s in d[0x48:h[14]].split(b"\0") if s]
    table = h[2] + 8
    n = (len(d) - 8 - table) // 8
    ents = [struct.unpack_from("<IHH", d, table + 8 * i) for i in range(n)]
    return d, names, ents


def value(d, e):
    v, _, ty = e
    if ty == STR:
        a = v + 0x38
        return d[a:d.find(b"\0", a)].decode("latin1")
    if ty == INT:
        return v - 0x100000000 if v >= 0x80000000 else v
    if ty == REAL:
        return round(struct.unpack("<f", struct.pack("<I", v))[0], 6)
    if ty == P2:
        return [round(x, 6) for x in struct.unpack_from("<2f", d, v + 0x38)]
    if ty == P3:
        return [round(x, 6) for x in struct.unpack_from("<3f", d, v + 0x38)]
    if ty == BOOL:
        return bool(v)
    return ("raw", ty, v)


def extract(path):
    return extract_bytes(Path(path).read_bytes(), Path(path).name)


def extract_bytes(data, file="animtree"):
    """Same as extract(), but from the bytes of an animtree (e.g. an AnimChar resource read out of a .grp)."""
    d, names, ents = load_bytes(data)
    s = [(names[e[1]], value(d, e)) for e in ents if e[1] < len(names)]
    out = {"file": file, "param_entries": len(s), "bindings": [], "remaps": [], "math": [],
           "entities": [], "a2d": {}, "masks": {}, "procedural": [], "confidence": {
               "bindings": "high: param immediately followed by nodeRE/node, verified on gear/flaps/wings",
               "remaps": "high: param, destParam, paramMapping* sequence",
               "math": "medium: param, op, v0/p0/p1 sequence",
               "entities": "medium: split at every 'name' key, keys before a name (bnl) are attached to it"}}
    i = 0
    while i < len(s):
        k, v = s[i]
        nk = s[i + 1][0] if i + 1 < len(s) else None
        if k == "param" and nk in ("nodeRE", "node"):
            # one param can be followed by SEVERAL node / nodeRE keys (the Su-33 binds p_intake_grid_door to
            # nozzle4_15 AND nozzle3_15, p_flaps_rel_l_1 to nine flap nodes, ...). Take all of them, one binding each.
            j = i + 1
            targets = []
            while j < len(s) and s[j][0] in ("nodeRE", "node"):
                targets.append((s[j][0], s[j][1])); j += 1
            aon = False
            if j < len(s) and s[j][0] == "arrayNodesOnly":
                aon = bool(s[j][1]); j += 1
            for tk, tv in targets:
                out["bindings"].append({"param": v, tk: tv, "array_nodes_only": aon})
            i = j; continue
        if k == "param" and nk == "destParam":
            r = {"param": v, "dest": s[i + 1][1], "points": []}
            j = i + 2
            while j < len(s) and s[j][0] == "paramMapping":
                r["points"].append(s[j][1]); j += 1
            out["remaps"].append(r); i = j; continue
        if k == "param" and nk == "op":
            m = {"dest": v, "op": s[i + 1][1]}
            j = i + 2
            while j < len(s) and s[j][0] in ("v0", "p0", "p1"):
                m[s[j][0]] = s[j][1]; j += 1
            out["math"].append(m); i = j; continue
        i += 1
    # entities: split at 'name'
    cur = None; pend = []
    for k, v in s:
        if k == "name":
            cur = {"name": v, "keys": pend}; pend = []
            out["entities"].append(cur)
        elif k == "bnl":
            pend.append((k, v))
        elif cur is not None:
            cur["keys"].append((k, v))
    for e in out["entities"]:
        e["kind"] = ("group" if e["name"].startswith("#") else "proc" if e["name"].startswith("~") else "other")
        e["keys"] = [{k: v} for k, v in e["keys"]]
    for k, v in s:
        if k in ("a2d_id", "key_start", "key_end"):
            out["a2d"][k] = v

    # Tank-style node masks: entity `name` with `node`/`nodeRE` entries referenced via `apply_node_mask`
    raw_masks = {}
    used_masks = set()
    for e in out["entities"]:
        ename = e["name"]
        if not ename or ename.startswith(("#", "~")):
            continue
        nodes_in_mask = []
        has_param = False
        for kv in e["keys"]:
            for kk, vv in kv.items():
                if kk == "param":
                    has_param = True
                elif kk in ("node", "nodeRE") and isinstance(vv, str):
                    nodes_in_mask.append((kk, vv))
                elif kk == "apply_node_mask" and isinstance(vv, str):
                    used_masks.add(vv)
        if nodes_in_mask and not has_param:
            raw_masks[ename] = nodes_in_mask
    for mname in used_masks:
        if mname in raw_masks:
            out["masks"][mname] = [vv for _, vv in raw_masks[mname]]
            for tk, tv in raw_masks[mname]:
                out["bindings"].append({"param": mname, tk: tv, "array_nodes_only": False})

    # Collect per-parameter rule metadata (changeRate, mod, comparison bounds, scale multipliers, aliases)
    param_meta = {}
    j = 0
    while j < len(s):
        if s[j][0] == "param" and isinstance(s[j][1], str):
            pname = s[j][1]
            pm = param_meta.setdefault(pname, {"changeRate": None, "mod": None, "bounds": [], "mul": None, "alias": None})
            k2 = j + 1
            while k2 < len(s) and s[k2][0] not in ("param", "name"):
                kk, vv = s[k2]
                if kk == "changeRate" and isinstance(vv, (int, float)):
                    pm["changeRate"] = float(vv)
                elif kk == "mod" and isinstance(vv, (int, float)):
                    pm["mod"] = float(vv)
                elif kk == "op":
                    op = vv
                    m2 = k2 + 1
                    while m2 < len(s) and s[m2][0] in ("v0", "p0", "p1"):
                        nk2, nv2 = s[m2]
                        if nk2 in ("p0", "p1") and isinstance(nv2, (int, float)):
                            if op == "*" and abs(float(nv2)) > 1e-6:
                                pm["mul"] = float(nv2)
                            elif op in (">", ">=", "<", "<=", "=") and abs(float(nv2)) > 1e-6:
                                pm["bounds"].append(float(nv2))
                        elif nk2 == "v0" and op == "=" and isinstance(nv2, str):
                            pm["alias"] = nv2
                        m2 += 1
                    k2 = m2
                    continue
                k2 += 1
            j = k2
        else:
            j += 1

    # Extract procedural axis-rotation / translation controllers (entities containing targetNode + dirAxis)
    for e in out["entities"]:
        ename = e["name"]
        if not ename:
            continue
        targets = []
        param = None
        dir_axis = None
        rel_rot = False
        loc_rot = False
        wt2 = 1.0
        kmul = 1.0
        for kv in e["keys"]:
            for kk, vv in kv.items():
                if kk == "targetNode" and isinstance(vv, str):
                    targets.append(vv)
                elif kk == "param" and isinstance(vv, str) and param is None:
                    param = vv
                elif kk == "dirAxis" and isinstance(vv, list) and len(vv) == 3:
                    dir_axis = [float(x) for x in vv]
                elif kk == "relativeRot":
                    rel_rot = bool(vv)
                elif kk == "localRot":
                    loc_rot = bool(vv)
                elif kk == "targetNodeWt2" and isinstance(vv, (int, float)):
                    wt2 = float(vv)
                elif kk == "kMul" and isinstance(vv, (int, float)):
                    kmul = float(vv)
        if not targets or dir_axis is None:
            continue
        pm = param_meta.get(param or "", {})
        out["procedural"].append({
            "name": ename.lstrip("~#"),
            "raw_name": ename,
            "targets": targets,
            "target_wt2": wt2,
            "param": param or ename.lstrip("~#"),
            "dir_axis": dir_axis,
            "is_rot": rel_rot or loc_rot,
            "k_mul": kmul,
            "change_rate": pm.get("changeRate"),
            "mod": pm.get("mod"),
            "bounds": pm.get("bounds", []),
            "mul": pm.get("mul"),
            "alias": pm.get("alias"),
        })

    return out


if __name__ == "__main__":
    r = extract(sys.argv[1])
    dst = sys.argv[2] if len(sys.argv) > 2 else str(Path(sys.argv[1]).with_suffix(".graph.json"))
    Path(dst).write_text(json.dumps(r, indent=1), encoding="utf-8")
    print({k: (len(v) if isinstance(v, list) else v) for k, v in r.items() if k != "confidence"})