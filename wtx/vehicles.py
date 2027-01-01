"""Vehicle catalog.

This is the logic of NotNekroz/War-Thunder-Vehicle-Explorer (main.py / VehicleLook.py /
LoadoutSearch.py) with the GUI removed, so it can be driven by the combined window:

  * unpack the BLK/CSV data out of the game's vromfs with wt_ext_cli.exe
  * work out display names, nations, vehicle types and model ids
  * resolve each vehicle's weapons

The unpacked data is kept in a cache folder keyed by the vromfs file sizes/mtimes, so only the
first launch (or the first launch after a game update) has to run wt_ext_cli.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import pickle
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from vehicle_core.Icons import IconStore, avif_supported, unpack_icons
from vehicle_core.Loadout import LoadoutData, load_loadout
from vehicle_core.LoadoutSearch import (
    build_file_index,
    get_vehicle_weapons,
    load_all_localizations,
    load_localizations_from_vromfs,
    resolve_display_name,
    resolve_file_from_index,
)
from vehicle_core.VehicleLook import (
    NATION_NAMES,
    extract_file_details,
    load_nations_from_shop,
    run_wt_ext,
)

Status = Callable[[str], None]

VEHICLE_TYPES = ["Planes", "Tanks", "Helicopters", "Ships", "Infantry", "Non-Playable / NPC"]

# Confirmed drivable / controllable Infantry-mode units (moved from Non-Playable / NPC into Infantry).
INFANTRY_VEHICLE_IDS = {
    "us_hummer_h1",
    "ussr_ural_4320",
    "uav_inf_recon_drone",
    "dji_mavic_2",
    "uav_inf_fpv_strike_drone",
    "uav_inf_strike_drone",
}

IGNORE_KEYWORDS = {"metaparts", "dummy", "nt", "event", "dm_parts", "killstreak"}


def is_ignored(vid: str) -> bool:
    """Checks for explicit dummy and meta part entries."""
    if not vid:
        return True
    lower = vid.lower()
    if re.search(r"(?:^|[_.-])nt(?:[_.-]|$)", lower):
        return True
    for kw in IGNORE_KEYWORDS:
        if kw != "nt" and kw in lower:
            return True
    return False


def is_weapon_or_preset_blk(fpath: Path, work_dir: Path | None = None) -> bool:
    """Uses LoadoutSearch file path and BLK structure logic to identify non-vehicle weapon files."""
    if work_dir is not None:
        try:
            rel_path = fpath.relative_to(work_dir)
        except ValueError:
            rel_path = fpath
    else:
        rel_path = fpath
    rel = "/" + rel_path.as_posix().lower()
    parent = fpath.parent.as_posix().lower()

    # 1. Path-based check for weapon preset folders
    if any(k in rel for k in ("weaponry", "weapon_presets", "weapons", "presets", "payloads", "/fx/", "/templates/", "/config/")):
        return True

    # NPC unit BLKs (air_defence, wheeled_vehicles, tracked_vehicles, radars) contain inline weapon{} blocks
    # alongside model:t="..."; they are real units, never weapon preset files.
    if parent.endswith(_NPC_VEHICLE_FOLDERS):
        return False

    # 2. Structural content inspection
    try:
        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(4096).lower()
            # Preset files contain root-level weapon declarations
            if "weapon{" in content or "weapon {" in content or "weapon_preset" in content:
                # Ensure it's not a full vehicle BLK that merely defines weapon slots
                if not any(k in content for k in ("flightmodel", 'type:t="tank"', 'type:t="ship"', 'type:t="helicopter"', "ishelicopter:b=yes")):
                    return True
    except Exception:
        pass

    return False


@dataclass
class Vehicle:
    id: str
    name: str
    model_id: str
    nation: str
    type: str
    path: Path
    non_techtree: bool = False


def classify_vehicle_type(file_path: Path) -> str:
    """Classifies a playable vehicle file into Planes, Tanks, Helicopters, or Ships."""
    path_str = str(file_path).replace("\\", "/").lower()
    file_stem = file_path.stem.lower()

    if "/tankmodels/" in path_str or "/tanks/" in path_str or "tank_" in file_stem:
        return "Tanks"
    if "/ships/" in path_str or "/boats/" in path_str or "/navy/" in path_str:
        return "Ships"
    if "/helicopters/" in path_str or file_stem.startswith(
        (
            "ah_", "mi_", "ka_", "uh_", "bo_", "tiger_", "z_", "ab_", "a_129", "eurocopter",
            "hkp", "lynx", "g_lynx", "sa_341", "sa_342", "wasp", "scout", "rooivalk",
        )
    ):
        return "Helicopters"

    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read(2048).lower()
            if 'type:t="helicopter"' in content or "ishelicopter:b=yes" in content:
                return "Helicopters"
            if 'type:t="tank"' in content or 'vehicletype:t="tank"' in content:
                return "Tanks"
            if 'type:t="ship"' in content or 'type:t="boat"' in content:
                return "Ships"
    except Exception:
        pass

    return "Planes"


# Keys such as model:t="..." / bombModel:t="..." inside a weapon BLK
_MODEL_KEY_RE = re.compile(r'^\s*"?([A-Za-z0-9_]*model[A-Za-z0-9_]*)"?\s*:\s*t\s*=\s*"([^"]+)"', re.I | re.M)

_VEHICLE_DIRS = (
    "flightmodels/", "tankmodels/", "tanks/", "helicopters/", "ships/",
    "wheeled_vehicles/", "tracked_vehicles/", "air_defence/", "radars/",
)

# --- which BLKs are real vehicles (playable tech-tree + optional non-techtree / NPC units) -----------------
# * Playable vehicles lie directly in _VEHICLE_FOLDERS and are listed in shop.blk.
# * Non-techtree / NPC vehicles live in _VEHICLE_FOLDERS (not in shop.blk: aircraft carriers, drones, towed guns,
#   AI SAMs, cargo ships, test/unreleased units) or in _NPC_VEHICLE_FOLDERS (wheeled_vehicles, tracked_vehicles,
#   air_defence, radars). Both sets are indexed and cached together so the UI checkbox filters them instantaneously.
LIST_VERSION = 7
_VEHICLE_FOLDERS = ("/gamedata/flightmodels", "/gamedata/units/tankmodels", "/gamedata/units/ships")
_NPC_VEHICLE_FOLDERS = (
    "/gamedata/units/wheeled_vehicles",
    "/gamedata/units/tracked_vehicles",
    "/gamedata/units/air_defence",
    "/gamedata/units/radars",
)
_ALL_VEHICLE_FOLDERS = _VEHICLE_FOLDERS + _NPC_VEHICLE_FOLDERS


_GENERIC_UNIT_NAMES = {
    "vehicle", "aaa", "aa", "spaa", "tank", "light tank", "medium tank", "heavy tank",
    "tank destroyer", "spg", "mlrs", "light ac", "armored car", "armoured car",
    "artillery", "howitzer", "anti-tank gun", "at gun", "truck", "carrier",
    "aircraft carrier", "cargo ship", "destroyer", "cruiser", "battleship",
    "light cruiser", "heavy cruiser", "patrol boat", "torpedo boat", "ship", "boat",
    "landing craft", "landing ship", "torpedo cutter", "gunboat", "barge", "radar",
    "pillbox", "bunker", "fortification", "machine gun", "half-track", "halftrack",
    "apc", "train", "locomotive", "wagon", "transport", "freighter", "tanker",
    "sub", "submarine", "coastal gun", "gun", "armored vehicle", "howitzer battery",
    "air defence", "anti-aircraft", "supply truck",
}

_ID_NATION_PREFIXES: tuple[tuple[str, str, bool], ...] = (
    # (prefix, nation_name, strip_from_display_name)
    ("germ_", "Germany", True),
    ("ger_", "Germany", True),
    ("ussr_", "USSR", True),
    ("uss_", "USA", False),
    ("us_", "USA", True),
    ("hms_", "Britain", False),
    ("uk_", "Britain", True),
    ("ijn_", "Japan", False),
    ("jpn_", "Japan", True),
    ("jp_", "Japan", True),
    ("cn_", "China", True),
    ("fr_", "France", True),
    ("italy_", "Italy", True),
    ("it_", "Italy", True),
    ("sw_", "Sweden", True),
    ("il_", "Israel", True),
)

# Trailing variant suffixes -> human-readable parenthetical tags (longest first)
_VARIANT_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("_longrange_helipad", "Long-Range Helipad"),
    ("_skeleton_turrets", "Skeleton Turrets"),
    ("_increased_pitch", "Increased Pitch"),
    ("_noground_light", "No Ground, Light"),
    ("_destroyed_unit", "Destroyed"),
    ("_awning_ammo_carrier", "Ammo"),
    ("_china_rocaf", "ROCAF"),
    ("_china_plaaf", "PLAAF"),
    ("_fuel_carrier", "Fuel"),
    ("_no_weapons", "No Weapons"),
    ("_gear_test", "Gear Test"),
    ("_coastfort", "Coastal Fort"),
    ("_sandfort2", "Sand Fort 2"),
    ("_sandfort", "Sand Fort"),
    ("_luftwaffe", "Luftwaffe"),
    ("_no_radio", "No Radio"),
    ("_airfield", "Airfield"),
    ("_tutorial", "Tutorial"),
    ("_noground", "No Ground"),
    ("_helipad", "Helipad"),
    ("_damaged", "Damaged"),
    ("_armored", "Armored"),
    ("_finland", "Finland"),
    ("_romania", "Romania"),
    ("_france", "France"),
    ("_noguns", "No Guns"),
    ("_no_guns", "No Guns"),
    ("_snowed", "Snow"),
    ("_hockey", "Hockey"),
    ("_rocket", "Rocket"),
    ("_versus", "Versus"),
    ("_fallen", "Fallen"),
    ("_board", "Flatbed"),
    ("_naval", "Naval"),
    ("_empty", "Empty"),
    ("_light", "Light"),
    ("_heavy", "Heavy"),
    ("_snow", "Snow"),
    ("_tent", "Tent"),
    ("_test", "Test"),
    ("_30mm", "30mm"),
    ("_ec", "EC"),
    ("_ai", "AI"),
)

_TOKEN_MAP: dict[str, str] = {
    "aircraftcarrier": "Aircraft Carrier",
    "halftrack": "Half-Track",
    "flakpanzer38": "Flakpanzer 38",
    "flak38": "Flak 38",
    "flak43": "Flak 43",
    "flak36": "Flak 36",
    "20mmx4": "4x 20mm",
    "opelblitz": "Opel Blitz",
    "kubelwagen": "Kübelwagen",
    "motobike": "Motorbike",
    "searchlight": "Searchlight",
    "panter": "Panther",
    "katusha": "Katyusha",
    "pziif": "Pz.II F",
    "pziiij": "Pz.III J",
    "pzivc": "Pz.IV C",
    "pzivh": "Pz.IV H",
    "pzv": "Pz.V",
    "marderiii": "Marder III",
    "stugiii": "StuG III",
    "stugiiid": "StuG III D",
    "stugiv": "StuG IV",
    "tigeri": "Tiger I",
    "tigerii": "Tiger II",
    "sdkfz62": "Sd.Kfz. 6/2",
    "sdkfz71": "Sd.Kfz. 7/1",
    "sdkfz": "Sd.Kfz.",
    "zis5": "ZiS-5",
    "zil": "ZiL",
    "gaz": "GAZ",
    "t34": "T-34",
    "t60": "T-60",
    "t70m": "T-70M",
    "bt7": "BT-7",
    "ba10": "BA-10",
    "ba64": "BA-64",
    "is2": "IS-2",
    "isu152": "ISU-152",
    "kv1": "KV-1",
    "kv1s": "KV-1S",
    "kv2": "KV-2",
    "su76": "SU-76",
    "su85": "SU-85",
    "su100": "SU-100",
    "mode41": "mod. 1941",
    "mode43": "mod. 1943",
    "t89": "Type 89",
    "t95": "Type 95",
    "t96": "Type 96",
    "t97": "Type 97",
    "t88": "Type 88",
    "t3": "Type 3",
    "igo": "I-Go",
    "hago": "Ha-Go",
    "chiha": "Chi-Ha",
    "mki": "Mk I",
    "mkii": "Mk II",
    "mk1": "Mk I",
    "mk9c": "Mk IXc",
    "mk": "Mk",
    "wc51": "WC-51",
    "fat2": "FAT-2",
    "stuart6": "Stuart VI",
    "76w": "(76) W",
    "72k": "72-K",
    "61k": "61-K",
    "52k": "52-K",
    "mpq46": "MPQ-46",
    "75v": "75V",
    "pr498": "Pr. 498",
    "med": "Medical",
    "aa": "AA",
    "aaa": "AAA",
    "at": "AT",
    "apc": "APC",
    "an": "AN",
    "bp": "BP",
    "bmp": "BMP",
    "bcna": "BCNA",
    "dd": "DD",
    "dji": "DJI",
    "ec": "EC",
    "fpv": "FPV",
    "gmc": "GMC",
    "hmmwv": "HMMWV",
    "hms": "HMS",
    "ijn": "IJN",
    "plaaf": "PLAAF",
    "rocaf": "ROCAF",
    "sam": "SAM",
    "snr": "SNR",
    "ss": "SS",
    "te1": "TE1",
    "uav": "UAV",
    "ucav": "UCAV",
    "uss": "USS",
    "wam": "WAM",
    "am42": "AM-42",
    "db": "DB",
    "il": "IL",
    "mig": "MiG",
    "lagg": "LaGG",
    "me": "Me",
    "mi": "Mi",
    "la": "La",
    "su": "Su",
    "pv": "PV",
    "sb2c": "SB2C",
    "tbd": "TBD",
    "gh": "GH",
    "ps": "PS",
    "sht": "Sht",
}

_UPPER_CODE_RE = re.compile(r"^(?:[a-z]{1,3}\d+[a-z\d]*|\d+[a-z]{1,2})$", re.I)


def _infer_nation_from_id(vid: str) -> str | None:
    low = vid.lower()
    for pref, nation, _strip in _ID_NATION_PREFIXES:
        if low.startswith(pref):
            return nation
    return None


def _lookup_specific_loc(vid: str, folder: str, names_map: dict[str, str]) -> str | None:
    """Return an official localized vehicle name, rejecting generic HUD tags like 'AAA' or 'Vehicle'."""
    low = vid.lower()
    bases = [low]
    if "_" in low:
        bases.append(low.replace("_", "-"))
    if "-" in low:
        bases.append(low.replace("-", "_"))
    prefs = [""] + ([f"{folder}/"] if folder else []) + [
        "ships/", "tankmodels/", "wheeled_vehicles/", "tracked_vehicles/", "air_defence/", "radars/",
    ]
    for base in bases:
        for pref in prefs:
            for suf in ("_shop", "_0", "_1", "_2", ""):
                val = names_map.get(f"{pref}{base}{suf}")
                if not val:
                    continue
                cleaned = val.replace("\xa0", " ").strip()
                if cleaned and cleaned.lower() not in _GENERIC_UNIT_NAMES:
                    return cleaned
    return None


def _humanize_npc_id(vid: str) -> str:
    """Turn an unlocalized NPC unit ID like 'fr_aircraftcarrier_foch' into 'Aircraft Carrier Foch'."""
    s = vid.lower()
    tags: list[str] = []

    # Pull off trailing variant suffixes into parenthetical tags
    for _ in range(3):
        matched = False
        for suf, label in _VARIANT_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[: -len(suf)]
                if label not in tags:
                    tags.insert(0, label)
                matched = True
                break
        if not matched:
            break

    # Strip nation prefix (except naval hull prefixes USS/HMS/IJN which belong in the name)
    for pref, _nation, strip_it in _ID_NATION_PREFIXES:
        if s.startswith(pref) and strip_it:
            s = s[len(pref):]
            break

    # Strip redundant Gaijin wrapper prefixes
    if s.startswith("unit_"):
        s = s[5:]
    s = s.replace("uav_inf_", "uav_")

    # Normalize special patterns before tokenizing
    m_fish = re.fullmatch(r"fishboat(\d+)", s)
    if m_fish:
        base = f"Fishing Boat {m_fish.group(1)}"
        return f"{base} ({', '.join(tags)})" if tags else base

    # Strip trailing Gaijin asset suffix '_a' only on standalone vehicle IDs (keep wagon_a, flex_a, buoy_a, tram_a)
    if s.endswith("_a") and not any(k in s for k in ("wagon", "flex", "buoy", "tram", "passenger", "damaged", "burned", "burnt", "tiger")):
        s = s[:-2]

    tokens = [t for t in s.split("_") if t]
    out: list[str] = []
    for tok in tokens:
        if "-" in tok:
            sub = []
            for part in tok.split("-"):
                if part in _TOKEN_MAP:
                    sub.append(_TOKEN_MAP[part])
                elif _UPPER_CODE_RE.match(part) and not part.endswith("mm"):
                    sub.append(part.upper())
                else:
                    sub.append(part.capitalize())
            out.append("-".join(sub))
        elif tok in _TOKEN_MAP:
            out.append(_TOKEN_MAP[tok])
        elif re.fullmatch(r"\d+mm", tok):
            out.append(tok.lower())
        elif _UPPER_CODE_RE.match(tok):
            out.append(tok.upper())
        else:
            out.append(tok.capitalize())

    base = " ".join(out) or vid
    # Clean up common redundant phrasing like 'AA GMC Gepard' / 'DD Sims' / 'Type 1936 Z20'
    base = re.sub(r"\b(USS|HMS|IJN) DD\b", r"\1", base)
    return f"{base} ({', '.join(tags)})" if tags else base


def _resolve_npc_name(vid: str, folder: str, names_map: dict[str, str]) -> str:
    """Resolve a human-readable display name for a Non-Playable / NPC vehicle."""
    low = vid.lower()

    # Check if there is a variant suffix we should preserve even when the base/full ID maps to the same name
    tags: list[str] = []
    base = low
    for _ in range(3):
        matched = False
        for suf, label in _VARIANT_SUFFIXES:
            if base.endswith(suf) and len(base) > len(suf):
                base = base[: -len(suf)]
                if label not in tags:
                    tags.insert(0, label)
                matched = True
                break
        if not matched:
            break

    # Tier 1: direct official specific name in units.csv
    direct = _lookup_specific_loc(low, folder, names_map)
    if direct:
        # Distinguish variants whose units.csv string is identical to the base unit (e.g. *_ai carriers, *_ammo/*_fuel trucks)
        if tags:
            base_loc = _lookup_specific_loc(base, folder, names_map)
            if base_loc and base_loc == direct and not any(t.lower() in direct.lower() for t in tags):
                return f"{direct} ({', '.join(tags)})"
            if any(low.endswith(s) for s in ("_ai", "_ec", "_tutorial", "_awning_ammo_carrier", "_fuel_carrier", "_board", "_tent", "_finland", "_luftwaffe", "_france")):
                if not any(t.lower() in direct.lower() for t in tags):
                    return f"{direct} ({', '.join(tags)})"
        return direct

    # Tier 2: official name of the base vehicle + variant tag
    if base != low:
        base_loc = _lookup_specific_loc(base, folder, names_map)
        if base_loc:
            return f"{base_loc} ({', '.join(tags)})" if tags else base_loc

    # Tier 3: rule-based humanizer
    return _humanize_npc_id(vid)


def load_shop_ids(work_dir: Path) -> set[str]:
    """Every word (lower case) that appears in a file named shop.* of the unpacked data. Vehicle ids are among them."""
    ids: set[str] = set()
    for p in work_dir.rglob("*"):
        if p.is_file() and p.stem.lower() == "shop":
            try:
                ids.update(t.lower() for t in re.findall(r"[A-Za-z0-9_\-\.]+", p.read_text(encoding="utf-8", errors="ignore")))
            except OSError:
                pass
    return ids

# --- what the unpacked-data cache keeps -------------------------------------------------------------------------
# wt_ext_cli unpacks every file of gamedata/ and config/. The app only ever reads the BLK text files there (vehicles,
# weapons, presets, nations) plus the few files whose NAME marks them as nation / tech-tree data (any extension).
# Everything else is deleted right after the unpack, so the cache holds what tanks and jets need and nothing more.
# CACHE_LAYOUT is part of the cache signature: raising it makes older caches rebuild once.
CACHE_LAYOUT = 4
KEEP_SUFFIXES = (".blk", ".blkx")
KEEP_STEMS = ("shop", "techtree", "char", "units")        # read by VehicleLook.load_nations_from_shop (any suffix)
SKIP_DIRS: tuple = (
    "/flightmodels/fm/",
    "/flightmodels/dm/",
    "/flightmodels/performance/",
    "/flightmodels/exhausteffects/",
    "/flightmodels/fueldumping/",
    "/units/humans/",
    "/units/structures/",
    "/units/infantry/",
    "/units/phys_obj/",
)


def find_wt_ext(root: Path) -> Path | None:
    # Check if running as a compiled PyInstaller EXE
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            meipass_exe = Path(sys._MEIPASS) / "wt_ext_cli.exe"
            if meipass_exe.is_file():
                return meipass_exe
        exe_dir_cli = Path(sys.executable).parent / "wt_ext_cli.exe"
        if exe_dir_cli.is_file():
            return exe_dir_cli

    for cand in (
        root / "wt_ext_cli.exe",
        Path.cwd() / "wt_ext_cli.exe",
        Path(__file__).parent / "wt_ext_cli.exe",
    ):
        if cand.is_file():
            return cand
    return None


def looks_like_wt_dir(p: Path) -> bool:
    return p.is_dir() and (p / "aces.vromfs.bin").exists()


class VehicleCatalog:
    def __init__(self, wt_dir: Path, wt_ext: Path, cache_root: Path):
        self.wt_dir = Path(wt_dir)
        self.wt_ext = Path(wt_ext)
        self.cache_root = Path(cache_root)
        self.work_dir: Path | None = None
        self.vehicles: list[Vehicle] = []
        self.names_map: dict[str, str] = {}
        self.nations_map: dict[str, str] = {}
        self.file_index: dict[str, Path] = {}
        self._loadouts: dict[str, LoadoutData | None] = {}
        self._loadouts_lock = threading.Lock()
        self.icons: IconStore | None = None      # weapon icons (gameuiskin); None until extract() ran

    # ------------------------------------------------------------------ extraction
    def _signature(self) -> str:
        parts = []
        for name in ("aces.vromfs.bin", "char.vromfs.bin", "lang.vromfs.bin", "ui/atlases.vromfs.bin"):
            p = self.wt_dir / name
            if p.exists():
                st = p.stat()
                parts.append(f"{name}:{st.st_size}:{int(st.st_mtime)}")
        lang_vromfs = self.wt_dir / "lang.vromfs.bin"
        lang_dir = self.wt_dir / "lang"
        if not lang_vromfs.exists() and lang_dir.exists():
            parts.append(f"lang_dir:{sum(1 for _ in lang_dir.glob('*.csv'))}")
        parts.append(f"layout:{CACHE_LAYOUT}:{'/'.join(SKIP_DIRS)}")
        return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]

    def extract(self, status: Status, use_cache: bool = True) -> None:
        """Unpack gamedata / config / lang."""
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.work_dir = self.cache_root / f"gamedata_{self._signature()}"
        marker = self.work_dir / ".complete"

        if use_cache and marker.exists():
            status(f"Using cached game data ({self.work_dir.name})")
            self._prepare_icons(status)
            return

        for old in self.cache_root.glob("gamedata_*"):
            shutil.rmtree(old, ignore_errors=True)
        self.work_dir.mkdir(parents=True, exist_ok=True)

        # Unpack only the needed aces/char subfolders in parallel (lang.vromfs & atlases.vromfs are read directly in RAM / by byte offset!)
        from concurrent.futures import ThreadPoolExecutor

        status("Unpacking aces.vromfs.bin & char.vromfs.bin in parallel...")
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_fm = pool.submit(
                run_wt_ext, self.wt_ext, self.wt_dir / "aces.vromfs.bin", self.work_dir,
                folder_subpath="gamedata/flightmodels", fmt="BlkText",
            )
            f_units = pool.submit(
                run_wt_ext, self.wt_ext, self.wt_dir / "aces.vromfs.bin", self.work_dir,
                folder_subpath="gamedata/units", fmt="BlkText",
            )
            f_wpn = pool.submit(
                run_wt_ext, self.wt_ext, self.wt_dir / "aces.vromfs.bin", self.work_dir,
                folder_subpath="gamedata/weapons", fmt="BlkText",
            )
            f_char = pool.submit(
                run_wt_ext, self.wt_ext, self.wt_dir / "char.vromfs.bin", self.work_dir,
                folder_subpath="config", fmt="BlkText",
            )
            ok_aces = f_fm.result() and f_units.result() and f_wpn.result()
            ok_char = f_char.result()

        if not ok_aces:
            # Fallback to single gamedata pass if subfolder filtering failed
            if not run_wt_ext(self.wt_ext, self.wt_dir / "aces.vromfs.bin", self.work_dir,
                              folder_subpath="gamedata", fmt="BlkText"):
                shutil.rmtree(self.work_dir, ignore_errors=True)
                raise RuntimeError("wt_ext_cli.exe failed to unpack aces.vromfs.bin.")
        if not ok_char:
            status("[warning] could not unpack char.vromfs.bin")

        self._prune_unpacked(status)
        marker.write_text("ok")
        self._prepare_icons(status)

    def _prune_unpacked(self, status: Status) -> None:
        """Delete unpacked files the app never reads (works on both flat and *.vromfs.bin_u layouts)."""
        before = after = kept = dropped = 0
        roots = [
            self.work_dir / "gamedata",
            self.work_dir / "config",
            self.work_dir / "aces.vromfs.bin_u",
            self.work_dir / "char.vromfs.bin_u",
        ]
        for root in roots:
            if not root.is_dir():
                continue
            is_char = root.name.lower().startswith("char") or root.name.lower() == "config"
            for f in root.rglob("*"):
                if not f.is_file():
                    continue
                size = f.stat().st_size
                before += size
                rel = "/" + f.relative_to(self.work_dir).as_posix().lower() + "/"
                if is_char:
                    wanted = f.stem.lower() in KEEP_STEMS
                else:
                    wanted = (f.suffix.lower() in KEEP_SUFFIXES or f.stem.lower() in KEEP_STEMS) \
                        and not any(d in rel for d in SKIP_DIRS)
                if wanted:
                    kept += 1
                    after += size
                else:
                    dropped += 1
                    try:
                        f.unlink()
                    except OSError:
                        after += size
            for d in sorted((x for x in root.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
                try:
                    d.rmdir()
                except OSError:
                    pass
        status(f"Game-data cache trimmed: kept {kept} files ({after / 1048576:.1f} MB), "
               f"dropped {dropped} ({(before - after) / 1048576:.1f} MB)")

    def _prepare_icons(self, status: Status) -> None:
        """Weapon icons are optional: read directly from ui/atlases.vromfs.bin by byte offset (0 files extracted)."""
        try:
            self.icons = IconStore.for_work_dir(self.work_dir, wt_dir=self.wt_dir)
            if not self.icons.available():
                unpack_icons(self.wt_dir, self.wt_ext, self.work_dir, status)
                self.icons = IconStore.for_work_dir(self.work_dir)
            if self.icons.available() and not avif_supported():
                status("[warning] Pillow cannot decode AVIF - weapon icons will be missing "
                       "(pip install -U pillow, or pip install pillow-avif-plugin)")
        except Exception as e:              # noqa: BLE001
            status(f"[warning] weapon icons skipped: {type(e).__name__}: {e}")

    def clear_cache(self) -> None:
        for old in self.cache_root.glob("gamedata_*"):
            shutil.rmtree(old, ignore_errors=True)

    # ------------------------------------------------------------------ scanning
    def scan(self, status: Status) -> list[Vehicle]:
        """Build the vehicle list from the unpacked data (with caching)."""
        assert self.work_dir is not None, "extract() first"

        cache_file = self.work_dir / "catalog_cache.pkl"

        # Try loading from cache if it exists
        if cache_file.exists():
            status("Loading cached localizations, nations, and vehicle indices...")
            try:
                with open(cache_file, "rb") as f:
                    cached_data = pickle.load(f)
                if cached_data.get("list_version") == LIST_VERSION:
                    self.names_map = cached_data["names_map"]
                    self.nations_map = cached_data["nations_map"]
                    self.file_index = cached_data["file_index"]
                    self.vehicles = cached_data["vehicles"]
                    n_non_tt = sum(1 for v in self.vehicles if getattr(v, "non_techtree", False))
                    status(f"{len(self.vehicles) - n_non_tt} tech-tree + {n_non_tt} non-techtree/NPC vehicles found (loaded from cache)")
                    return self.vehicles
                status("Vehicle list rules changed - rebuilding the vehicle index...")
            except Exception as e:
                status(f"[warning] Failed to load cache, re-scanning: {e}")

        # Otherwise, perform the full scan (localization read straight from lang.vromfs.bin in RAM)
        status("Reading localization...")
        lang_vromfs = self.wt_dir / "lang.vromfs.bin"
        if lang_vromfs.is_file():
            self.names_map = load_localizations_from_vromfs(lang_vromfs)
        elif (self.work_dir / "lang").is_dir():
            self.names_map = load_all_localizations(self.work_dir / "lang")
        elif (self.wt_dir / "lang").is_dir():
            self.names_map = load_all_localizations(self.wt_dir / "lang")
        else:
            self.names_map = {}
        status("Reading nations...")
        self.nations_map = load_nations_from_shop(self.work_dir)
        status("Indexing weapon files...")
        self.file_index = build_file_index(self.work_dir)

        status("Sorting vehicles by nation and type...")
        vehicles: list[Vehicle] = []
        seen: set[str] = set()
        shop_ids = load_shop_ids(self.work_dir)
        if not shop_ids:
            status("[warning] no shop.blk found - cannot distinguish tech-tree from non-techtree vehicles")
        skipped_data = 0

        # Process playable _VEHICLE_FOLDERS before _NPC_VEHICLE_FOLDERS so a tech-tree unit
        # always wins if an old low-poly AI copy shares the same filename.
        cand_files: list[tuple[int, Path, bool]] = []
        for fpath in self.work_dir.rglob("*"):
            if not fpath.is_file() or fpath.suffix.lower() not in (".blk", ".blkx"):
                continue

            parent = fpath.parent.as_posix().lower()
            if parent.endswith(_VEHICLE_FOLDERS):
                cand_files.append((0, fpath, False))
            elif parent.endswith(_NPC_VEHICLE_FOLDERS):
                cand_files.append((1, fpath, True))
            else:
                rel = str(fpath).replace("\\", "/").lower()
                if any(x in rel for x in _VEHICLE_DIRS):
                    skipped_data += 1                  # fm / dm / effect data, ship debris, weaponpresets

        cand_files.sort(key=lambda t: (t[0], t[1].as_posix().lower()))

        # Inspect candidate vehicle BLKs in parallel (I/O-bound across ~3,500 files)
        from concurrent.futures import ThreadPoolExecutor

        def _inspect_candidate(item):
            _prio, fpath, is_npc_folder = item
            if is_weapon_or_preset_blk(fpath, self.work_dir):
                return None
            vid = fpath.stem.lower()
            if vid.endswith("_default") or is_ignored(vid):
                return None
            model_id, file_nation = extract_file_details(fpath)
            non_techtree = is_npc_folder or (bool(shop_ids) and vid not in shop_ids)
            if vid in INFANTRY_VEHICLE_IDS:
                vtype = "Infantry"
            elif non_techtree:
                vtype = "Non-Playable / NPC"
            else:
                vtype = classify_vehicle_type(fpath)
            return (vid, fpath, is_npc_folder, non_techtree, model_id, file_nation, vtype)

        with ThreadPoolExecutor(max_workers=8) as pool:
            inspected = list(pool.map(_inspect_candidate, cand_files))

        for res in inspected:
            if res is None:
                continue
            vid, fpath, _is_npc_folder, non_techtree, model_id, file_nation, vtype = res
            if vid in seen:
                continue
            seen.add(vid)

            if non_techtree:
                name = _resolve_npc_name(vid, fpath.parent.name.lower(), self.names_map)
            else:
                name = (
                    self.names_map.get(vid)
                    or self.names_map.get(vid.replace("_", "-"))
                    or self.names_map.get(f"{vid}_shop")
                    or vid
                )
            nation = (
                self.nations_map.get(vid)
                or self.nations_map.get(vid.replace("_", "-"))
                or (_infer_nation_from_id(vid) if non_techtree else None)
                or (file_nation if file_nation != "N/A" else None)
                or "N/A"
            )
            vehicles.append(Vehicle(vid, name, model_id, nation, vtype, fpath, non_techtree))

        vehicles.sort(key=lambda v: v.name)
        self.vehicles = vehicles

        # Save everything to cache for future launches
        try:
            with open(cache_file, "wb") as f:
                pickle.dump({
                    "names_map": self.names_map,
                    "nations_map": self.nations_map,
                    "file_index": self.file_index,
                    "vehicles": self.vehicles,
                    "list_version": LIST_VERSION,
                }, f)
        except Exception as e:
            status(f"[warning] Failed to save cache: {e}")

        n_non_tt = sum(1 for v in vehicles if v.non_techtree)
        status(f"{len(vehicles) - n_non_tt} tech-tree + {n_non_tt} non-techtree/NPC vehicles found "
               f"(skipped {skipped_data} data files)")
        return vehicles

    def nations(self) -> list[str]:
        found = {v.nation for v in self.vehicles if v.nation and v.nation != "N/A"}
        ordered = [n for n in NATION_NAMES.values() if n in found]
        return ordered + sorted(found - set(ordered)) + (["N/A"] if any(v.nation == "N/A" for v in self.vehicles) else [])

    # ------------------------------------------------------------------ weapons
    def weapons(self, vehicle: Vehicle) -> list[tuple[str, str]]:
        return get_vehicle_weapons(vehicle.id, self.names_map, self.file_index)

    def weapon_display_name(self, stem: str) -> str | None:
        """Localized name of a weapon BLK stem, or None when the game has no text for it."""
        name = resolve_display_name(stem, self.names_map)
        return None if name == "N/A" else name

    def loadout(self, vehicle: Vehicle) -> LoadoutData | None:
        """Weapon slots, their choices and the pylon / pod nodes each choice shows (read from the vehicle's BLK).

        Cached per vehicle. None when the vehicle's BLK has no WeaponSlots block."""
        with self._loadouts_lock:
            if vehicle.id in self._loadouts:
                return self._loadouts[vehicle.id]

        name_for = self.weapon_display_name

        try:
            data = load_loadout(
                vehicle.path, vehicle.id,
                lambda ref: resolve_file_from_index(ref, self.file_index),
                name_for,
            )
        except Exception:
            data = None
        with self._loadouts_lock:
            self._loadouts[vehicle.id] = data
        return data

    def weapon_model_hints(self, weapon_id: str) -> list[str]:
        """Model names mentioned inside the weapon's BLK."""
        blk = resolve_file_from_index(weapon_id, self.file_index)
        hints: list[str] = []
        if blk and blk.exists():
            try:
                text = blk.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
            for _key, value in _MODEL_KEY_RE.findall(text):
                stem = value.replace("\\", "/").rsplit("/", 1)[-1]
                stem = re.sub(r"\.(blk|blkx|dyn|ri)$", "", stem, flags=re.I)
                if stem and stem not in hints:
                    hints.append(stem)
        return hints