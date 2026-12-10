"""Online core-database backup through SQLite's backup API.

``create_online_backup`` copies one SQLite database into a caller-chosen
file while the source stays available to concurrent readers and writers.
The result is a standalone database in rollback-journal mode that contains
every transaction committed at a consistent point during the copy,
including committed WAL content, and that passes an integrity check before
publication. The destination is reserved exclusively: an existing file is
never overwritten or replaced, and a failed copy removes its staged file.

This covers the core database only. Native identity material, adapter
ledgers, and transport-owned stores are outside its scope; a complete
stopped installation still requires the stopped-state snapshot workflow.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

__all__ = ["OnlineBackupError", "create_online_backup"]

_SQLITE_MAGIC = b"SQLite format 3\x00"


class OnlineBackupError(RuntimeError):
    """Refusal or failure raised while creating an online backup."""


def _require_sqlite_source(source: Path) -> None:
    """Refuse missing, unreadable, or non-SQLite sources before opening."""
    try:
        with open(source, "rb") as handle:
            header = handle.read(16)
    except OSError as exc:
        raise OnlineBackupError(f"cannot read source database: {exc}") from exc
    if header[:16] != _SQLITE_MAGIC:
        raise OnlineBackupError(
            "source does not appear to be a SQLite database; refusing to copy"
        )


def _verify_sqlite_file(path: Path) -> None:
    """Validate a completed backup read-only without changing it."""
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise OnlineBackupError("backup failed the SQLite integrity check")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise OnlineBackupError("backup failed the SQLite foreign-key check")
    finally:
        conn.close()


def _publish_exclusive(staged: Path, destination: Path) -> None:
    """Move the staged file onto an absent destination without clobbering.

    POSIX publishes through a hard link so an existing destination is
    refused atomically; Windows ``os.rename`` refuses every existing
    destination on its own.
    """
    if os.name == "nt":
        os.rename(staged, destination)
        return
    os.link(staged, destination)
    os.unlink(staged)


def create_online_backup(
    db_path: str | os.PathLike[str], destination: str | os.PathLike[str]
) -> Path:
    """Copy the SQLite database at *db_path* to *destination* online.

    The copy includes committed WAL content, is collapsed into one portable
    rollback-journal file, is verified with ``PRAGMA quick_check`` and
    ``PRAGMA foreign_key_check``, and is published only after verification.
    The destination must not exist and its parent directory must exist; the
    published file is readable and writable by its owner only. The source is
    never modified and never blocked for longer than one copy pass; readers
    and writers on the source keep working throughout.

    Returns the resolved destination path.
    """
    source = Path(db_path).resolve()
    target = Path(destination).absolute()
    if target.is_symlink() or target.exists() or target.is_dir():
        raise OnlineBackupError(f"backup destination already exists: {target}")
    if not target.parent.is_dir():
        raise OnlineBackupError(
            f"backup destination directory does not exist: {target.parent}"
        )
    _require_sqlite_source(source)

    descriptor, staged_name = tempfile.mkstemp(
        prefix=f".{target.name}.medre-backup-", dir=target.parent
    )
    os.close(descriptor)
    staged = Path(staged_name)
    try:
        reader = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
        try:
            writer = sqlite3.connect(str(staged))
            try:
                reader.backup(writer)
                # The copy inherits the source's WAL journal mode. Collapse
                # its committed pages into one portable SQLite file, exactly
                # as the stopped-state snapshot capture does.
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                writer.execute("PRAGMA journal_mode=DELETE")
            finally:
                writer.close()
        finally:
            reader.close()
        os.chmod(staged, 0o600)
        _verify_sqlite_file(staged)
        _publish_exclusive(staged, target)
    except OnlineBackupError:
        staged.unlink(missing_ok=True)
        raise
    except (OSError, sqlite3.Error) as exc:
        staged.unlink(missing_ok=True)
        raise OnlineBackupError(f"online backup failed: {exc}") from exc
    return target
