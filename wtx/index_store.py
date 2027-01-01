"""SQLite byte-offset asset index store for .grp models/companions and .dxp.bin textures.

Normalized schema (pack_id INTEGER FK instead of repeating 50-byte pack paths on 450k+ rows):
  - meta(key, value)
  - packs(id, rel, kind, size, mtime)
  - grp_entries(pack_id, name, name_lower, class_id, offset, size)
  - dxp_entries(pack_id, tex_key, name, offset, header)
"""

from __future__ import annotations

from pathlib import Path
import sqlite3
import threading
from typing import Iterable

SCHEMA_VERSION = 6


class AssetIndexStore:
    """Thread-safe SQLite store for indexed War Thunder .grp and .dxp.bin byte offsets."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA temp_store=MEMORY")
                conn.execute("PRAGMA cache_size=-16000")
                self._ensure_schema(conn)
            except Exception:
                conn.close()
                raise
            self._conn = conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _ensure_schema(self, conn: sqlite3.Connection | None = None) -> None:
        c = conn if conn is not None else self._conn
        assert c is not None
        c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None or int(row[0]) != SCHEMA_VERSION:
            c.executescript(
                """
                DROP TABLE IF EXISTS grp_entries;
                DROP TABLE IF EXISTS dxp_entries;
                DROP TABLE IF EXISTS packs;
                CREATE TABLE packs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rel TEXT UNIQUE NOT NULL,
                    kind TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime INTEGER NOT NULL
                );
                CREATE TABLE grp_entries (
                    pack_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    name_lower TEXT NOT NULL,
                    class_id INTEGER NOT NULL,
                    offset INTEGER NOT NULL,
                    size INTEGER NOT NULL
                );
                CREATE TABLE dxp_entries (
                    pack_id INTEGER NOT NULL,
                    tex_key TEXT NOT NULL,
                    name TEXT NOT NULL,
                    offset INTEGER NOT NULL,
                    header BLOB NOT NULL
                );
                """
            )
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
            c.commit()

    def _ensure_indexes(self) -> None:
        c = self._conn
        assert c is not None
        c.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_grp_pack ON grp_entries(pack_id);
            CREATE INDEX IF NOT EXISTS idx_grp_name ON grp_entries(name_lower);
            CREATE INDEX IF NOT EXISTS idx_grp_cid ON grp_entries(class_id);
            CREATE INDEX IF NOT EXISTS idx_dxp_pack ON dxp_entries(pack_id);
            CREATE INDEX IF NOT EXISTS idx_dxp_tex ON dxp_entries(tex_key);
            """
        )

    def get_packs(self) -> dict[str, tuple[int, str, int, int]]:
        """Return rel -> (pack_id, kind, size, mtime)."""
        with self._lock:
            self.open()
            rows = self._conn.execute("SELECT id, rel, kind, size, mtime FROM packs").fetchall()
            return {r[1]: (r[0], r[2], r[3], r[4]) for r in rows}

    def apply_updates(
        self,
        removed_grps: list[int],
        removed_dxps: list[int],
        grp_updates: list[tuple[str, int, int, list[tuple[str, int, int, int]]]],
        dxp_updates: list[tuple[str, int, int, list[tuple[str, str, int, bytes]]]],
        model_class_ids: Iterable[int],
        bulk_initial: bool = False,
    ) -> None:
        """Apply incremental (or initial bulk) pack updates in one transaction and refresh cached counts."""
        with self._lock:
            self.open()
            c = self._conn
            assert c is not None
            if bulk_initial:
                c.execute("PRAGMA synchronous=OFF")
            try:
                with c:
                    if removed_grps:
                        c.executemany("DELETE FROM grp_entries WHERE pack_id=?", ((pid,) for pid in removed_grps))
                        c.executemany("DELETE FROM packs WHERE id=?", ((pid,) for pid in removed_grps))
                    if removed_dxps:
                        c.executemany("DELETE FROM dxp_entries WHERE pack_id=?", ((pid,) for pid in removed_dxps))
                        c.executemany("DELETE FROM packs WHERE id=?", ((pid,) for pid in removed_dxps))

                    if grp_updates:
                        existing = {r[0]: r[1] for r in c.execute("SELECT rel, id FROM packs WHERE kind='grp'")}
                        grp_rows = []
                        for rel, sz, mt, entries in grp_updates:
                            pid = existing.get(rel)
                            if pid is not None:
                                c.execute("DELETE FROM grp_entries WHERE pack_id=?", (pid,))
                                c.execute("UPDATE packs SET size=?, mtime=? WHERE id=?", (sz, mt, pid))
                            else:
                                pid = c.execute(
                                    "INSERT INTO packs(rel, kind, size, mtime) VALUES(?, 'grp', ?, ?)",
                                    (rel, sz, mt),
                                ).lastrowid
                            for nm, cid, ofs, esz in entries:
                                grp_rows.append((pid, nm, nm.lower(), cid, ofs, esz))
                        c.executemany(
                            "INSERT INTO grp_entries(pack_id, name, name_lower, class_id, offset, size) "
                            "VALUES(?, ?, ?, ?, ?, ?)",
                            grp_rows,
                        )

                    if dxp_updates:
                        existing = {r[0]: r[1] for r in c.execute("SELECT rel, id FROM packs WHERE kind='dxp'")}
                        dxp_rows = []
                        for rel, sz, mt, entries in dxp_updates:
                            pid = existing.get(rel)
                            if pid is not None:
                                c.execute("DELETE FROM dxp_entries WHERE pack_id=?", (pid,))
                                c.execute("UPDATE packs SET size=?, mtime=? WHERE id=?", (sz, mt, pid))
                            else:
                                pid = c.execute(
                                    "INSERT INTO packs(rel, kind, size, mtime) VALUES(?, 'dxp', ?, ?)",
                                    (rel, sz, mt),
                                ).lastrowid
                            for tkey, nm, ofs, hdr in entries:
                                dxp_rows.append((pid, tkey, nm, ofs, hdr))
                        c.executemany(
                            "INSERT INTO dxp_entries(pack_id, tex_key, name, offset, header) VALUES(?, ?, ?, ?, ?)",
                            dxp_rows,
                        )

                self._ensure_indexes()
                cids = list(model_class_ids)
                q = ",".join("?" for _ in cids)
                n_grps = c.execute("SELECT COUNT(*) FROM packs WHERE kind='grp'").fetchone()[0]
                n_models = c.execute(f"SELECT COUNT(*) FROM grp_entries WHERE class_id IN ({q})", cids).fetchone()[0]
                n_tex = c.execute("SELECT COUNT(DISTINCT tex_key) FROM dxp_entries").fetchone()[0]
                c.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('counts', ?)",
                    (f"{n_grps},{n_models},{n_tex}",),
                )
                c.commit()
            finally:
                if bulk_initial:
                    c.execute("PRAGMA synchronous=NORMAL")

    # ------------------------------------------------------------------ GRP queries
    def grp_entries_for(self, grp_rel: str) -> list[dict]:
        with self._lock:
            self.open()
            rows = self._conn.execute(
                "SELECT e.name, e.class_id, e.offset, e.size "
                "FROM grp_entries e JOIN packs p ON e.pack_id = p.id WHERE p.rel=?",
                (grp_rel,),
            ).fetchall()
            return [{"name": r[0], "class_id": r[1], "offset": r[2], "size": r[3]} for r in rows]

    def find_by_name(self, name_lower: str) -> list[tuple[str, str, int, int, int]]:
        """Return [(name, grp_rel, class_id, offset, size)] for exact lowercase name."""
        with self._lock:
            self.open()
            return self._conn.execute(
                "SELECT e.name, p.rel, e.class_id, e.offset, e.size "
                "FROM grp_entries e JOIN packs p ON e.pack_id = p.id WHERE e.name_lower=?",
                (name_lower,),
            ).fetchall()

    def find_by_names(self, names_lower: Iterable[str]) -> list[tuple[str, str, int, int, int]]:
        items = list(dict.fromkeys(names_lower))
        if not items:
            return []
        out: list[tuple[str, str, int, int, int]] = []
        with self._lock:
            self.open()
            for i in range(0, len(items), 500):
                chunk = items[i : i + 500]
                q = ",".join("?" for _ in chunk)
                out.extend(
                    self._conn.execute(
                        f"SELECT e.name, p.rel, e.class_id, e.offset, e.size "
                        f"FROM grp_entries e JOIN packs p ON e.pack_id = p.id WHERE e.name_lower IN ({q})",
                        chunk,
                    ).fetchall()
                )
        return out

    def find_by_prefix(self, prefix_lower: str, class_id: int) -> list[tuple[str, str, int, int, int]]:
        with self._lock:
            self.open()
            return self._conn.execute(
                "SELECT e.name, p.rel, e.class_id, e.offset, e.size "
                "FROM grp_entries e JOIN packs p ON e.pack_id = p.id "
                "WHERE e.class_id=? AND (e.name_lower=? OR (e.name_lower >= ? AND e.name_lower < ?))",
                (class_id, prefix_lower, prefix_lower + "_", prefix_lower + "`"),
            ).fetchall()

    def find_models_containing(self, sub_lower: str, class_ids: Iterable[int]) -> list[tuple[str, str, int]]:
        cids = list(class_ids)
        q = ",".join("?" for _ in cids)
        with self._lock:
            self.open()
            return self._conn.execute(
                f"SELECT e.name, p.rel, e.class_id "
                f"FROM grp_entries e JOIN packs p ON e.pack_id = p.id "
                f"WHERE e.class_id IN ({q}) AND instr(e.name_lower, ?) > 0",
                (*cids, sub_lower),
            ).fetchall()

    def all_grp_rels(self) -> list[str]:
        with self._lock:
            self.open()
            return [r[0] for r in self._conn.execute("SELECT rel FROM packs WHERE kind='grp'").fetchall()]

    def all_models(self, class_ids: Iterable[int]) -> list[tuple[str, str, int]]:
        cids = list(class_ids)
        q = ",".join("?" for _ in cids)
        with self._lock:
            self.open()
            return self._conn.execute(
                f"SELECT e.name, p.rel, e.class_id "
                f"FROM grp_entries e JOIN packs p ON e.pack_id = p.id "
                f"WHERE e.class_id IN ({q}) ORDER BY e.name_lower",
                cids,
            ).fetchall()

    # ------------------------------------------------------------------ DXP texture queries
    def find_textures(self, tex_keys: Iterable[str]) -> dict[str, list[tuple[str, str, int, bytes]]]:
        """Batch lookup: tex_key -> [(dxp_rel, raw_name, data_offset, header_32b)]."""
        keys = list(dict.fromkeys(k for k in tex_keys if k))
        if not keys:
            return {}
        out: dict[str, list[tuple[str, str, int, bytes]]] = {}
        with self._lock:
            self.open()
            for i in range(0, len(keys), 500):
                chunk = keys[i : i + 500]
                q = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT d.tex_key, p.rel, d.name, d.offset, d.header "
                    f"FROM dxp_entries d JOIN packs p ON d.pack_id = p.id WHERE d.tex_key IN ({q})",
                    chunk,
                ).fetchall()
                for tkey, dxp_rel, name, ofs, hdr in rows:
                    out.setdefault(tkey, []).append((dxp_rel, name, ofs, bytes(hdr)))
        return out

    def existing_textures(self, tex_keys: Iterable[str]) -> set[str]:
        keys = list(dict.fromkeys(k for k in tex_keys if k))
        if not keys:
            return set()
        found: set[str] = set()
        with self._lock:
            self.open()
            for i in range(0, len(keys), 500):
                chunk = keys[i : i + 500]
                q = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    f"SELECT DISTINCT tex_key FROM dxp_entries WHERE tex_key IN ({q})",
                    chunk,
                ).fetchall()
                found.update(r[0] for r in rows)
        return found

    def counts(self, model_class_ids: Iterable[int]) -> tuple[int, int, int]:
        """Return (n_grp_packs, n_models, n_distinct_textures), cached in meta for O(1) warm startup."""
        with self._lock:
            self.open()
            row = self._conn.execute("SELECT value FROM meta WHERE key='counts'").fetchone()
            if row:
                parts = row[0].split(",")
                if len(parts) == 3:
                    return int(parts[0]), int(parts[1]), int(parts[2])
            cids = list(model_class_ids)
            q = ",".join("?" for _ in cids)
            n_grps = self._conn.execute("SELECT COUNT(*) FROM packs WHERE kind='grp'").fetchone()[0]
            n_models = self._conn.execute(f"SELECT COUNT(*) FROM grp_entries WHERE class_id IN ({q})", cids).fetchone()[0]
            n_tex = self._conn.execute("SELECT COUNT(DISTINCT tex_key) FROM dxp_entries").fetchone()[0]
            return n_grps, n_models, n_tex
