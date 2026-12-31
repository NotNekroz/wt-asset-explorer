"""Asset discovery, .grp / .dxp.bin header indexing, model/weapon/companion lookup, and manual overrides."""

from __future__ import annotations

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
INDEX_VERSION = 4

# Package folders skipped by default (pkg_infantry holds ~155 map-prop GRPs).
# Specific infantry vehicle/drone packs in EXCLUDED_PKG_ALLOWLIST are still indexed.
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


def _sig(p: Path) -> list[int]:
    st = p.stat()
    return [st.st_size, int(st.st_mtime)]


def _stem(grp_rel: str) -> str:
    s = grp_rel.rsplit("/", 1)[-1].lower()
    s = s[:-4] if s.endswith(".grp") else s
    return s[:-3] if s.endswith("-hq") else s


def _extract_grp_offsets(grp_pack: GameResourcePack) -> list[dict]:
    """Extract entry metadata including exact byte offset and size for instant seek lookups."""
    res_cnt = grp_pack.getRealResEntryCnt()
    entries = []
    for i in range(res_cnt):
        entry = grp_pack.getRealResEntry(i)
        offset = entry._RealResEntry__offset
        if i + 1 < res_cnt:
            next_offset = grp_pack.getRealResEntry(i + 1)._RealResEntry__offset
            size = next_offset - offset
        else:
            size = grp_pack.size - offset

        entries.append(
            {
                "name": entry.getName(),
                "class_id": entry.getClassId(),
                "offset": offset,
                "size": size,
            }
        )
    return entries


class AssetIndexMixin:
    """Scanning, caching, lookup, and override management for War Thunder .grp / .dxp.bin packs."""

    def _rel(self, p: Path) -> str:
        return p.relative_to(self.game_dir).as_posix()

    @property
    def index_path(self) -> Path:
        key = hashlib.sha1(str(self.game_dir).lower().encode()).hexdigest()[:10]
        return self.cache_dir / f"asset_index_{key}.json"

    def discover(self) -> tuple[list[Path], list[Path], list[Path]]:
        """All .grp / .dxp.bin / *Desc.bin under content*/res (including content.hq)."""
        grps, dxps, descs = [], [], []
        content_dirs = [p for p in sorted(self.game_dir.glob("content*")) if p.is_dir()]
        for cdir in content_dirs:
            for pkg in sorted(cdir.glob("*")):
                res = pkg / "res"
                if not res.is_dir():
                    continue
                is_excluded = pkg.name.lower() in EXCLUDED_PKGS
                for root, _dirs, files in os.walk(res):
                    for f in files:
                        fl = f.lower()
                        if is_excluded and fl == "dynmodeldesc.bin":
                            descs.append(Path(root) / f)
                            continue
                        if is_excluded and not any(fl.startswith(p) for p in EXCLUDED_PKG_ALLOWLIST):
                            continue
                        full = Path(root) / f
                        if f.endswith(".grp"):
                            grps.append(full)
                        elif f.endswith(".dxp.bin"):
                            dxps.append(full)
                        elif f.endswith("Desc.bin"):
                            descs.append(full)
        return grps, dxps, descs

    def build_index(self, status: Status, progress: Progress | None = None) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        status("Scanning content folders (standard & HQ) for .grp / .dxp.bin files...")
        grps, dxps, descs = self.discover()
        self.desc_files = [self._rel(p) for p in descs]
        if not grps:
            raise RuntimeError(f"No .grp files found under {self.game_dir}. Is this the War Thunder folder?")

        cached = {"grps": {}, "dxps": {}}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            if data.get("version") == INDEX_VERSION:
                cached = data
        except Exception:
            pass

        new_grps: dict[str, dict] = {}
        new_dxps: dict[str, dict] = {}
        total = len(grps) + len(dxps)
        done = reused = failed = 0
        status(f"Indexing {len(grps)} model packs and {len(dxps)} texture packs...")

        log.setMuted(True)
        try:
            for p in grps:
                rel, sig = self._rel(p), _sig(p)
                old = cached["grps"].get(rel)
                if old and old["sig"] == sig:
                    new_grps[rel] = old
                    reused += 1
                else:
                    try:
                        pack = GameResourcePack(str(p))
                        entries = _extract_grp_offsets(pack)
                    except Exception:
                        entries, failed = [], failed + 1
                    new_grps[rel] = {"sig": sig, "entries": entries}
                done += 1
                if progress and done % 40 == 0:
                    progress(done, total)

            for p in dxps:
                rel, sig = self._rel(p), _sig(p)
                old = cached["dxps"].get(rel)
                if old and old["sig"] == sig:
                    new_dxps[rel] = old
                    reused += 1
                else:
                    try:
                        names = DDSxTexturePack2.peekNames(str(p))
                    except Exception:
                        names, failed = [], failed + 1
                    new_dxps[rel] = {"sig": sig, "names": names}
                done += 1
                if progress and done % 40 == 0:
                    progress(done, total)
        finally:
            log.setMuted(False)

        try:
            self.index_path.write_text(
                json.dumps({"version": INDEX_VERSION, "grps": new_grps, "dxps": new_dxps}),
                encoding="utf-8",
            )
        except OSError:
            pass
        if progress:
            progress(total, total)

        self.grp_entries = {rel: d["entries"] for rel, d in new_grps.items()}
        self.dxp_names = {rel: d["names"] for rel, d in new_dxps.items()}
        self._rebuild_lookup()
        n_models = sum(1 for v in self.name_index.values() for _n, _g, c in v if c in MODEL_CLASS_IDS)
        status(
            f"Asset index ready: {len(self.grp_entries)} model packs, {n_models} models, "
            f"{len(self.tex_index)} textures ({reused} files from cache"
            + (f", {failed} unreadable" if failed else "")
            + ")"
        )

    def _rebuild_lookup(self) -> None:
        self.name_index.clear()
        self.tex_index.clear()
        for grp, entries in self.grp_entries.items():
            for item in entries:
                if isinstance(item, dict):
                    name, cid = item["name"], item["class_id"]
                else:
                    name, cid = item[0], item[1]
                self.name_index.setdefault(name.lower(), []).append((name, grp, cid))
        for dxp, names in self.dxp_names.items():
            for n in names:
                cleaned = _clean_tex_name(n)
                if cleaned:
                    self.tex_index.setdefault(cleaned, []).append(dxp)

    # ------------------------------------------------------------------ animations (.a2d / .anm)
    def find_a2d(self, ref: AssetRef) -> list[tuple[str, str, dict]]:
        """Anim2Data resources for a model: '<model>_anim' and '<model>_anim*', same-GRP first."""
        stem = ref.name.lower()
        if stem.endswith("_dynmodel"):
            stem = stem[:-9]
        want = stem + "_anim"
        a2d_id = Anim2Data.staticClassId
        found: list[tuple[str, str, dict]] = []
        seen: set = set()

        def take(grp_rel: str, item) -> None:
            if not isinstance(item, dict) or item["class_id"] != a2d_id:
                return
            lname = item["name"].lower()
            if (lname == want or lname.startswith(want + "_")) and (lname, grp_rel) not in seen:
                seen.add((lname, grp_rel))
                found.append((item["name"], grp_rel, item))

        for item in self.grp_entries.get(ref.grp, []):
            take(ref.grp, item)
        if not found:
            for lname, lst in self.name_index.items():
                if lname == want or lname.startswith(want + "_"):
                    for n, g, c in lst:
                        if c == a2d_id:
                            for item in self.grp_entries.get(g, []):
                                if isinstance(item, dict) and item["name"] == n:
                                    take(g, item)
        return found

    def find_animtree(self, ref: AssetRef) -> Optional[tuple[str, str, dict]]:
        """AnimChar (.anm animtree) resource of a model: '<model>_animtree'."""
        stem = ref.name.lower()
        if stem.endswith("_dynmodel"):
            stem = stem[:-9]
        want = stem + "_animtree"
        anm_id = AnimChar.staticClassId

        def pick(grp_rel: str):
            for item in self.grp_entries.get(grp_rel, []):
                if isinstance(item, dict) and item["class_id"] == anm_id and item["name"].lower() == want:
                    return item["name"], grp_rel, item
            return None

        hit = pick(ref.grp)
        if hit:
            return hit
        for _n, g, c in self.name_index.get(want, []):
            if c == anm_id:
                hit = pick(g)
                if hit:
                    return hit
        return None

    # ------------------------------------------------------------------ resolving
    def _models_named(self, lname: str, reason: str) -> list[AssetRef]:
        return [AssetRef(n, g, c, reason) for n, g, c in self.name_index.get(lname, []) if c in MODEL_CLASS_IDS]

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
            for s in stems:
                for grp, entries in self.grp_entries.items():
                    gs = _stem(grp)
                    if gs == s or gs.endswith("_" + s):
                        models = []
                        for item in entries:
                            name = item["name"] if isinstance(item, dict) else item[0]
                            cid = item["class_id"] if isinstance(item, dict) else item[1]
                            if cid in MODEL_CLASS_IDS:
                                models.append((name, cid))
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
                    for lname, lst in self.name_index.items()
                    if s in lname
                    for n, g, c in lst
                    if c in MODEL_CLASS_IDS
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
                    for lname, lst in self.name_index.items()
                    if n in lname
                    for nm, g, c in lst
                    if c in MODEL_CLASS_IDS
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
                for lname, lst in self.name_index.items():
                    m_tokens = set(re.findall(r"[a-z0-9]+", lname))
                    overlap = wid_tokens.intersection(m_tokens)
                    if len(overlap) >= len(wid_tokens) - 1 and len(overlap) >= 2:
                        for nm, g, c in lst:
                            if c in MODEL_CLASS_IDS:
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
                for n, g, c in self.name_index.get(stem + suf, [])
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
            for n, g, c in self.name_index.get(stem + "_xray", [])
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
        for _n, g, c in self.name_index.get(want, []):
            if c != col_id:
                continue
            for item in self.grp_entries.get(g, []):
                if isinstance(item, dict) and item["name"].lower() == want and item["class_id"] == col_id:
                    return item["name"], g, item
        return None

    def all_models(self) -> list[AssetRef]:
        out = [AssetRef(n, g, c) for lst in self.name_index.values() for n, g, c in lst if c in MODEL_CLASS_IDS]
        out.sort(key=lambda r: r.name.lower())
        return out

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
