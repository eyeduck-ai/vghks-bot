"""Recognize legacy unversioned IVI stores without accepting arbitrary SQLite files."""
from __future__ import annotations

from .database_format import FORMAT
from .storage import StorageError

# PRAGMA table_info: column name, declared type and position in the primary key.
_LIBRARY = {
    "subjects": (("mrn", "TEXT", 1), ("raw", "BLOB", 0), ("data", "BLOB", 0),
                 ("saved", "TEXT", 0), ("version", "TEXT", 0)),
    "blobs": (("mrn", "TEXT", 1), ("sha", "TEXT", 2), ("mime", "TEXT", 0),
              ("content", "BLOB", 0), ("prediction", "BLOB", 0)),
    "changes": (("revision", "INTEGER", 1), ("mrn", "TEXT", 0), ("kind", "TEXT", 0),
                ("key", "TEXT", 0), ("data", "BLOB", 0), ("edited", "TEXT", 0)),
    # Optional on read. An editable library creates these on its next write.
    "ivi_sources": (("mrn", "TEXT", 1), ("source", "TEXT", 2), ("signature", "TEXT", 0),
                    ("data", "BLOB", 0)),
    "ivi_evidence": (("mrn", "TEXT", 1), ("day", "TEXT", 2), ("data", "BLOB", 0)),
    "report_versions": (("revision", "INTEGER", 1), ("mrn", "TEXT", 0), ("report", "TEXT", 0),
                        ("signature", "TEXT", 0), ("superseded", "TEXT", 0), ("edit_revision", "INTEGER", 0),
                        ("data", "BLOB", 0)),
    "intake": (("cohort", "TEXT", 1), ("day", "TEXT", 0), ("progress", "TEXT", 0)),
    "intake_rows": (("cohort", "TEXT", 1), ("mrn", "TEXT", 2), ("progress", "TEXT", 0)),
    "resource_gaps": (("tool", "TEXT", 1), ("mrn", "TEXT", 2), ("kind", "TEXT", 3), ("item", "TEXT", 4),
                      ("target", "TEXT", 0), ("attempts", "INTEGER", 0), ("due", "REAL", 0)),
    "subject_state": (("mrn", "TEXT", 1), ("kind", "TEXT", 2), ("data", "BLOB", 0)),
}
_CACHE = {
    "entries": (("id", "TEXT", 1), ("day", "TEXT", 0), ("payload", "BLOB", 0), ("checksum", "TEXT", 0)),
}


def check_retina_schema(db, *, cache=False, allow_empty=False):
    """Read-only validation. A new file is allowed only on initial library creation."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, FORMAT):
        raise StorageError("IVI 資料庫版本不相容。")
    objects = dict(db.execute("SELECT name,type FROM sqlite_master WHERE type!='index' AND name NOT GLOB 'sqlite_*'"))
    if not objects and not version and allow_empty:
        return version
    expected = _CACHE if cache else _LIBRARY
    required = {"entries"} if cache else {"subjects", "blobs", "changes"}
    if not required <= objects.keys() <= expected.keys() or any(t != "table" for t in objects.values()):
        raise StorageError("IVI 資料庫缺少必要資料表或格式不相容。")
    for table in objects:
        info = db.execute(f"PRAGMA table_info({table})")
        if tuple((row[1], row[2].upper(), row[5]) for row in info) != expected[table]:
            raise StorageError("IVI 資料庫欄位不相容。")
    return version
