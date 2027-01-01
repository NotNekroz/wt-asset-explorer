"""localize_names.py - Optional post-export localization of material and texture names.

When the user enables "Localize material and texture names" in Settings, this pass runs at the
end of a GLB or OBJ export (after pruning unused textures and renaming materials to their diffuse
stems) to turn raw War Thunder asset identifiers into clean, human-readable localized names:

  su_rvv_md_c.dds                      -> R-74M_c.dds        (material: R-74M)
  su_rvv_md_n.dds                      -> R-74M_n.dds
  converted/su_rvv_md_n_gltf.png       -> converted/R-74M_n_gltf.png
  dynamic_glass_chrome__su_rvv_md      -> R-74M_Glass        (preserves "glass" for plugins)
  mig_29_9_13_interior_c.dds           -> MiG-29_9-13_Interior_c.dds
  su_aku58_adapter_c.dds               -> AKU-58_Adapter_c.dds

Resolution priority:
  1. Active export context map (current vehicle display name + mounted weapons' BLK loc names
     mapped from their 3D model / hint stems, e.g. su_r_74m -> "R-74M" for model su_rvv_md).
  2. Official game localization table (`names_map` from lang.vromfs.bin): exact match, then
     longest underscore-boundary prefix match so `<vehicle_id>_interior` resolves cleanly.
  3. Rule-based humanizer fallback when no official localization entry exists.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
from typing import Callable
from urllib.parse import unquote

try:
    from parse.a2d_anim import read_glb, write_glb
    from parse.tex_prune import _DERIVED_NORMAL_SUFFIXES, _MTL_TEX_KEYS, _mtl_tex_ref, referenced_textures
except ImportError:  # running directly from dae_core/parse
    from a2d_anim import read_glb, write_glb
    from tex_prune import _DERIVED_NORMAL_SUFFIXES, _MTL_TEX_KEYS, _mtl_tex_ref, referenced_textures

Say = Callable[[str], None]

# Channel suffixes kept verbatim on texture filenames so _c / _n / _ao / _a never collide
# (ordered longest-first so _dmg_c matches before _c).
_CHANNEL_SUFFIXES: tuple[str, ...] = (
    "_dmg_c",
    "_dmg_n",
    "_dmg_ao",
    "_dmg_a",
    "_dmg",
    "_ao",
    "_c",
    "_n",
    "_a",
)

# Derived software suffixes (from textures/converted/) — longest first.
_DERIVED_SUFFIXES: tuple[str, ...] = tuple(
    sorted(set(_DERIVED_NORMAL_SUFFIXES) | {"_opaque"}, key=len, reverse=True)
)

# Known image extensions (so extensionless dotted stems like "sd.kfz.234_c" or "mig_29_9.13_c" aren't truncated).
_KNOWN_IMAGE_EXTS: set[str] = {
    ".dds", ".png", ".tga", ".jpg", ".jpeg", ".bmp", ".webp", ".ktx2", ".tif", ".tiff", ".avif", ".exr", ".hdr",
}


def _split_image_ext(filename: str) -> tuple[str, str]:
    """Split `(stem, ext)` only when `Path(filename).suffix` is a known image extension."""
    p = Path(filename)
    if p.suffix.lower() in _KNOWN_IMAGE_EXTS:
        return p.stem, p.suffix
    return p.name, ""

# Nation prefixes commonly prepended to internal weapon / vehicle IDs.
_NATION_PREFIXES: tuple[str, ...] = (
    "ussr_", "germ_", "italy_", "uk_", "us_", "ger_", "fr_", "jpn_", "jp_", "cn_", "it_", "sw_", "il_", "ru_", "ge_", "se_",
)

# Generic localization strings we refuse to accept as specific asset names.
_GENERIC_LOC_NAMES: set[str] = {
    "vehicle", "aaa", "aa", "spaa", "tank", "light tank", "medium tank", "heavy tank",
    "tank destroyer", "spg", "mlrs", "ship", "boat", "aircraft", "plane", "helicopter",
    "missile", "rocket", "bomb", "gun", "cannon", "machine gun", "turret", "pod",
    "pylon", "adapter", "container", "n/a", "none", "null", "default",
}

# Aerospace / weapon designators that join with a following number/code via a hyphen ("kh" + "29" -> "Kh-29").
_HYPHEN_DESIGNATORS: dict[str, str] = {
    "aim": "AIM", "agm": "AGM", "gbu": "GBU", "blu": "BLU", "cbu": "CBU", "lau": "LAU",
    "bru": "BRU", "ter": "TER", "mer": "MER", "adu": "ADU", "agr": "AGR", "atm": "ATM", "adm": "ADM",
    "arm": "ARM", "aam": "AAM", "asm": "ASM", "nsm": "NSM", "jsm": "JSM", "sdb": "SDB", "asw": "ASW",
    "aaq": "AAQ", "alq": "ALQ", "apg": "APG", "egbu": "EGBU",
    "fab": "FAB", "kab": "KAB", "ofab": "OFAB", "rbk": "RBK", "zb": "ZB", "kh": "Kh",
    "rvv": "RVV", "aku": "AKU", "apu": "APU", "bdz": "BDZ", "mbd": "MBD", "ptb": "PTB",
    "ub": "UB", "b": "B", "s": "S", "r": "R", "rb": "RB", "rbs": "RBS", "pl": "PL",
    "ls": "LS", "kd": "KD", "yj": "YJ", "sd": "SD", "sc": "SC", "pc": "PC", "mc": "MC",
    "gp": "GP", "bl": "BL", "bk": "BK", "as": "AS", "r530": "R.530", "matra": "Matra",
    "mig": "MiG", "su": "Su", "yak": "Yak", "tu": "Tu", "il": "Il", "la": "La", "lagg": "LaGG",
    "pe": "Pe", "mi": "Mi", "ka": "Ka", "an": "An", "be": "Be", "f": "F", "fa": "FA",
    "a": "A", "av": "AV", "ah": "AH", "uh": "UH", "ch": "CH", "oh": "OH", "mh": "MH",
    "p": "P", "t": "T", "j": "J", "q": "Q", "z": "Z", "jh": "JH", "jf": "JF", "fc": "FC",
    "bf": "Bf", "fw": "Fw", "me": "Me", "he": "He", "ju": "Ju", "do": "Do", "ar": "Ar",
    "ta": "Ta", "hs": "Hs", "ki": "Ki", "a6m": "A6M", "n1k": "N1K", "j2m": "J2M",
    "g": "G", "mc": "MC", "re": "Re", "sm": "SM", "cr": "CR", "sa": "SA", "se": "SE",
    "d": "D", "ms": "MS", "mb": "MB", "nc": "NC", "vb": "VB", "vg": "VG",
    "m": "M", "kv": "KV", "is": "IS", "bt": "BT", "ba": "BA", "pt": "PT", "bmp": "BMP",
    "btr": "BTR", "bmd": "BMD", "zsu": "ZSU", "isu": "ISU", "amx": "AMX", "ebr": "EBR",
    "cv": "CV", "strv": "Strv", "ikv": "Ikv", "pbv": "Pbv", "lvkv": "Lvkv", "veak": "VEAK",
    "type": "Type", "mk": "Mk", "pz": "Pz", "sdkfz": "Sd.Kfz.", "flak": "Flak",
}

# Embedded letter+digits compound designators without underscore ("kh38" -> "Kh-38", "aku58" -> "AKU-58").
_COMPACT_DESIG_RE = re.compile(
    r"^(kh|aku|apu|bdz|mbd|ptb|fab|kab|ofab|rbk|aim|agm|gbu|egbu|blu|cbu|lau|bru|ter|mer|adu|asw|aaq|alq|rvv|mig|yak|rbs|amx|bmp|btr|zsu|strv)(\d+[a-z\d]*)$",
    re.I,
)

# Standalone acronyms preserved in uppercase (or canonical mixed case).
_TOKEN_CASE: dict[str, str] = {
    "aso": "ASO", "hud": "HUD", "mfd": "MFD", "ecm": "ECM", "ew": "EW", "rwr": "RWR",
    "era": "ERA", "dm": "DM", "ir": "IR", "eo": "EO", "uv": "UV", "aa": "AA", "aaa": "AAA",
    "at": "AT", "ap": "AP", "he": "HE", "tgp": "TGP", "flir": "FLIR", "lantirn": "LANTIRN",
    "atgm": "ATGM", "sam": "SAM", "aam": "AAM", "agm": "AGM", "gbu": "GBU", "fab": "FAB",
    "kab": "KAB", "apu": "APU", "aku": "AKU", "bdz": "BDZ", "ptb": "PTB", "lau": "LAU",
    "bru": "BRU", "ter": "TER", "mer": "MER", "vt": "VT", "tv": "TV", "gps": "GPS",
    "nsv": "NSV", "pkt": "PKT", "dshk": "DShK", "kpvt": "KPVT", "mg": "MG", "hmg": "HMG",
    "jdam": "JDAM", "ljdam": "LJDAM", "jsow": "JSOW", "harm": "HARM", "slam": "SLAM", "ldgp": "LDGP",
    "sdb": "SDB", "ffar": "FFAR", "hvar": "HVAR", "apkws": "APKWS", "atp": "ATP", "cft": "CFT",
    "aaq": "AAQ", "alq": "ALQ", "an": "AN", "usaf": "USAF", "usn": "USN",
    "pids": "PIDS", "spaa": "SPAA", "spg": "SPG", "mlrs": "MLRS", "apc": "APC", "ifv": "IFV",
    "uav": "UAV", "ucav": "UCAV", "fpv": "FPV", "hq": "HQ", "hd": "HD", "xray": "X-Ray",
    "sep": "SEP", "aim": "AIM", "tusk": "TUSK", "fcs": "FCS", "telar": "TELAR",
    "mig": "MiG", "su": "Su", "yak": "Yak", "kh": "Kh", "fa": "FA", "us": "US", "uk": "UK",
    "ussr": "USSR", "nato": "NATO", "uss": "USS", "hms": "HMS", "ijn": "IJN",
    "l": "L", "r": "R", "f": "F", "b": "B", "m": "M", "ml": "ML", "mt": "MT", "md": "MD",
    "pd": "PD", "kr": "KR", "sm": "SM", "se": "SE", "mk": "Mk",
}

# Filler asset-type tokens stripped when building context aliases (e.g. su_kh38_ml_missile -> su_kh38_ml).
_MODEL_FILLER_SUFFIXES: tuple[str, ...] = (
    "_missile_deployed",
    "_missile_na",
    "_missile",
    "_rocket_deployed",
    "_rocket_na",
    "_rocket",
    "_bomb",
    "_deployed",
    "_na",
    "_dynmodel",
    "_default",
)

# Leading decorative War Thunder glyphs (nation/premium badges in units.csv) to strip before sanitizing.
_WT_GLYPH_RE = re.compile(r"[\u2400-\u27ff\u2b00-\u2bff\ue000-\uf8ff\u00a0]+")
_UPPER_CODE_RE = re.compile(r"^(?:[a-z]{1,3}\d+[a-z\d]*|\d+[a-z]{1,3}(?:\d+[a-z\d]*)?)$", re.I)


def sanitize_export_name(text: str) -> str:
    """Turn a localized display name into a clean, filesystem/OBJ/MTL/glTF-safe token (no whitespace)."""
    if not text:
        return ""
    s = _WT_GLYPH_RE.sub(" ", str(text)).strip()
    # Keep "F/A-18" compact as "FA-18" instead of "F-A-18"
    s = re.sub(r"\bF/A\b", "FA", s, flags=re.I)
    # Replace remaining slashes (e.g. "Sd.Kfz. 6/2") with hyphens
    s = s.replace("/", "-").replace("\\", "-")
    # Drop parentheses/brackets smoothly ("MiG-29 (9-13)" -> "MiG-29 9-13")
    s = re.sub(r"[()\[\]{}]", " ", s)
    # Strip characters unsafe on Windows or in OBJ/MTL/URIs
    s = re.sub(r'[<>:"|?*,\'`#%]+', "", s)
    # Collapse whitespace to single underscores and tidy runs
    s = re.sub(r"\s+", "_", s.strip())
    s = re.sub(r"_+", "_", s)
    s = re.sub(r"_-|-_", "-", s)
    return s.strip("_.-")


def _clean_loc_value(val: str | None) -> str | None:
    if not val:
        return None
    cleaned = _WT_GLYPH_RE.sub(" ", str(val)).strip()
    if not cleaned or cleaned.lower() in _GENERIC_LOC_NAMES:
        return None
    return cleaned


def _lookup_loc(key: str, names_map: dict[str, str]) -> str | None:
    """Look up an official localized vehicle or weapon name in `names_map`."""
    if not key or not names_map:
        return None
    low = key.lower().strip()
    cands = [
        low,
        f"{low}_shop",
        f"weapons/{low}",
        f"weapons/{low}/short",
        f"weapons/{low}_short",
        f"{low}_0",
    ]
    # Also try stripping a nation prefix for weapon entries (e.g. su_r_77_1 -> r_77_1)
    has_nation_pref = False
    for pref in _NATION_PREFIXES:
        if low.startswith(pref) and len(low) > len(pref) + 1:
            has_nation_pref = True
            stripped = low[len(pref):]
            cands.extend((f"weapons/{stripped}", f"weapons/{stripped}/short"))
            break
    # Or adding a common nation prefix for tank/ship texture stems (e.g. m1a2_sep_v3 -> us_m1a2_sep_v3_shop)
    if not has_nation_pref and "_" in low:
        for pref in ("us_", "ussr_", "germ_", "uk_", "fr_", "jp_", "cn_", "it_", "sw_", "il_"):
            cands.append(f"{pref}{low}_shop")
            cands.append(f"{pref}{low}")
    for cand in cands:
        val = _clean_loc_value(names_map.get(cand))
        if val:
            return val
    return None


def _humanize_tokens(raw_stem: str) -> str:
    """Rule-based humanizer fallback for unlocalized asset/part stems (e.g. su_aku58_adapter -> AKU-58_Adapter)."""
    s = raw_stem.lower().strip("_")
    if not s:
        return raw_stem

    # Strip leading weapon-nation prefix when it is a country tag (NOT Sukhoi aircraft like "su_27" / "su_30sm").
    if s.startswith("su_"):
        rest = s[3:]
        first = rest.split("_", 1)[0]
        if first and not first[0].isdigit():
            s = rest
    else:
        for pref in _NATION_PREFIXES:
            if s.startswith(pref) and len(s) > len(pref) + 1:
                rest = s[len(pref):]
                first = rest.split("_", 1)[0]
                if pref in ("il_", "se_") and first and first[0].isdigit():
                    break
                # Strip nation prefix unless the remainder is a bare number (e.g. us_1000lb is fine to strip too if multi-token)
                if not rest.isdigit():
                    s = rest
                break

    tokens = [t for t in s.split("_") if t]
    if not tokens:
        return sanitize_export_name(raw_stem) or raw_stem

    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]

        # Compact AN/AAQ-14 / AN/ALQ-184 style token without underscores ("anaaq14" -> "AN-AAQ-14")
        m_an = re.fullmatch(r"an(aaq|alq|apg|avq)(\d+[a-z\d]*)", tok)
        if m_an:
            out.append(f"AN-{m_an.group(1).upper()}-{m_an.group(2).upper()}")
            i += 1
            continue

        # AN + AAQ + 33 -> AN-AAQ-33
        if tok == "an" and i + 2 < len(tokens) and tokens[i + 1] in ("aaq", "alq", "apg", "avq") and re.fullmatch(r"\d+[a-z\d]*", tokens[i + 2]):
            out.append(f"AN-{tokens[i + 1].upper()}-{tokens[i + 2].upper()}")
            i += 3
            continue

        # Compact embedded designator + number ("kh38" -> "Kh-38", "aku58" -> "AKU-58")
        mc = _COMPACT_DESIG_RE.match(tok)
        if mc:
            prefix = _HYPHEN_DESIGNATORS.get(mc.group(1).lower(), mc.group(1).upper())
            num = mc.group(2).upper()
            part = f"{prefix}-{num}"
            # Merge trailing variant code if short (e.g. kh38 + ml -> Kh-38ML, kh38 + mt -> Kh-38MT)
            if i + 1 < len(tokens) and re.fullmatch(r"[a-z]{1,2}\d?", tokens[i + 1]) and tokens[i + 1] not in ("f", "l", "r", "c", "n", "a"):
                part += tokens[i + 1].upper()
                i += 2
            else:
                i += 1
            out.append(part)
            continue

        # Two-token designator + number ("kh" + "29" -> "Kh-29", "aku" + "58" -> "AKU-58", "fa" + "18" -> "FA-18")
        # Skip joining capacity/caliber tokens like "2150l" or "30mm" (e.g. mig_2150l_drop_tank -> MiG_2150L_Drop_Tank)
        if tok in _HYPHEN_DESIGNATORS and i + 1 < len(tokens):
            nxt = tokens[i + 1]
            if re.fullmatch(r"\d+[a-z\d]*", nxt) and not re.fullmatch(r"\d+(?:l|mm)", nxt):
                des = _HYPHEN_DESIGNATORS[tok]
                # "Type 93" / "Mk 82" use space/underscore instead of hyphen
                sep = "_" if des in ("Type", "Mk") else "-"
                num = nxt.upper() if not nxt.endswith("mm") else nxt.lower()
                joined = f"{des}{sep}{num}"
                i += 2
                # Chain numeric sub-designation (e.g. r + 77 + 1 -> R-77-1, mig + 29 + 9 + 13 -> MiG-29_9-13)
                if sep == "-" and i < len(tokens) and re.fullmatch(r"\d{1,2}[a-z]?", tokens[i]) and des in ("R", "Kh", "S", "B", "AIM", "AGM", "GBU"):
                    joined = f"{joined}-{tokens[i].upper()}"
                    i += 1
                out.append(joined)
                continue

        # Literal hyphenated token
        if "-" in tok:
            sub = []
            for p in tok.split("-"):
                if p in _TOKEN_CASE:
                    sub.append(_TOKEN_CASE[p])
                elif _UPPER_CODE_RE.match(p) and not p.endswith(("mm", "l")):
                    sub.append(p.upper())
                else:
                    sub.append(p.capitalize())
            out.append("-".join(sub))
        elif tok in _TOKEN_CASE:
            out.append(_TOKEN_CASE[tok])
        elif re.fullmatch(r"\d+mm", tok):
            out.append(tok.lower())
        elif re.fullmatch(r"\d+l", tok):
            out.append(tok[:-1] + "L")
        elif _UPPER_CODE_RE.match(tok):
            out.append(tok.upper())
        else:
            out.append(tok.capitalize())
        i += 1

    return sanitize_export_name("_".join(out)) or sanitize_export_name(raw_stem) or raw_stem


def build_export_context_map(
    *,
    vehicle_ref_name: str = "",
    vehicle_name: str | None = None,
    mounts=None,
    weapon_model_stems: dict[str, str] | None = None,
    names_map: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build a per-export `{raw_model_stem_lower: localized_display_name}` lookup table.

    Maps the current vehicle's model stem -> `vehicle_name` and every mounted weapon's 3D model /
    hint stems -> its official localized weapon name (e.g. `su_rvv_md` -> `R-74M` when mounted
    via `su_r_74m`).
    """
    ctx: dict[str, str] = {}
    nmap = names_map or {}

    def _register_aliases(raw_key: str, display: str) -> None:
        k = raw_key.lower().strip()
        if not k or not display:
            return
        ctx.setdefault(k, display)
        for suf in _MODEL_FILLER_SUFFIXES:
            if k.endswith(suf) and len(k) > len(suf) + 2:
                ctx.setdefault(k[: -len(suf)], display)

    # 1. Main vehicle (or standalone weapon when vehicle_name is the weapon label)
    v_clean = _clean_loc_value(vehicle_name)
    if v_clean and vehicle_ref_name:
        v_base = re.sub(r"(_cockpit(_dynmodel)?|_dynmodel)$", "", vehicle_ref_name.lower())
        _register_aliases(vehicle_ref_name, v_clean)
        if v_base and v_base != vehicle_ref_name.lower():
            _register_aliases(v_base, v_clean)

    # 2. Mounted weapon levels from loadout
    if mounts:
        for entry in mounts:
            mount = entry[2] if isinstance(entry, tuple) and len(entry) >= 3 else entry
            for lv in getattr(mount, "levels", ()) or ():
                stem = getattr(lv, "stem", "") or ""
                loc = _lookup_loc(stem, nmap)
                if not loc:
                    continue
                _register_aliases(stem, loc)
                for hint in getattr(lv, "hints", ()) or ():
                    _register_aliases(hint, loc)

    # 3. Resolved 3D model AssetRef names recorded during attach_mounts ({ref.name.lower(): lv.stem})
    if weapon_model_stems:
        for model_name, wpn_stem in weapon_model_stems.items():
            loc = _lookup_loc(wpn_stem, nmap)
            if loc:
                _register_aliases(model_name, loc)

    return ctx


def localize_stem(
    raw_stem: str,
    names_map: dict[str, str] | None = None,
    context_map: dict[str, str] | None = None,
) -> str:
    """Resolve an internal War Thunder asset/texture base stem into a clean localized token."""
    if not raw_stem:
        return ""
    low = raw_stem.lower().strip("_")
    nmap = names_map or {}
    ctx = context_map or {}

    # 1. Direct match in active export context map (e.g. su_rvv_md -> R-74M)
    if low in ctx:
        return sanitize_export_name(ctx[low])

    # 2. Longest underscore-prefix match in context map (e.g. su_kh_31pd_missile_details -> Kh-31PD_Details)
    parts = [p for p in low.split("_") if p]
    for k in range(len(parts) - 1, 0, -1):
        pref = "_".join(parts[:k])
        if pref in ctx:
            rem_parts = parts[k:]
            # Drop redundant "_missile" / "_rocket" right after an already-localized weapon name
            if rem_parts and rem_parts[0] in ("missile", "rocket", "bomb", "na", "deployed") and len(rem_parts) > 1:
                rem_parts = rem_parts[1:]
            elif rem_parts in (["missile"], ["rocket"], ["na"], ["deployed"]):
                return sanitize_export_name(ctx[pref])
            rem = _humanize_tokens("_".join(rem_parts)) if rem_parts else ""
            base = sanitize_export_name(ctx[pref])
            return f"{base}_{rem}" if rem else base

    # 3. Direct match in official game localization table (lang.vromfs.bin)
    direct = _lookup_loc(low, nmap)
    if direct:
        return sanitize_export_name(direct)

    # 4. Longest underscore-prefix match in official localization table
    # (e.g. mig_29_9_13_interior -> MiG-29_9-13_Interior; m1a2_sep_v3_body -> M1A2_SEP_V3_Body)
    for k in range(len(parts) - 1, 0, -1):
        if k == 1 and len(parts[0]) < 4:
            continue
        pref = "_".join(parts[:k])
        loc = _lookup_loc(pref, nmap)
        if loc:
            rem_parts = parts[k:]
            if rem_parts and rem_parts[0] in ("missile", "rocket", "bomb", "na", "deployed") and len(rem_parts) > 1:
                rem_parts = rem_parts[1:]
            elif rem_parts in (["missile"], ["rocket"], ["na"], ["deployed"]):
                return sanitize_export_name(loc)
            rem = _humanize_tokens("_".join(rem_parts)) if rem_parts else ""
            base = sanitize_export_name(loc)
            return f"{base}_{rem}" if rem else base

    # 5. Smart rule-based humanizer fallback
    return _humanize_tokens(low)


def decompose_texture_filename(filename: str) -> tuple[str, str, str, str, str]:
    """Split a texture filename into `(base_stem, channel_suffix, camo_suffix, derived_suffix, ext)`.

    Examples:
      'su_rvv_md_c.dds'                         -> ('su_rvv_md', '_c', '', '', '.dds')
      'su_rvv_md_n_gltf.png'                    -> ('su_rvv_md', '_n', '', '_gltf', '.png')
      'su_rvv_md_c_opaque.png'                  -> ('su_rvv_md', '_c', '', '_opaque', '.png')
      'm1a2_body_c__us_camo_olive.png'          -> ('m1a2_body', '_c', '__us_camo_olive', '', '.png')
      'su_kh_31pd_missile_details_a.dds'        -> ('su_kh_31pd_missile_details', '_a', '', '', '.dds')
    """
    stem, ext = _split_image_ext(filename)

    # 1. Strip derived software suffix (_gltf, _mr, _glass_mr, _normal_s, _opaque, ...)
    derived = ""
    low = stem.lower()
    for suf in _DERIVED_SUFFIXES:
        if low.endswith(suf) and len(stem) > len(suf):
            derived = stem[-len(suf):]
            stem = stem[: -len(suf)]
            low = stem.lower()
            break

    # 2. Split camo suffix (__<camo>[__<detail>])
    camo = ""
    if "__" in stem:
        idx = stem.index("__")
        camo = stem[idx:]
        stem = stem[:idx]
        low = stem.lower()

    # 3. Strip channel suffix (_c, _n, _ao, _a, _dmg_c, ...)
    channel = ""
    for suf in _CHANNEL_SUFFIXES:
        if low.endswith(suf) and len(stem) > len(suf):
            channel = stem[-len(suf):]
            stem = stem[: -len(suf)]
            break

    return stem, channel, camo, derived, ext


def _ensure_dynamic_prefix(orig_name: str, localized_name: str) -> str:
    """If the original material name contains 'dynamic', prefix the localized name with 'Dynamic_'
    so non-skinnable dynamic materials stand out immediately in 3D software."""
    if "dynamic" not in (orig_name or "").lower():
        return localized_name
    cleaned = re.sub(r"(?:^|_)dynamic(?=_|$)", "", localized_name, flags=re.I)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return f"Dynamic_{cleaned}" if cleaned else "Dynamic"


def _localize_untextured_material(
    mat_name: str,
    names_map: dict[str, str],
    context_map: dict[str, str],
) -> str:
    """Localize an untextured/shader material name while preserving 'Glass' and leading 'Dynamic_'."""
    raw = (mat_name or "").strip()
    if not raw:
        return "Material"
    low = raw.lower()
    if low == "internal_xray_mat":
        return "Internal_X-Ray"
    if low == "collision_dm_mat":
        return "Collision_DM"

    if "__" in raw:
        shader_part, owner_part = raw.split("__", 1)
        owner_loc = localize_stem(owner_part, names_map, context_map)
        if "glass" in shader_part.lower():
            res = f"{owner_loc}_Glass" if owner_loc else "Glass"
        else:
            shader_loc = _humanize_tokens(shader_part)
            res = f"{owner_loc}_{shader_loc}" if owner_loc else shader_loc
        return _ensure_dynamic_prefix(raw, res)

    if "glass" in low:
        # Preserve "Glass" cleanly (e.g. dynamic_glass_chrome -> Dynamic_Glass; headlight_glass -> Headlight_Glass)
        if low.startswith("dynamic_glass") or low in ("glass", "glass_chrome", "canopy_glass"):
            res = "Canopy_Glass" if "canopy" in low else "Glass"
        else:
            res = localize_stem(raw, names_map, context_map)
        return _ensure_dynamic_prefix(raw, res)

    if low in ("default_mat", "default"):
        return "Default"
    return _ensure_dynamic_prefix(raw, localize_stem(raw, names_map, context_map))


def _unique(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


class _StemMapper:
    """Consistent base-stem -> localized-base mapper so _c, _n, _ao, _gltf, _mr share identical prefixes."""

    def __init__(self, names_map: dict[str, str], context_map: dict[str, str]):
        self.names_map = names_map
        self.context_map = context_map
        self._stem_to_loc: dict[str, str] = {}
        self._taken_low: set[str] = set()

    def map_base(self, base_stem: str) -> str:
        key = base_stem.lower()
        if key in self._stem_to_loc:
            return self._stem_to_loc[key]
        cand = localize_stem(base_stem, self.names_map, self.context_map) or base_stem
        # Ensure two different original base stems never collide case-insensitively on Windows
        final, n = cand, 2
        while final.lower() in self._taken_low:
            final, n = f"{cand}_{n}", n + 1
        self._taken_low.add(final.lower())
        self._stem_to_loc[key] = final
        return final

    def map_filename(self, filename: str) -> tuple[str, str, str]:
        """Return `(new_filename, localized_base, camo_suffix)` for a texture filename."""
        base, chan, camo, derived, ext = decompose_texture_filename(filename)
        loc_base = self.map_base(base)
        return f"{loc_base}{chan}{camo}{derived}{ext}", loc_base, camo


def _other_model_refs(out_dir: Path, exclude_model: Path) -> set[str]:
    """Lower-case absolute paths of textures (and their raw .dds companions) referenced by OTHER models in `out_dir`."""
    ex_res = exclude_model.resolve()
    ex_mtls: set[Path] = {ex_res.with_suffix(".mtl")}
    if ex_res.suffix.lower() == ".obj" and ex_res.is_file():
        try:
            for ln in ex_res.read_text(encoding="utf-8", errors="replace").splitlines():
                s = ln.strip()
                if s.lower().startswith("mtllib "):
                    mname = s.split(None, 1)[1].strip()
                    if mname:
                        ex_mtls.add((ex_res.parent / mname).resolve())
        except OSError:
            pass
    refs: set[str] = set()

    def _add(base: Path, rel: str) -> None:
        try:
            p = (base / unquote(rel.replace("\\", "/"))).resolve()
            refs.add(str(p).lower())
            # Also protect the raw .dds companion of any derived texture (e.g. converted/foo_n_gltf.png -> textures/foo_n.dds)
            b_stem, chan, _camo, derived, _ext = decompose_texture_filename(p.name)
            if derived or p.parent.name.lower() == "converted":
                raw_name = f"{b_stem}{chan}.dds"
                for parent in (p.parent, p.parent.parent):
                    cand = parent / raw_name
                    if cand.is_file():
                        refs.add(str(cand.resolve()).lower())
        except OSError:
            pass

    for f in out_dir.glob("*.mtl"):
        if f.resolve() in ex_mtls:
            continue
        try:
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                r = _mtl_tex_ref(ln)
                if r:
                    _add(f.parent, r)
        except OSError:
            pass

    for f in list(out_dir.glob("*.glb")) + list(out_dir.glob("*.gltf")):
        if f.resolve() == ex_res:
            continue
        try:
            if f.suffix.lower() == ".glb":
                js, _ = read_glb(f)
            else:
                import json
                js = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for im in js.get("images", []):
            uri = im.get("uri")
            if uri and not str(uri).startswith("data:"):
                _add(f.parent, str(uri))
    return refs


def _relocate_file(src: Path, dst: Path, keep_src: bool) -> bool:
    """Move or copy `src` to `dst` safely on Windows (including case-only renames)."""
    if not src.is_file():
        return False
    src_p = src.parent.resolve() / src.name
    dst_p = dst.parent.resolve() / dst.name
    if src_p.parent == dst_p.parent and src_p.name == dst_p.name:
        return False
    # Case-only rename on Windows needs an intermediate path
    if src_p.parent == dst_p.parent and src_p.name.lower() == dst_p.name.lower():
        if keep_src:
            return False
        tmp = src_p.with_name(f"__wtloc_{os.getpid()}_{id(src_p) & 0xFFFF:x}.tmp")
        os.replace(src_p, tmp)
        os.replace(tmp, dst_p)
        return True
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if keep_src:
        shutil.copy2(src_p, dst_p)
    else:
        os.replace(src_p, dst_p)
    return True


def _relocate_companion_raw_textures(
    tex_root: Path,
    old_base_stems: set[str],
    mapper: _StemMapper,
    other_refs: set[str],
) -> int:
    """Also rename/copy untouched raw War Thunder game textures (c, n, ao) in `textures/` matching used stems."""
    if not tex_root.is_dir():
        return 0
    moved = 0
    for f in list(tex_root.iterdir()):
        if not f.is_file():
            continue
        base, chan, camo, derived, ext = decompose_texture_filename(f.name)
        if base.lower() not in old_base_stems:
            continue
        new_name = f"{mapper.map_base(base)}{chan}{camo}{derived}{ext}"
        dst = f.with_name(new_name)
        keep_src = str(f.resolve()).lower() in other_refs
        if _relocate_file(f, dst, keep_src):
            moved += 1
    return moved


# ------------------------------------------------------------------------------------------------------ Embedded metadata
WT_META_MTL_PREFIX = "# wt_asset_explorer_meta "


def _orig_tex_stem(ref: str) -> str:
    """'textures/converted/su_rvv_md_n_gltf.png' -> 'su_rvv_md_n' (raw internal WT texture stem)."""
    name = unquote(str(ref).strip().strip('"')).replace("\\", "/").split("/")[-1]
    base, chan, _camo, _derived, _ext = decompose_texture_filename(name)
    return f"{base}{chan}" if base else ""


def _strip_channel_from_stem(stem: str) -> str:
    base, _chan, _camo, _derived, _ext = decompose_texture_filename(stem + ".dds")
    return base or stem


def _collect_glb_material_tex_stems(js: dict) -> list[tuple[str | None, str | None]]:
    """For each material in a GLB (BEFORE localization), extract `(orig_c_stem, orig_n_stem)`."""
    images = js.get("images") or []
    textures = js.get("textures") or []

    def _uri_of(tex_info) -> str | None:
        if not isinstance(tex_info, dict) or not isinstance(tex_info.get("index"), int):
            return None
        ti = tex_info["index"]
        if not (0 <= ti < len(textures)):
            return None
        si = textures[ti].get("source")
        if not isinstance(si, int):
            for ext in (textures[ti].get("extensions") or {}).values():
                if isinstance(ext, dict) and isinstance(ext.get("source"), int):
                    si = ext["source"]
                    break
        if not isinstance(si, int) or not (0 <= si < len(images)):
            return None
        im = images[si]
        uri = im.get("uri")
        if uri and not str(uri).startswith("data:"):
            return str(uri)
        return str(im.get("name") or "") or None

    out: list[tuple[str | None, str | None]] = []
    for m in js.get("materials") or []:
        pbr = m.get("pbrMetallicRoughness") or {}
        c_uri = _uri_of(pbr.get("baseColorTexture"))
        n_uri = _uri_of(m.get("normalTexture")) or _uri_of(pbr.get("metallicRoughnessTexture"))
        c_stem = _orig_tex_stem(c_uri) if c_uri else None
        n_stem = _orig_tex_stem(n_uri) if n_uri else None
        # Only keep _c/_a diffuse and _n normal stems relevant to UserSkins
        if c_stem and not c_stem.lower().endswith(("_c", "_a")):
            c_stem = None
        if n_stem and not n_stem.lower().endswith("_n"):
            n_stem = None
        out.append((c_stem, n_stem))
    return out


def _build_skin_meta_dict(
    *,
    vehicle_id: str,
    vehicle_name: str,
    localized: bool,
    mat_entries: dict[str, dict[str, str]],
) -> dict:
    return {
        "version": 1,
        "vehicle_id": vehicle_id,
        "vehicle_name": vehicle_name,
        "localized": bool(localized),
        "materials": mat_entries,
    }


def _write_mtl_meta_header(mtl_path: Path, meta: dict) -> None:
    """Write or update `# wt_asset_explorer_meta {...}` at the top of a `.mtl` file."""
    raw = mtl_path.read_bytes()
    nl = "\r\n" if b"\r\n" in raw else "\n"
    lines = raw.decode("utf-8", "replace").splitlines()
    lines = [ln for ln in lines if not ln.startswith(WT_META_MTL_PREFIX)]
    header = WT_META_MTL_PREFIX + json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    mtl_path.write_bytes((nl.join([header, *lines]) + nl).encode("utf-8"))


def embed_glb_skin_metadata(
    glb_path: Path | str,
    *,
    vehicle_id: str = "",
    vehicle_name: str = "",
    localized: bool = False,
) -> dict:
    """Embed `asset.extras.wt_asset_explorer` in a `.glb` (used when localization is OFF)."""
    p = Path(glb_path)
    js, binb = read_glb(p)
    orig_pairs = _collect_glb_material_tex_stems(js)
    mats = js.get("materials") or []
    entries: dict[str, dict[str, str]] = {}
    for i, (m, (orig_c, orig_n)) in enumerate(zip(mats, orig_pairs)):
        if not orig_c and not orig_n:
            continue
        mname = m.get("name") or f"Material_{i}"
        rec: dict[str, str] = {}
        if orig_c:
            rec["c"] = orig_c
            rec["out_c"] = orig_c
        if orig_n:
            rec["n"] = orig_n
            rec["out_n"] = orig_n
        entries[mname] = rec
    vid = vehicle_id or re.sub(r"(_cockpit(_dynmodel)?|_dynmodel)$", "", p.stem.lower())
    meta = _build_skin_meta_dict(
        vehicle_id=vid,
        vehicle_name=vehicle_name or vid,
        localized=localized,
        mat_entries=entries,
    )
    js.setdefault("asset", {}).setdefault("extras", {})["wt_asset_explorer"] = meta
    write_glb(p, js, binb)
    return meta


def embed_obj_skin_metadata(
    obj_path: Path | str,
    *,
    vehicle_id: str = "",
    vehicle_name: str = "",
    localized: bool = False,
) -> dict | None:
    """Embed `# wt_asset_explorer_meta {...}` in the companion `.mtl` (used when localization is OFF)."""
    p = Path(obj_path)
    obj_lines = p.read_bytes().decode("utf-8", "replace").splitlines()
    mtl_files: list[Path] = []
    for ln in obj_lines:
        tag = ln.split(None, 1)
        if tag and tag[0] == "mtllib" and len(tag) > 1:
            mtl_files.append(p.parent / tag[1].strip())
    mtl_files = [m for m in dict.fromkeys(mtl_files) if m.is_file()]
    if not mtl_files:
        return None

    entries: dict[str, dict[str, str]] = {}
    for mf in mtl_files:
        cur: str | None = None
        for ln in mf.read_bytes().decode("utf-8", "replace").splitlines():
            s = ln.strip()
            low_s = s.lower()
            if low_s.startswith("newmtl"):
                parts = s.split(None, 1)
                cur = parts[1].strip() if len(parts) > 1 else ""
                continue
            if not cur:
                continue
            tok = s.split()
            if len(tok) > 1 and (tok[0].lower().startswith("map_") or tok[0].lower() in _MTL_TEX_KEYS):
                k = tok[0].lower()
                stem = _orig_tex_stem(tok[-1])
                if k == "map_kd" and stem.lower().endswith(("_c", "_a")):
                    entries.setdefault(cur, {})["c"] = stem
                    entries[cur]["out_c"] = stem
                elif k in ("bump", "map_bump", "map_ns", "map_pm", "map_pr") and stem.lower().endswith("_n"):
                    entries.setdefault(cur, {}).setdefault("n", stem)
                    entries[cur].setdefault("out_n", stem)

    vid = vehicle_id or re.sub(r"(_cockpit(_dynmodel)?|_dynmodel)$", "", p.stem.lower())
    meta = _build_skin_meta_dict(
        vehicle_id=vid,
        vehicle_name=vehicle_name or vid,
        localized=localized,
        mat_entries=entries,
    )
    _write_mtl_meta_header(mtl_files[0], meta)
    return meta


# ------------------------------------------------------------------------------------------------------ GLB
def localize_glb_export(
    glb_path: Path | str,
    out_dir: Path | str,
    *,
    names_map: dict[str, str] | None = None,
    context_map: dict[str, str] | None = None,
    vehicle_id: str = "",
    vehicle_name: str = "",
    say: Say = print,
) -> tuple[int, int]:
    """Localize material names and texture filenames of an exported `.glb` and embed skin metadata.

    Returns `(materials_renamed, textures_renamed)`.
    """
    p = Path(glb_path)
    out_dir = Path(out_dir)
    tex_root = out_dir / "textures"
    js, binb = read_glb(p)

    # Capture original WT internal _c / _n texture stems per material BEFORE renaming URIs
    orig_pairs = _collect_glb_material_tex_stems(js)

    nmap = names_map or {}
    ctx = context_map or {}
    mapper = _StemMapper(nmap, ctx)
    other_refs = _other_model_refs(out_dir, p)

    images = js.get("images") or []
    textures = js.get("textures") or []
    mats = js.get("materials") or []

    # 1. Rename external image URIs (and files on disk) + embedded image names
    old_bases_seen: set[str] = set()
    img_loc_info: dict[int, tuple[str, str]] = {}  # img_idx -> (loc_base, camo_suffix)
    tex_renamed = 0
    file_ops: dict[Path, Path] = {}

    for idx, im in enumerate(images):
        uri = im.get("uri")
        if uri and not str(uri).startswith("data:"):
            rel = unquote(str(uri).replace("\\", "/"))
            rel_p = Path(rel)
            old_base, _, _, _, _ = decompose_texture_filename(rel_p.name)
            old_bases_seen.add(old_base.lower())
            new_fname, loc_base, camo = mapper.map_filename(rel_p.name)
            img_loc_info[idx] = (loc_base, camo)
            new_rel = (rel_p.parent / new_fname).as_posix() if rel_p.parent != Path(".") else new_fname
            src_raw = p.parent / rel_p
            src_abs = src_raw.resolve() if src_raw.exists() else (src_raw.parent.resolve() / src_raw.name)
            dst_abs = (p.parent / new_rel).parent.resolve() / Path(new_rel).name
            if src_abs.is_file() and (src_abs.parent != dst_abs.parent or src_abs.name != dst_abs.name):
                file_ops[src_abs] = dst_abs
            if new_rel != str(uri):
                im["uri"] = new_rel
                if im.get("name"):
                    im["name"] = _split_image_ext(new_fname)[0]
        elif im.get("name"):
            nm = str(im["name"])
            old_base, chan, camo, derived, ext = decompose_texture_filename(nm)
            old_bases_seen.add(old_base.lower())
            loc_base = mapper.map_base(old_base)
            img_loc_info[idx] = (loc_base, camo)
            im["name"] = f"{loc_base}{chan}{camo}{derived}{ext}"

    for src_abs, dst_abs in file_ops.items():
        keep_src = str(src_abs).lower() in other_refs
        if _relocate_file(src_abs, dst_abs, keep_src):
            tex_renamed += 1

    # Also relocate matching raw WT game textures (c, n, ao) in textures/
    tex_renamed += _relocate_companion_raw_textures(tex_root, old_bases_seen, mapper, other_refs)

    # 2. Rename materials (both textured and untextured/glass)
    def _base_img_idx(m: dict) -> int | None:
        bct = (m.get("pbrMetallicRoughness") or {}).get("baseColorTexture") or {}
        ti = bct.get("index")
        if not isinstance(ti, int) or not 0 <= ti < len(textures):
            return None
        si = textures[ti].get("source")
        if not isinstance(si, int):
            for ext in (textures[ti].get("extensions") or {}).values():
                if isinstance(ext, dict) and isinstance(ext.get("source"), int):
                    si = ext["source"]
                    break
        return si if isinstance(si, int) and 0 <= si < len(images) else None

    taken: set[str] = set()
    mat_renames: list[tuple[str, str]] = []
    meta_entries: dict[str, dict[str, str]] = {}
    for i, m in enumerate(mats):
        old_name = m.get("name") or f"Material_{i}"
        si = _base_img_idx(m)
        if si is not None and si in img_loc_info:
            loc_base, camo = img_loc_info[si]
            # Preserve "Glass" if the original material name marked it as glass and loc_base doesn't say glass
            if "glass" in old_name.lower() and "glass" not in loc_base.lower():
                desired = f"{loc_base}_Glass"
            else:
                desired = f"{loc_base}{camo}" if camo else loc_base
            desired = _ensure_dynamic_prefix(old_name, desired)
        else:
            desired = _localize_untextured_material(old_name, nmap, ctx)
        new_name = _unique(desired, taken)
        if new_name != old_name:
            m["name"] = new_name
            mat_renames.append((old_name, new_name))

        orig_c, orig_n = orig_pairs[i] if i < len(orig_pairs) else (None, None)
        if orig_c or orig_n:
            rec: dict[str, str] = {}
            if orig_c:
                rec["c"] = orig_c
                rec["out_c"] = Path(mapper.map_filename(f"{orig_c}.tga")[0]).stem
            if orig_n:
                rec["n"] = orig_n
                rec["out_n"] = Path(mapper.map_filename(f"{orig_n}.tga")[0]).stem
            meta_entries[new_name] = rec

    vid = vehicle_id or re.sub(r"(_cockpit(_dynmodel)?|_dynmodel)$", "", p.stem.lower())
    js.setdefault("asset", {}).setdefault("extras", {})["wt_asset_explorer"] = _build_skin_meta_dict(
        vehicle_id=vid,
        vehicle_name=vehicle_name or vid,
        localized=True,
        mat_entries=meta_entries,
    )
    write_glb(p, js, binb)

    if mat_renames or tex_renamed:
        shown = ", ".join(f"{a} -> {b}" for a, b in mat_renames[:10]) + (" ..." if len(mat_renames) > 10 else "")
        say(f"  localized {len(mat_renames)} material(s) and {tex_renamed} texture file(s) in GLB" + (f": {shown}" if shown else ""))
    return len(mat_renames), tex_renamed


# ------------------------------------------------------------------------------------------------------ OBJ / MTL
def localize_obj_export(
    obj_path: Path | str,
    out_dir: Path | str,
    *,
    names_map: dict[str, str] | None = None,
    context_map: dict[str, str] | None = None,
    vehicle_id: str = "",
    vehicle_name: str = "",
    say: Say = print,
) -> tuple[int, int]:
    """Localize material names and texture filenames of an exported `.obj` + `.mtl` and embed skin metadata.

    Returns `(materials_renamed, textures_renamed)`.
    """
    p = Path(obj_path)
    out_dir = Path(out_dir)
    tex_root = out_dir / "textures"
    obj_lines = p.read_bytes().decode("utf-8", "replace").splitlines(keepends=True)

    mtl_files: list[Path] = []
    for ln in obj_lines:
        tag = ln.split(None, 1)
        if tag and tag[0] == "mtllib" and len(tag) > 1:
            mtl_files.append(p.parent / tag[1].strip())
    mtl_files = [m for m in dict.fromkeys(mtl_files) if m.is_file()]
    if not mtl_files:
        return 0, 0

    nmap = names_map or {}
    ctx = context_map or {}
    mapper = _StemMapper(nmap, ctx)
    other_refs = _other_model_refs(out_dir, p)

    old_bases_seen: set[str] = set()
    file_ops: dict[Path, Path] = {}
    mtl_blocks: dict[Path, list[str]] = {}
    mat_diffuse_info: dict[str, tuple[str, str] | None] = {}
    mat_orig_tex: dict[str, dict[str, str]] = {}
    dup_mats: set[str] = set()

    def _tail(ln: str) -> str:
        return ln[len(ln.rstrip("\r\n")):]

    # 1. Scan MTL files, rewrite texture references, and collect per-material diffuse stems
    for mf in mtl_files:
        lines = mf.read_bytes().decode("utf-8", "replace").splitlines(keepends=True)
        new_lines: list[str] = []
        cur_mat: str | None = None
        for ln in lines:
            s = ln.strip()
            low_s = s.lower()
            if low_s.startswith("newmtl"):
                parts = s.split(None, 1)
                cur_mat = parts[1].strip() if len(parts) > 1 else ""
                if cur_mat in mat_diffuse_info:
                    dup_mats.add(cur_mat)
                mat_diffuse_info.setdefault(cur_mat, None)
                new_lines.append(ln)
                continue

            tok = s.split()
            if len(tok) > 1 and (tok[0].lower().startswith("map_") or tok[0].lower() in _MTL_TEX_KEYS):
                ref = tok[-1]
                rel = unquote(ref.replace("\\", "/"))
                rel_p = Path(rel)
                old_base, _, _, _, _ = decompose_texture_filename(rel_p.name)
                old_bases_seen.add(old_base.lower())
                if cur_mat is not None:
                    k_low = tok[0].lower()
                    orig_s = _orig_tex_stem(ref)
                    if k_low == "map_kd" and orig_s.lower().endswith(("_c", "_a")):
                        mat_orig_tex.setdefault(cur_mat, {}).setdefault("c", orig_s)
                    elif k_low in ("bump", "map_bump", "map_ns", "map_pm", "map_pr") and orig_s.lower().endswith("_n"):
                        mat_orig_tex.setdefault(cur_mat, {}).setdefault("n", orig_s)
                new_fname, loc_base, camo = mapper.map_filename(rel_p.name)
                new_rel = (rel_p.parent / new_fname).as_posix() if rel_p.parent != Path(".") else new_fname
                src_raw = mf.parent / rel_p
                src_abs = src_raw.resolve() if src_raw.exists() else (src_raw.parent.resolve() / src_raw.name)
                dst_abs = (mf.parent / new_rel).parent.resolve() / Path(new_rel).name
                if src_abs.is_file() and (src_abs.parent != dst_abs.parent or src_abs.name != dst_abs.name):
                    file_ops[src_abs] = dst_abs
                if cur_mat is not None and tok[0].lower() == "map_kd" and mat_diffuse_info.get(cur_mat) is None:
                    mat_diffuse_info[cur_mat] = (loc_base, camo)
                if new_rel != ref:
                    # Replace last token cleanly while keeping options (-bm, etc.) and original line ending
                    prefix = ln.rstrip("\r\n")
                    idx_ref = prefix.rfind(ref)
                    if idx_ref != -1:
                        ln = prefix[:idx_ref] + new_rel + _tail(ln)
            new_lines.append(ln)
        mtl_blocks[mf] = new_lines

    # 2. Relocate referenced texture files and companion raw WT game textures
    tex_renamed = 0
    for src_abs, dst_abs in file_ops.items():
        keep_src = str(src_abs).lower() in other_refs
        if _relocate_file(src_abs, dst_abs, keep_src):
            tex_renamed += 1
    tex_renamed += _relocate_companion_raw_textures(tex_root, old_bases_seen, mapper, other_refs)

    # 3. Compute localized material names (textured + untextured/glass)
    taken: set[str] = set(dup_mats)
    mat_map: dict[str, str] = {}
    meta_entries: dict[str, dict[str, str]] = {}
    for old_name, diff_info in mat_diffuse_info.items():
        if old_name in dup_mats:
            continue
        if diff_info is not None:
            loc_base, camo = diff_info
            if "glass" in old_name.lower() and "glass" not in loc_base.lower():
                desired = f"{loc_base}_Glass"
            else:
                desired = f"{loc_base}{camo}" if camo else loc_base
            desired = _ensure_dynamic_prefix(old_name, desired)
        else:
            desired = _localize_untextured_material(old_name, nmap, ctx)
        new_name = _unique(desired, taken)
        if new_name != old_name:
            mat_map[old_name] = new_name

        orig_rec = mat_orig_tex.get(old_name) or {}
        if orig_rec:
            rec: dict[str, str] = {}
            if "c" in orig_rec:
                rec["c"] = orig_rec["c"]
                rec["out_c"] = Path(mapper.map_filename(f"{orig_rec['c']}.tga")[0]).stem
            if "n" in orig_rec:
                rec["n"] = orig_rec["n"]
                rec["out_n"] = Path(mapper.map_filename(f"{orig_rec['n']}.tga")[0]).stem
            meta_entries[new_name] = rec

    # 4. Write updated MTL and OBJ files + embedded skin metadata header in primary MTL
    for mf, lines in mtl_blocks.items():
        out_mtl = []
        for ln in lines:
            s = ln.strip()
            if s.lower().startswith("newmtl"):
                parts = s.split(None, 1)
                old = parts[1].strip() if len(parts) > 1 else ""
                if old in mat_map:
                    ln = f"{parts[0]} {mat_map[old]}" + _tail(ln)
            out_mtl.append(ln)
        mf.write_bytes("".join(out_mtl).encode("utf-8"))

    vid = vehicle_id or re.sub(r"(_cockpit(_dynmodel)?|_dynmodel)$", "", p.stem.lower())
    _write_mtl_meta_header(
        mtl_files[0],
        _build_skin_meta_dict(
            vehicle_id=vid,
            vehicle_name=vehicle_name or vid,
            localized=True,
            mat_entries=meta_entries,
        ),
    )

    if mat_map:
        out_obj = []
        for ln in obj_lines:
            if ln.startswith("usemtl"):
                parts = ln.split(None, 1)
                old = parts[1].strip() if len(parts) > 1 else ""
                if old in mat_map:
                    ln = f"usemtl {mat_map[old]}" + _tail(ln)
            out_obj.append(ln)
        p.write_bytes("".join(out_obj).encode("utf-8"))

    if mat_map or tex_renamed:
        shown = ", ".join(f"{a} -> {b}" for a, b in list(mat_map.items())[:10]) + (" ..." if len(mat_map) > 10 else "")
        say(f"  localized {len(mat_map)} material(s) and {tex_renamed} texture file(s) in OBJ" + (f": {shown}" if shown else ""))
    return len(mat_map), tex_renamed
