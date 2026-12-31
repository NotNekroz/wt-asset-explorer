"""Icons.py - War Thunder weapon icons (gameuiskin/<iconType>.avif) as PNG files the Qt panel can load.

Primary path (zero-extract): peeks the directory table of ui/atlases.vromfs.bin (~10 ms, 0 files written)
and reads individual .avif icons directly by byte offset on demand, caching only viewed icons as PNGs.
Fallback path: reads from an unpacked gameuiskin/ directory if the archive is ever compressed/unreadable.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Callable, Optional

Status = Callable[[str], None]

ATLAS_FILE = Path("ui") / "atlases.vromfs.bin"
ICON_FOLDER = "gameuiskin"


def avif_supported() -> bool:
    """True when Pillow can decode AVIF (Pillow 11.3+ ships it, older ones need pillow-avif-plugin)."""
    try:
        from PIL import features

        if features.check("avif"):
            return True
    except Exception:
        return False
    try:
        import pillow_avif  # noqa: F401

        return True
    except Exception:
        return False


def _find_icon_dir(dest: Path) -> Optional[Path]:
    import os

    best, best_n = None, 0
    for root, dirs, files in os.walk(dest):
        if Path(root) == Path(dest):
            dirs[:] = [d for d in dirs if d.lower() not in ("gamedata", "config", "lang", "icons_png")]
        if Path(root).name.lower() == ICON_FOLDER:
            n = sum(1 for f in files if f.lower().endswith(".avif"))
            if n > best_n:
                best, best_n = Path(root), n
    return best


def unpack_icons(wt_dir: Path, wt_ext: Path, dest: Path, status: Optional[Status] = None) -> bool:
    """Fallback unpacker if zero-extract VROMFS byte-offset reading is unavailable."""
    say = status or (lambda _m: None)
    try:
        import shutil
        from vehicle_core.VehicleLook import run_wt_ext

        atlas = Path(wt_dir) / ATLAS_FILE
        dest = Path(dest)
        candidates = [atlas] if atlas.exists() else []
        candidates += sorted(p for p in (Path(wt_dir) / "ui").glob("*.vromfs.bin") if p != atlas)
        if not candidates:
            say("[warning] no vromfs in the game's ui folder - weapon icons unavailable")
            return False
        for vromf in candidates:
            say(f"Unpacking ui/{vromf.name} (weapon icons)...")
            run_wt_ext(Path(wt_ext), vromf, dest, folder_subpath=ICON_FOLDER, fmt="Raw")
            found = _find_icon_dir(dest)
            if found is None:
                say(f"[warning] ui/{vromf.name} has no gameuiskin icons")
                continue
            target = dest / ICON_FOLDER
            if found != target:
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                shutil.move(str(found), str(target))
            return True
        say("[warning] could not unpack the weapon icons")
        return False
    except Exception as e:  # noqa: BLE001
        say(f"[warning] weapon icons skipped: {type(e).__name__}: {e}")
        return False


class IconStore:
    """name (iconType) -> PNG path, decoded lazily from VROMFS byte offsets (or unpacked dir fallback)."""

    def __init__(
        self,
        raw_dir: Path,
        png_dir: Path,
        vromfs_path: Optional[Path] = None,
        vromfs_offsets: Optional[dict[str, tuple[int, int]]] = None,
    ):
        self.raw_dir = Path(raw_dir)
        self.png_dir = Path(png_dir)
        self._vromfs_path = Path(vromfs_path) if vromfs_path else None
        self._vromfs_offsets: dict[str, tuple[int, int]] = vromfs_offsets or {}
        self._done: dict[str, Optional[Path]] = {}
        self.error: str = ""

    @classmethod
    def for_work_dir(cls, work_dir: Path, wt_dir: Optional[Path] = None) -> "IconStore":
        png_dir = Path(work_dir) / "icons_png"
        raw_dir = Path(work_dir) / ICON_FOLDER
        if wt_dir is not None:
            atlas = Path(wt_dir) / ATLAS_FILE
            if atlas.is_file():
                try:
                    from vehicle_core.vromfs import peek_uncompressed_entries

                    entries = peek_uncompressed_entries(atlas)
                    if entries:
                        prefix = f"{ICON_FOLDER}/"
                        icons = {
                            k[len(prefix) : -5]: loc
                            for k, loc in entries.items()
                            if k.startswith(prefix) and k.endswith(".avif")
                        }
                        if icons:
                            return cls(raw_dir, png_dir, vromfs_path=atlas, vromfs_offsets=icons)
                except Exception:
                    pass
        return cls(raw_dir, png_dir)

    def available(self) -> bool:
        return bool(self._vromfs_offsets) or self.raw_dir.is_dir()

    def path(self, name: str) -> Optional[Path]:
        """PNG for an icon name, or None when missing or undecodable. Never raises."""
        if not name:
            return None
        if name in self._done:
            return self._done[name]
        out: Optional[Path] = None
        try:
            png = self.png_dir / f"{name}.png"
            if png.exists() and png.stat().st_size > 0:
                out = png
            else:
                loc = self._vromfs_offsets.get(name.lower())
                if loc is not None and self._vromfs_path is not None:
                    if not avif_supported():
                        self.error = "Pillow has no AVIF support (pip install -U pillow, or pillow-avif-plugin)"
                    else:
                        from PIL import Image
                        from vehicle_core.vromfs import read_slice

                        raw_avif = read_slice(self._vromfs_path, loc[0], loc[1])
                        self.png_dir.mkdir(parents=True, exist_ok=True)
                        with Image.open(BytesIO(raw_avif)) as im:
                            im.convert("RGBA").save(png, "PNG")
                        out = png
                else:
                    src = self.raw_dir / f"{name}.avif"
                    if src.exists():
                        if not avif_supported():
                            self.error = "Pillow has no AVIF support (pip install -U pillow, or pillow-avif-plugin)"
                        else:
                            from PIL import Image

                            self.png_dir.mkdir(parents=True, exist_ok=True)
                            with Image.open(src) as im:
                                im.convert("RGBA").save(png, "PNG")
                            out = png
        except Exception as e:  # noqa: BLE001
            self.error = f"{type(e).__name__}: {e}"
            out = None
        self._done[name] = out
        return out

    def why_missing(self, name: str) -> str:
        if not name:
            return "a preset has no icon name"
        if self.path(name) is not None:
            return ""
        if not self.available():
            return f"icons unavailable ({self.raw_dir})"
        if self._vromfs_offsets and name.lower() not in self._vromfs_offsets:
            return f"no {name}.avif in {ATLAS_FILE.name}"
        if not self._vromfs_offsets and not (self.raw_dir / f"{name}.avif").exists():
            return f"no {name}.avif in {self.raw_dir}"
        if not avif_supported():
            return "Pillow has no AVIF support (pip install -U pillow, or pillow-avif-plugin)"
        return self.error or "decoding failed"
