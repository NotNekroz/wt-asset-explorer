"""Headless driver facade for the Dagor Asset Explorer backend.

Composes focused domain mixins:
  - wtx.index_store  : thread-safe SQLite byte-offset store for .grp & .dxp.bin packs
  - wtx.asset_index  : parallel .grp / .dxp.bin header indexing & asset lookup
  - wtx.model_loader : model & companion loading, direct byte-offset DDSx textures, animtrees
  - wtx.attachments  : internal modules (X-Ray / collision DM) and loadout weapon mounting
  - wtx.skin_export  : UserSkin template generation (.tga / .blk / UV guides / detail layers)
  - wtx.exporter     : OBJ and GLB export pipelines & HQ cockpit companion export
"""

from __future__ import annotations

from pathlib import Path

from parse.material import DDSx, DDSxTexturePack2
from util.assetcacher import AssetCacher
from wtx.asset_index import (
    AssetIndexMixin,
    AssetRef,
    DYNMODEL_ID,
    EXCLUDED_PKGS,
    EXCLUDED_PKG_ALLOWLIST,
    INDEX_VERSION,
    MODEL_CLASS_IDS,
    Progress,
    RENDINST_ID,
    Status,
    _CACHED_TYPES,
    _clean_tex_name,
    _extract_grp_offsets,
    _sig,
    _stem,
)
from wtx.attachments import AttachmentsMixin
from wtx.exporter import ExporterMixin
from wtx.index_store import AssetIndexStore
from wtx.model_loader import ModelLoaderMixin
from wtx.skin_export import SkinExportMixin


class AssetLibrary(
    AssetIndexMixin,
    ModelLoaderMixin,
    AttachmentsMixin,
    SkinExportMixin,
    ExporterMixin,
):
    """Unified entry point for indexing, resolving, and exporting War Thunder 3D assets."""

    def __init__(self, game_dir: Path, cache_dir: Path):
        self.game_dir = Path(game_dir)
        self.cache_dir = Path(cache_dir)
        self.store = AssetIndexStore(self.index_path)
        self.desc_files: list[str] = []
        self._descs_loaded: set[str] = set()
        self.overrides: dict[str, dict] = {}
        self._overrides_path = self.cache_dir / "overrides.json"
        self._pack_batch = None
        self.last_node_world: dict = {}
        self.vehicle_blk: Path | None = None
        self.use_hq: bool = True
        self.names_map: dict[str, str] = {}
        self._load_overrides()

    def close(self) -> None:
        self.store.close()
        self._descs_loaded.clear()
        AssetCacher.clearCache()


__all__ = [
    "AssetIndexStore",
    "AssetLibrary",
    "AssetRef",
    "DDSx",
    "DDSxTexturePack2",
    "DYNMODEL_ID",
    "EXCLUDED_PKGS",
    "EXCLUDED_PKG_ALLOWLIST",
    "INDEX_VERSION",
    "MODEL_CLASS_IDS",
    "Progress",
    "RENDINST_ID",
    "Status",
    "_CACHED_TYPES",
    "_clean_tex_name",
    "_extract_grp_offsets",
    "_sig",
    "_stem",
]
