"""Online core-database backup: verified copy, committed WAL content, safety.

Covers the ``medre storage backup`` surface and the
``medre.maintenance.online_backup`` module contract: the copy contains
committed WAL content from a database another process is actively using,
passes integrity and foreign-key checks, is a standalone rollback-journal
file without sidecars, and an existing destination is never overwritten.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from medre.cli import main
from medre.cli.exit_codes import EXIT_BUILD
from medre.maintenance.online_backup import (
    OnlineBackupError,
    create_online_backup,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_cli_exit(*args: str) -> tuple[int, str, str]:
    """Run CLI expecting a SystemExit, returns (exit_code, stdout, stderr)."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    stdout = io.StringIO()
    stderr = io.StringIO()
    code: int = 0
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            main(list(args))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    return code, stdout.getvalue(), stderr.getvalue()


def _seed_wal_database(db_path: Path) -> sqlite3.Connection:
    """Open a WAL database with committed, uncheckpointed content."""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS plugin_state ("
        "plugin_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, PRIMARY KEY(plugin_id, key))"
    )
    conn.execute(
        "INSERT OR REPLACE INTO plugin_state "
        "(plugin_id, key, value, updated_at) VALUES ('probe', 'marker', 'live', 't')"
    )
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# Module contract
# ---------------------------------------------------------------------------


def test_backup_contains_committed_wal_content_of_a_live_database(
    tmp_path: Path,
) -> None:
    """A database another connection keeps open backs up with its commits."""
    db_path = tmp_path / "live.sqlite"
    live = _seed_wal_database(db_path)
    try:
        # The live connection keeps committed frames in the source WAL.
        assert (tmp_path / "live.sqlite-wal").stat().st_size > 0

        destination = tmp_path / "backups" / "snapshot.sqlite"
        destination.parent.mkdir()
        result = create_online_backup(db_path, destination)

        assert result == destination.resolve()
        assert destination.exists()
        # A standalone snapshot: no sidecars, rollback-journal mode.
        assert not destination.with_name(destination.name + "-wal").exists()
        assert not destination.with_name(destination.name + "-shm").exists()
    finally:
        live.close()

    check = sqlite3.connect(str(destination))
    try:
        assert check.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert check.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert check.execute("PRAGMA foreign_key_check").fetchall() == []
        row = check.execute(
            "SELECT value FROM plugin_state WHERE plugin_id = 'probe'"
        ).fetchone()
    finally:
        check.close()
    assert row == ("live",)


def test_backup_refuses_existing_destination(tmp_path: Path) -> None:
    """An existing destination file is never overwritten."""
    db_path = tmp_path / "live.sqlite"
    live = _seed_wal_database(db_path)
    try:
        destination = tmp_path / "snapshot.sqlite"
        destination.write_bytes(b"previous content")
        with pytest.raises(OnlineBackupError, match="already exists"):
            create_online_backup(db_path, destination)
        assert destination.read_bytes() == b"previous content"
    finally:
        live.close()


def test_backup_refuses_missing_parent_directory(tmp_path: Path) -> None:
    """A destination whose parent directory does not exist is refused."""
    db_path = tmp_path / "live.sqlite"
    live = _seed_wal_database(db_path)
    try:
        with pytest.raises(OnlineBackupError, match="directory does not exist"):
            create_online_backup(db_path, tmp_path / "absent-dir" / "snap.sqlite")
    finally:
        live.close()


def test_backup_refuses_non_sqlite_source(tmp_path: Path) -> None:
    """A source without SQLite magic bytes is refused before any copy."""
    source = tmp_path / "not-a-db.sqlite"
    source.write_text("hello world")
    with pytest.raises(OnlineBackupError, match="does not appear to be a SQLite"):
        create_online_backup(source, tmp_path / "snap.sqlite")
    assert not (tmp_path / "snap.sqlite").exists()


def test_backup_leaves_no_staged_file_on_failure(tmp_path: Path) -> None:
    """A refused or failed copy removes its staged file."""
    db_path = tmp_path / "live.sqlite"
    live = _seed_wal_database(db_path)
    try:
        destination = tmp_path / "snapshot.sqlite"
        destination.write_bytes(b"previous content")
        with pytest.raises(OnlineBackupError):
            create_online_backup(db_path, destination)
        leftovers = [
            p for p in tmp_path.iterdir() if p.name.startswith(".snapshot.sqlite")
        ]
        assert leftovers == []
    finally:
        live.close()


def test_backup_works_while_another_writer_holds_a_transaction(
    tmp_path: Path,
) -> None:
    """An active writer transaction does not prevent the online copy."""
    db_path = tmp_path / "live.sqlite"
    writer = _seed_wal_database(db_path)
    blocker = sqlite3.connect(str(db_path), timeout=0, isolation_level=None)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        destination = tmp_path / "snapshot.sqlite"
        create_online_backup(db_path, destination)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
        writer.close()
    check = sqlite3.connect(str(destination))
    try:
        assert check.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    finally:
        check.close()


# ---------------------------------------------------------------------------
# CLI surface
# ---------------------------------------------------------------------------


def test_cli_storage_backup_writes_and_prints_destination(tmp_path: Path) -> None:
    """`medre storage backup` prints the destination and integrity verdict."""
    db_path = tmp_path / "live.sqlite"
    live = _seed_wal_database(db_path)
    try:
        destination = tmp_path / "private" / "snapshot.sqlite"
        destination.parent.mkdir()
        code, stdout, stderr = _run_cli_exit(
            "storage",
            "backup",
            "--storage-path",
            str(db_path),
            str(destination),
        )
    finally:
        live.close()
    assert code == 0, stderr
    assert f"Backup: {destination.resolve()}" in stdout
    assert "Integrity: ok" in stdout
    assert destination.exists()


def test_cli_storage_backup_refuses_existing_destination(tmp_path: Path) -> None:
    """`medre storage backup` exits with a build error on an existing file."""
    db_path = tmp_path / "live.sqlite"
    live = _seed_wal_database(db_path)
    try:
        destination = tmp_path / "snapshot.sqlite"
        destination.write_bytes(b"previous content")
        code, stdout, stderr = _run_cli_exit(
            "storage",
            "backup",
            "--storage-path",
            str(db_path),
            str(destination),
        )
    finally:
        live.close()
    assert code == EXIT_BUILD
    assert stdout == ""
    assert "already exists" in stderr
    assert destination.read_bytes() == b"previous content"


def test_cli_storage_backup_refuses_missing_source(tmp_path: Path) -> None:
    """`medre storage backup` reports a missing source database."""
    code, stdout, stderr = _run_cli_exit(
        "storage",
        "backup",
        "--storage-path",
        str(tmp_path / "missing.sqlite"),
        str(tmp_path / "snapshot.sqlite"),
    )
    assert code == EXIT_BUILD
    assert stdout == ""
    assert "file not found" in stderr.lower()


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_backup_refuses_source_sidecar_destination(tmp_path, suffix):
    source = tmp_path / "source.db"
    db = sqlite3.connect(source)
    db.execute("CREATE TABLE sample (id INTEGER)")
    db.commit()
    db.close()
    target = source.with_name(source.name + suffix)
    assert not target.exists()
    with pytest.raises(OnlineBackupError, match="reserved source"):
        create_online_backup(source, target)
    assert not target.exists()


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_backup_refuses_destination_with_orphan_sidecar(tmp_path, suffix):
    source = tmp_path / "source.db"
    db = sqlite3.connect(source)
    db.execute("CREATE TABLE sample (id INTEGER)")
    db.commit()
    db.close()
    target = tmp_path / "backup.db"
    sidecar = target.with_name(target.name + suffix)
    sidecar.write_bytes(b"old evidence")
    with pytest.raises(OnlineBackupError, match="sidecar already exists"):
        create_online_backup(source, target)
    assert not target.exists()
    assert sidecar.read_bytes() == b"old evidence"


def test_backup_cleans_up_a_staged_copy_when_verification_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure after the copy exists removes the staged file and its sidecars."""
    from medre.maintenance import online_backup

    source = tmp_path / "source.db"
    db = sqlite3.connect(source)
    db.execute("CREATE TABLE sample (id INTEGER)")
    db.execute("INSERT INTO sample VALUES (1)")
    db.commit()
    db.close()
    before = source.read_bytes()

    def _refuse_verification(_path: Path) -> None:
        raise OnlineBackupError("injected verification failure")

    monkeypatch.setattr(online_backup, "_verify_sqlite_file", _refuse_verification)

    target = tmp_path / "backup.db"
    with pytest.raises(OnlineBackupError, match="injected verification failure"):
        create_online_backup(source, target)

    assert not target.exists()
    assert [p.name for p in tmp_path.iterdir()] == ["source.db"]
    assert source.read_bytes() == before


def test_backup_refuses_a_source_locked_by_another_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exclusively locked source is refused promptly instead of stalling."""
    from medre.maintenance import online_backup

    source = tmp_path / "source.db"
    db = sqlite3.connect(source)
    db.execute("CREATE TABLE sample (id INTEGER)")
    db.commit()
    db.close()

    holder = sqlite3.connect(source, isolation_level=None)
    try:
        holder.execute("BEGIN EXCLUSIVE")
        monkeypatch.setattr(online_backup, "_SOURCE_BUSY_TIMEOUT_SECONDS", 0.2)
        target = tmp_path / "backup.db"
        with pytest.raises(OnlineBackupError, match="not readable right now"):
            create_online_backup(source, target)
        assert not target.exists()
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_publication_is_reported_even_when_staged_cleanup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused staged-name removal never turns a published backup into a failure."""
    source = tmp_path / "source.db"
    db = sqlite3.connect(source)
    db.execute("CREATE TABLE sample (id INTEGER)")
    db.execute("INSERT INTO sample VALUES (7)")
    db.commit()
    db.close()

    real_unlink = Path.unlink

    def _refuse_staged_removal(self: Path, missing_ok: bool = False) -> None:
        if self.name.startswith(".backup.db.medre-backup-"):
            raise OSError("cleanup refused")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", _refuse_staged_removal)

    target = tmp_path / "backup.db"
    assert create_online_backup(source, target) == target.resolve()

    check = sqlite3.connect(str(target))
    try:
        assert check.execute("SELECT id FROM sample").fetchall() == [(7,)]
    finally:
        check.close()


def test_backup_of_a_stopped_wal_database_keeps_its_rows(tmp_path: Path) -> None:
    """A stopped WAL database has no sidecars; the copy still carries its rows."""
    source = tmp_path / "stopped.db"
    connection = sqlite3.connect(source)
    try:
        connection.execute("PRAGMA journal_mode=WAL").fetchone()
        connection.execute("CREATE TABLE t(x)")
        connection.execute("INSERT INTO t VALUES (1)")
        connection.commit()
    finally:
        connection.close()
    assert not (tmp_path / "stopped.db-wal").exists()

    destination = tmp_path / "stopped.bak.db"
    assert create_online_backup(source, destination) == destination

    check = sqlite3.connect(f"{destination.as_uri()}?mode=ro", uri=True)
    try:
        assert check.execute("SELECT * FROM t").fetchall() == [(1,)]
        assert check.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    finally:
        check.close()
    # The source is untouched, and its recreated sidecars are never deleted.
    assert source.is_file()
