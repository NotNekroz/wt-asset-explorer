"""Headless driver facade for the Dagor Asset Explorer backend.

Composes focused domain mixins:
  - wtx.asset_index  : .grp / .dxp.bin discovery, header caching, model/weapon/companion lookup
  - wtx.model_loader : model & companion loading, texture packs, animtrees, collision decoding
  - wtx.attachments  : internal modules (X-Ray / collision DM) and loadout weapon mounting
  - wtx.skin_export  : UserSkin template generation (.tga / .blk / UV guides / detail layers)
  - wtx.exporter     : OBJ and GLB export pipelines & HQ cockpit companion export
"""

from __future__ import annotations

from pathlib import Path

from parse.material import DDSx, DDSxTexturePack2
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
        self.grp_entries: dict[str, list[dict]] = {}
        self.dxp_names: dict[str, list[str]] = {}
        self.desc_files: list[str] = []
        self.name_index: dict[str, list[tuple[str, str, int]]] = {}
        self.tex_index: dict[str, list[str]] = {}
        self._descs_loaded: set[str] = set()
        self.overrides: dict[str, dict] = {}
        self._overrides_path = self.cache_dir / "overrides.json"
        self._pack_batch = None
        self.last_node_world: dict = {}
        self.vehicle_blk: Path | None = None
        self.use_hq: bool = True
        self._load_overrides()


__all__ = [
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
