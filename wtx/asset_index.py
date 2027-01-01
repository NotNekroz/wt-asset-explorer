"""Asset discovery, parallel .grp / .dxp.bin header indexing (SQLite byte-offset store), lookup, and overrides."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Callable, Optional

import util.log as log
from parse.gameres import GameResourcePack
from parse.material import DDSxTexturePack2
from parse.realres import Anim2Data, AnimChar, CollisionGeom, DynModel, GeomNodeTree, RendInst

Status = Callable[[str], None]
Progress = Callable[[int, int], None]

DYNMODEL_ID = DynModel.staticClassId
RENDINST_ID = RendInst.staticClassId
MODEL_CLASS_IDS = {DYNMODEL_ID, RENDINST_ID}
_CACHED_TYPES = (GeomNodeTree, CollisionGeom, DynModel, RendInst)
INDEX_VERSION = 5

EXCLUDED_PKGS = ("pkg_infantry",)
EXCLUDED_PKG_ALLOWLIST = (
    "pkg_infantry_dji_mavic_2",
    "pkg_infantry_fpv_kamikaze_drone",
)


def _clean_tex_name(s: str) -> str:
    """Strip Dagor engine material flags (*, $, #, ?) and extension suffixes for clean lookup."""
    if not s:
        return ""
    clean = re.split(r"[*$?#]", str(s))[0].strip().lower()
    if clean.endswith(".dds") or clean.endswith(".tga"):
        clean = clean.rsplit(".", 1)[0]
    return clean


@dataclass(frozen=True)
class AssetRef:
    """One 3D model inside one .grp."""

    name: str
    grp: str  # path relative to the game folder, '/' separated
    class_id: int
    reason: str = ""

    @property
    def kind(self) -> str:
        return "DynModel" if self.class_id == DYNMODEL_ID else "RendInst"

    @property
    def grp_file(self) -> str:
        return self.grp.rsplit("/", 1)[-1]


def _sig(p: Path) -> tuple[int, int]:
    st = p.stat()
    return (st.st_size, int(st.st_mtime))


def _stem(grp_rel: str) -> str:
    s = grp_rel.rsplit("/", 1)[-1].lower()
    s = s[:-4] if s.endswith(".grp") else s
    return s[:-3] if s.endswith("-hq") else s


def _extract_grp_offsets(grp_pack: GameResourcePack) -> list[dict]:
    """Legacy helper extracting entry metadata from an opened GameResourcePack."""
    res_cnt = grp_pack.getRealResEntryCnt()
    entries = []
    for i in range(res_cnt):
        entry = grp_pack.getRealResEntry(i)
        offset = entry._RealResEntry__offset
        next_offset = grp_pack.getRealResEntry(i + 1)._RealResEntry__offset if i + 1 < res_cnt else grp_pack.size
        entries.append(
            {
                "name": entry.getName(),
                "class_id": entry.getClassId(),
                "offset": offset,
                "size": next_offset - offset,
            }
        )
    return entries


class AssetIndexMixin:
    """Parallel scanning, SQLite byte-offset caching, model/companion lookup, and overrides."""

    def _rel(self, p: Path) -> str:
        return p.relative_to(self.game_dir).as_posix()

    @property
    def index_path(self) -> Path:
        key = hashlib.sha1(str(self.game_dir).lower().encode()).hexdigest()[:10]
        return self.cache_dir / f"asset_index_{key}.db"

    def _discover_with_stats(self) -> tuple[list[tuple[str, Path, int, int]], list[tuple[str, Path, int, int]], list[str]]:
        """Fast single-syscall os.scandir walk returning (grps, dxps, desc_rels) with (size, mtime) included."""
        grps: list[tuple[str, Path, int, int]] = []
        dxps: list[tuple[str, Path, int, int]] = []
        descs: list[str] = []
        root_str = str(self.game_dir)
        prefix_len = len(root_str) + (0 if root_str.endswith(("\\", "/")) else 1)

        def _walk_res(dir_path: str, is_excluded: bool) -> None:
            stack = [dir_path]
            while stack:
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for ent in it:
                            if ent.is_dir(follow_symlinks=False):
                                stack.append(ent.path)
                                continue
                            name = ent.name
                            fl = name.lower()
                            if is_excluded and fl == "dynmodeldesc.bin":
                                descs.append(ent.path[prefix_len:].replace("\\", "/"))
                                continue
                            if is_excluded and not any(fl.startswith(p) for p in EXCLUDED_PKG_ALLOWLIST):
                                continue
                            if name.endswith(".grp"):
                                st = ent.stat(follow_symlinks=False)
                                grps.append((ent.path[prefix_len:].replace("\\", "/"), Path(ent.path), st.st_size, int(st.st_mtime)))
                            elif name.endswith(".dxp.bin"):
                                st = ent.stat(follow_symlinks=False)
                                dxps.append((ent.path[prefix_len:].replace("\\", "/"), Path(ent.path), st.st_size, int(st.st_mtime)))
                            elif name.endswith("Desc.bin"):
                                descs.append(ent.path[prefix_len:].replace("\\", "/"))
                except OSError:
                    continue

        try:
            with os.scandir(root_str) as top:
                cdirs = sorted((e for e in top if e.is_dir(follow_symlinks=False) and e.name.lower().startswith("content")), key=lambda e: e.name)
        except OSError:
            return grps, dxps, descs

        for cdir in cdirs:
            try:
                with os.scandir(cdir.path) as pkgs:
                    for pkg in sorted((e for e in pkgs if e.is_dir(follow_symlinks=False)), key=lambda e: e.name):
                        res = os.path.join(pkg.path, "res")
                        if os.path.isdir(res):
                            _walk_res(res, pkg.name.lower() in EXCLUDED_PKGS)
            except OSError:
                continue
        return grps, dxps, descs

    def discover(self) -> tuple[list[Path], list[Path], list[Path]]:
        """All .grp / .dxp.bin / *Desc.bin under content*/res (including content.hq)."""
        grps, dxps, descs = self._discover_with_stats()
        return [g[1] for g in grps], [d[1] for d in dxps], [self.game_dir / r for r in descs]

    def build_index(self, status: Status, progress: Progress | None = None) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        for stale_json in self.cache_dir.glob("asset_index_*.json"):
            try:
                stale_json.unlink()
            except OSError:
                pass

        status("Scanning content folders (standard & HQ) for .grp / .dxp.bin files...")
        grps, dxps, desc_rels = self._discover_with_stats()
        self.desc_files = desc_rels
        if not grps:
            raise RuntimeError(f"No .grp files found under {self.game_dir}. Is this the War Thunder folder?")

        self.store.open()
        cached_packs = self.store.get_packs()  # rel -> (id, kind, size, mtime)
        bulk_initial = len(cached_packs) == 0

        cur_grps = {rel: (p, sz, mt) for rel, p, sz, mt in grps}
        cur_dxps = {rel: (p, sz, mt) for rel, p, sz, mt in dxps}

        removed_grps = [pid for rel, (pid, kind, _s, _m) in cached_packs.items() if kind == "grp" and rel not in cur_grps]
        removed_dxps = [pid for rel, (pid, kind, _s, _m) in cached_packs.items() if kind == "dxp" and rel not in cur_dxps]

        todo_grps = [
            (rel, p, sz, mt)
            for rel, (p, sz, mt) in cur_grps.items()
            if (rel not in cached_packs) or (cached_packs[rel][1:] != ("grp", sz, mt))
        ]
        todo_dxps = [
            (rel, p, sz, mt)
            for rel, (p, sz, mt) in cur_dxps.items()
            if (rel not in cached_packs) or (cached_packs[rel][1:] != ("dxp", sz, mt))
        ]

        total = len(grps) + len(dxps)
        reused = total - len(todo_grps) - len(todo_dxps)
        failed = 0

        if todo_grps or todo_dxps or removed_grps or removed_dxps:
            status(
                f"Indexing {len(todo_grps)}/{len(grps)} model packs and "
                f"{len(todo_dxps)}/{len(dxps)} texture packs..."
            )
            grp_updates: list[tuple[str, int, int, list[tuple[str, int, int, int]]]] = []
            dxp_updates: list[tuple[str, int, int, list[tuple[str, str, int, bytes]]]] = []

            def _scan_grp(item):
                rel, p, sz, mt = item
                log.setThreadMuted(True)
                try:
                    return ("grp", rel, sz, mt, GameResourcePack.peekEntries(str(p)), False)
                except Exception:
                    return ("grp", rel, sz, mt, [], True)
                finally:
                    log.setThreadMuted(False)

            def _scan_dxp(item):
                rel, p, sz, mt = item
                log.setThreadMuted(True)
                try:
                    raw = DDSxTexturePack2.peekEntries(str(p))
                    cleaned = []
                    for nm, ofs, hdr in raw:
                        tkey = _clean_tex_name(nm)
                        if tkey:
                            cleaned.append((tkey, nm, ofs, hdr))
                    return ("dxp", rel, sz, mt, cleaned, False)
                except Exception:
                    return ("dxp", rel, sz, mt, [], True)
                finally:
                    log.setThreadMuted(False)

            done = reused
            workers = min(16, max(4, (os.cpu_count() or 4) * 2))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_scan_grp, it) for it in todo_grps] + [
                    pool.submit(_scan_dxp, it) for it in todo_dxps
                ]
                for fut in as_completed(futures):
                    kind, rel, sz, mt, entries, err = fut.result()
                    if err:
                        failed += 1
                    elif kind == "grp":
                        grp_updates.append((rel, sz, mt, entries))
                    else:
                        dxp_updates.append((rel, sz, mt, entries))
                    done += 1
                    if progress and done % 40 == 0:
                        progress(done, total)

            self.store.apply_updates(
                removed_grps, removed_dxps, grp_updates, dxp_updates, MODEL_CLASS_IDS, bulk_initial=bulk_initial
            )

        if progress:
            progress(total, total)

        n_grps, n_models, n_tex = self.store.counts(MODEL_CLASS_IDS)
        status(
            f"Asset index ready: {n_grps} model packs, {n_models} models, "
            f"{n_tex} textures ({reused} files from cache"
            + (f", {failed} unreadable" if failed else "")
            + ")"
        )

    # ------------------------------------------------------------------ animations (.a2d / .anm)
    def find_a2d(self, ref: AssetRef) -> list[tuple[str, str, dict]]:
        """Anim2Data resources for a model: '<model>_anim', '<model>_anim_*', and '<model>_<part>_anim'
        (e.g. '*_rls_anim', '*_hatch_anim'), same-GRP first, excluding other models' or aux animations."""
        stem = ref.name.lower()
        if stem.endswith("_dynmodel"):
            stem = stem[:-9]
        want = stem + "_anim"
        a2d_id = Anim2Data.staticClassId
        found: list[tuple[str, str, dict]] = []
        seen: set = set()

        # Auxiliary variants that belong to other models unless `ref` itself is that variant
        aux_tags = ("_dmg", "_cockpit", "_destr", "_xray")
        skip_aux = tuple(t + "_anim" for t in aux_tags if not stem.endswith(t))

        # Other DynModel stems per GRP so e.g. 't_72b3' won't claim 't_72b3_2011_anim'
        grp_items = self.store.grp_entries_for(ref.grp)
        other_models_by_grp: dict[str, set[str]] = {
            ref.grp: {
                it["name"].lower().removesuffix("_dynmodel")
                for it in grp_items
                if it["class_id"] in MODEL_CLASS_IDS
            }
            - {stem}
        }

        def other_models_in(grp_rel: str) -> set[str]:
            if grp_rel not in other_models_by_grp:
                other_models_by_grp[grp_rel] = {
                    it["name"].lower().removesuffix("_dynmodel")
                    for it in self.store.grp_entries_for(grp_rel)
                    if it["class_id"] in MODEL_CLASS_IDS
                } - {stem}
            return other_models_by_grp[grp_rel]

        def matches(lname: str, grp_rel: str) -> bool:
            if lname == want or lname.startswith(want + "_"):
                return True
            if lname.startswith(stem + "_") and lname.endswith("_anim"):
                if any(lname.endswith(s) for s in skip_aux):
                    return False
                base = lname[:-5]  # strip '_anim'
                if base in other_models_in(grp_rel):
                    return False
                return True
            return False

        def take(grp_rel: str, name: str, cid: int, ofs: int, sz: int) -> None:
            if cid != a2d_id:
                return
            lname = name.lower()
            if matches(lname, grp_rel) and (lname, grp_rel) not in seen:
                seen.add((lname, grp_rel))
                found.append((name, grp_rel, {"name": name, "class_id": cid, "offset": ofs, "size": sz}))

        for item in grp_items:
            take(ref.grp, item["name"], item["class_id"], item["offset"], item["size"])
        if not found:
            for name, grp_rel, cid, ofs, sz in self.store.find_by_prefix(stem, a2d_id):
                take(grp_rel, name, cid, ofs, sz)
        return found

    def find_animtree(self, ref: AssetRef) -> Optional[tuple[str, str, dict]]:
        """AnimChar (.anm animtree) resource of a model: '<model>_animtree'."""
        stem = ref.name.lower()
        if stem.endswith("_dynmodel"):
            stem = stem[:-9]
        want = stem + "_animtree"
        anm_id = AnimChar.staticClassId

        hits = self.store.find_by_name(want)
        # Prefer same GRP first
        for name, grp_rel, cid, ofs, sz in hits:
            if cid == anm_id and grp_rel == ref.grp:
                return name, grp_rel, {"name": name, "class_id": cid, "offset": ofs, "size": sz}
        for name, grp_rel, cid, ofs, sz in hits:
            if cid == anm_id:
                return name, grp_rel, {"name": name, "class_id": cid, "offset": ofs, "size": sz}
        return None

    # ------------------------------------------------------------------ resolving
    def _models_named(self, lname: str, reason: str) -> list[AssetRef]:
        return [
            AssetRef(n, g, c, reason)
            for n, g, c, _o, _s in self.store.find_by_name(lname)
            if c in MODEL_CLASS_IDS
        ]

    @staticmethod
    def _grp_rank(ref: AssetRef, wanted: str) -> tuple:
        stem = _stem(ref.grp)
        is_hq = 0 if ("content.hq" in ref.grp.lower() or ref.grp.lower().endswith("-hq.grp")) else 1
        exact = 0 if stem == wanted else (1 if stem.endswith("_" + wanted) else 2)
        return (is_hq, exact, len(stem), ref.grp)

    @staticmethod
    def _dedupe(refs: list[AssetRef]) -> list[AssetRef]:
        seen, out = set(), []
        for r in refs:
            if (r.name, r.grp) not in seen:
                seen.add((r.name, r.grp))
                out.append(r)
        return out

    def find_vehicle_models(self, vehicle_id: str, model_id: str) -> list[AssetRef]:
        """Ranked list of candidate 3D models for a vehicle (best HQ model first)."""
        override = self._get_override(f"vehicle:{vehicle_id}")
        if override:
            return [override]

        mid = (model_id or "").lower().strip()
        mid = "" if mid in ("n/a", "none") else mid
        vid = vehicle_id.lower().replace("-", "_")
        stems = [s for s in dict.fromkeys([mid, vid]) if s]

        found: list[AssetRef] = []
        for s in stems:
            for suffix in ("_dynmodel", ""):
                hits = sorted(
                    self._models_named(s + suffix, f"entry '{s + suffix}'"),
                    key=lambda r: self._grp_rank(r, s),
                )
                found += hits

        if not found:
            all_grps = self.store.all_grp_rels()
            for s in stems:
                for grp in all_grps:
                    gs = _stem(grp)
                    if gs == s or gs.endswith("_" + s):
                        models = [
                            (item["name"], item["class_id"])
                            for item in self.store.grp_entries_for(grp)
                            if item["class_id"] in MODEL_CLASS_IDS
                        ]
                        models.sort(
                            key=lambda e: (
                                0 if "content.hq" in grp.lower() else 1,
                                not e[0].lower().endswith("_dynmodel"),
                                not e[0].lower().startswith(s),
                                len(e[0]),
                            )
                        )
                        found += [AssetRef(n, grp, c, f"model in {grp.rsplit('/', 1)[-1]}") for n, c in models[:3]]

        if not found:
            aux_suffixes = ("_cockpit", "_xray", "_dmg", "_destr", "_collision")
            for s in stems:
                if len(s) < 4:
                    continue
                hits = [
                    AssetRef(n, g, c, f"name contains '{s}'")
                    for n, g, c in self.store.find_models_containing(s, MODEL_CLASS_IDS)
                ]
                hits.sort(
                    key=lambda r: (
                        1 if r.name.lower().endswith(aux_suffixes) else 0,
                        0 if "content.hq" in r.grp.lower() else 1,
                        not r.name.lower().endswith("_dynmodel"),
                        len(r.name),
                    )
                )
                found += hits[:8]
        return self._dedupe(found)

    def find_weapon_models(self, weapon_id: str, hints: list[str]) -> list[AssetRef]:
        override = self._get_override(f"weapon:{weapon_id}")
        if override:
            return [override]

        wid = weapon_id.lower()
        raw_names = [h.lower() for h in hints] + [wid]
        names = []
        for n in raw_names:
            if n not in names:
                names.append(n)
            cleaned = re.sub(r"(_ldgp|_default|_launcher|_container|_pylon|_pod|_slot|_set|_group)", "", n)
            if cleaned and cleaned not in names:
                names.append(cleaned)

        found: list[AssetRef] = []
        for n in names:
            for suffix in ("_dynmodel", ""):
                hits = sorted(
                    self._models_named(n + suffix, f"entry '{n + suffix}'"),
                    key=lambda r: self._grp_rank(r, n),
                )
                found += hits

        if not found:
            for n in names:
                if len(n) < 4:
                    continue
                hits = [
                    AssetRef(nm, g, c, f"name contains '{n}'")
                    for nm, g, c in self.store.find_models_containing(n, MODEL_CLASS_IDS)
                ]
                hits.sort(
                    key=lambda r: (
                        0 if "content.hq" in r.grp.lower() else 1,
                        not r.name.lower().endswith("_dynmodel"),
                        len(r.name),
                    )
                )
                found += hits[:8]
                if found:
                    break

        if not found:
            wid_tokens = set(re.findall(r"[a-z0-9]+", wid)) - {
                "ldgp", "default", "launcher", "container", "pylon", "pod", "slot"
            }
            if len(wid_tokens) >= 2:
                scored_hits = []
                for nm, g, c in self.store.all_models(MODEL_CLASS_IDS):
                    m_tokens = set(re.findall(r"[a-z0-9]+", nm.lower()))
                    overlap = wid_tokens.intersection(m_tokens)
                    if len(overlap) >= len(wid_tokens) - 1 and len(overlap) >= 2:
                        score = len(overlap) * 10 - abs(len(wid_tokens) - len(m_tokens))
                        if "content.hq" in g.lower():
                            score += 5
                        scored_hits.append((score, AssetRef(nm, g, c, f"token match '{' '.join(overlap)}'")))
                scored_hits.sort(key=lambda x: x[0], reverse=True)
                found += [r for _s, r in scored_hits[:8]]

        return self._dedupe(found)

    def find_hq_cockpit(self, ref: AssetRef) -> Optional[AssetRef]:
        """Find the high-res cockpit DynModel for `ref`, ONLY inside content.hq."""
        stem = ref.name.lower()
        if stem.endswith("_dynmodel"):
            stem = stem[:-9]
        if stem.endswith("_cockpit"):
            return ref if "content.hq" in ref.grp.lower() else None
        for suf in ("_cockpit", "_cockpit_dynmodel"):
            hits = [
                AssetRef(n, g, c, "HQ cockpit")
                for n, g, c, _o, _s in self.store.find_by_name(stem + suf)
                if c == DYNMODEL_ID and "content.hq" in g.lower()
            ]
            if hits:
                hits.sort(key=lambda r: self._grp_rank(r, stem))
                return hits[0]
        return None

    def find_xray_model(self, ref: AssetRef) -> Optional[AssetRef]:
        """Find the internal X-Ray DynModel (`<stem>_xray`) for a vehicle, or None."""
        stem = ref.name.lower()
        for suf in ("_dynmodel", "_cockpit"):
            if stem.endswith(suf):
                stem = stem[: -len(suf)]
        hits = [
            AssetRef(n, g, c, "X-Ray internal modules")
            for n, g, c, _o, _s in self.store.find_by_name(stem + "_xray")
            if c == DYNMODEL_ID
        ]
        if not hits:
            return None
        hits.sort(key=lambda r: self._grp_rank(r, stem))
        return hits[0]

    def find_collision_asset(self, ref: AssetRef) -> Optional[tuple[str, str, dict]]:
        """Find the CollisionGeom (`<stem>_collision`) entry for a vehicle -> (name, grp_rel, entry_dict)."""
        stem = ref.name.lower()
        for suf in ("_dynmodel", "_cockpit"):
            if stem.endswith(suf):
                stem = stem[: -len(suf)]
        col_id = CollisionGeom.staticClassId
        want = stem + "_collision"
        for name, grp_rel, cid, ofs, sz in self.store.find_by_name(want):
            if cid == col_id:
                return name, grp_rel, {"name": name, "class_id": cid, "offset": ofs, "size": sz}
        return None

    def all_models(self) -> list[AssetRef]:
        return [AssetRef(n, g, c) for n, g, c in self.store.all_models(MODEL_CLASS_IDS)]

    # ------------------------------------------------------------------ manual overrides
    def _load_overrides(self) -> None:
        try:
            self.overrides = json.loads(self._overrides_path.read_text(encoding="utf-8"))
        except Exception:
            self.overrides = {}

    def _get_override(self, key: str) -> AssetRef | None:
        d = self.overrides.get(key)
        if not d:
            return None
        ref = AssetRef(d["name"], d["grp"], d["class_id"], "chosen manually")
        return ref if (self.game_dir / ref.grp).exists() else None

    def remember(self, key: str, ref: AssetRef) -> None:
        self.overrides[key] = {"name": ref.name, "grp": ref.grp, "class_id": ref.class_id}
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._overrides_path.write_text(json.dumps(self.overrides, indent=1), encoding="utf-8")
        except OSError:
            pass
