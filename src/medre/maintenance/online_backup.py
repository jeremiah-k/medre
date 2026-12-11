"""Online core-database backup through SQLite's backup API.

``create_online_backup`` copies one SQLite database into a caller-chosen
file without acquiring an exclusive lock on the source. SQLite may wait
for locks or restart copy progress under concurrent writes.
The result is a standalone database in rollback-journal mode that contains
every transaction committed at a consistent point during the copy,
including committed WAL content, and that passes an integrity check before
publication. The destination is reserved exclusively: an existing file is
never overwritten or replaced, and a failed copy removes its staged file.

This covers the core database only. Native identity material, adapter
ledgers, and transport-owned stores are outside its scope; a complete
stopped installation still requires the stopped-state snapshot workflow.

Reading a WAL-mode source makes SQLite create its ``-shm`` and ``-wal``
sidecars when they are absent, as a stopped database's are. The backup never
deletes source sidecars, because another process may still own them.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

__all__ = ["OnlineBackupError", "create_online_backup"]

_SQLITE_MAGIC = b"SQLite format 3\x00"
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")

#: How long the source must answer a read before the copy starts. SQLite's
#: backup API retries a busy or locked source without a bound, so a process
#: holding an exclusive lock would otherwise stall the command indefinitely.
_SOURCE_BUSY_TIMEOUT_SECONDS = 5.0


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
    """Link the staged file onto an absent destination without clobbering.

    POSIX publishes through a hard link so an existing destination is
    refused atomically; Windows ``os.rename`` refuses every existing
    destination on its own. The staged name is removed by the caller's
    cleanup rather than here, so a failure after publication can never be
    reported as a failed backup.
    """
    if os.name == "nt":
        os.rename(staged, destination)
        return
    os.link(staged, destination)


def _open_readable_source(source: Path) -> sqlite3.Connection:
    """Open the source read-only and prove that it answers right now.

    The backup API retries a busy or locked source without a bound, so this
    probe turns "another process holds an exclusive lock" into a prompt
    refusal instead of an indefinite wait. A writer that takes the lock after
    the probe still makes the copy wait.
    """
    reader = sqlite3.connect(
        f"{source.as_uri()}?mode=ro", uri=True, timeout=_SOURCE_BUSY_TIMEOUT_SECONDS
    )
    try:
        reader.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        reader.close()
        raise OnlineBackupError(
            f"source database is not readable right now ({exc}); stop the "
            "writer holding it and retry"
        ) from exc
    return reader


def _require_available_destination(source: Path, target: Path) -> None:
    # SQLite associates sidecars by filename. Publishing a backup over a
    # source sidecar or beside a stale destination journal is unsafe even if
    # the destination database itself does not yet exist.
    if target in {
        source.with_name(source.name + suffix) for suffix in _SQLITE_SIDECARS
    }:
        raise OnlineBackupError(
            "backup destination is a reserved source database sidecar"
        )
    for candidate in (
        target,
        *(target.with_name(target.name + suffix) for suffix in _SQLITE_SIDECARS),
    ):
        if candidate.is_symlink() or candidate.exists():
            raise OnlineBackupError(
                f"backup destination or its sidecar already exists: {candidate}"
            )


def create_online_backup(
    db_path: str | os.PathLike[str], destination: str | os.PathLike[str]
) -> Path:
    """Copy the SQLite database at *db_path* to *destination* online.

    The copy includes committed WAL content, is collapsed into one portable
    rollback-journal file, is verified with ``PRAGMA quick_check`` and
    ``PRAGMA foreign_key_check``, and is published only after verification.
    The destination must not exist and its parent directory must exist; the
    published file has mode 0600 on POSIX; Windows access is governed by
    the destination directory ACL. The copy takes no exclusive lock on the
    source.

    Returns the resolved destination path.
    """
    staged: Path | None = None
    published = False
    try:
        source = Path(db_path).resolve()
        supplied = Path(destination).absolute()
        target = supplied.parent.resolve() / supplied.name
        _require_available_destination(source, target)
        if not target.parent.is_dir():
            raise OnlineBackupError(
                f"backup destination directory does not exist: {target.parent}"
            )
        _require_sqlite_source(source)

        descriptor, staged_name = tempfile.mkstemp(
            prefix=f".{target.name}.medre-backup-", dir=target.parent
        )
        staged = Path(staged_name)
        os.close(descriptor)
        reader = _open_readable_source(source)
        try:
            writer = sqlite3.connect(str(staged))
            try:
                reader.backup(writer)
                # The copy inherits the source's WAL journal mode. Collapse
                # its committed pages into one portable SQLite file, exactly
                # as the stopped-state snapshot capture does.
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                mode = writer.execute("PRAGMA journal_mode=DELETE").fetchone()
                if mode != ("delete",):
                    raise OnlineBackupError("backup could not leave WAL mode")
            finally:
                writer.close()
        finally:
            reader.close()
        os.chmod(staged, 0o600)
        _verify_sqlite_file(staged)
        with staged.open("r+b") as handle:
            os.fsync(handle.fileno())
            if sys.platform == "darwin":
                # fsync can leave contents in a volatile drive cache on macOS,
                # and the reset path deletes the original once this returns.
                import fcntl

                fcntl.fcntl(handle.fileno(), fcntl.F_FULLFSYNC)
        _require_available_destination(source, target)
        _publish_exclusive(staged, target)
        published = True
        if os.name != "nt":
            descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    except OnlineBackupError:
        raise
    except (OSError, sqlite3.Error) as exc:
        if published:
            raise OnlineBackupError(
                f"backup published at {target}, but directory durability was not confirmed: {exc}"
            ) from exc
        raise OnlineBackupError(f"online backup failed: {exc}") from exc
    finally:
        if staged is not None:
            for path in (
                staged,
                *(
                    staged.with_name(staged.name + suffix)
                    for suffix in _SQLITE_SIDECARS
                ),
            ):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    # Preserve the primary failure and leave a discoverable
                    # private staged file if filesystem cleanup itself fails.
                    pass
    return target
