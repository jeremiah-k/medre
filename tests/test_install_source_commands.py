# medre-test-tier: compatibility
"""Install sources on the CLI: recording, pinning, updating, and reporting.

Pins are enforced in the uv request as full commits, the policy reconciles
against the receipt after every managed operation, and no credential from a
source URL reaches any reported output. The end-to-end contracts run against
real uv in tests/test_install_sources_uv.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from medre import install_lock as il
from medre import tool_management as tm
from medre.cli.main import main

MATRIX_SHA = "42697444c6cda37c180a86b7bf8a6566236a0cb3"
MOVED_SHA = "02b6ac8201d3ed65aa4e37a6b96d2c934d79c8ff"
OLD_SHA = "0" * 40
MATRIX_DIST = "medre-adapter-matrix"
PROVIDERS = {MATRIX_DIST: {"matrix"}, "medre-adapter-meshtastic": {"meshtastic"}}


def write_receipt(path: Path, matrix_ref: str, matrix_fragment: str) -> None:
    """Write the receipt uv leaves behind after installing core and adapters."""
    (path / "uv-receipt.toml").write_text(
        "[tool]\n"
        "requirements = [\n"
        f'    {{ name = "medre", git = "https://example.com/core.git?rev={"a" * 40}#{"b" * 40}" }},\n'
        '    { name = "medre-adapter-matrix", git = '
        f'"https://github.com/jeremiah-k/medre-adapter-matrix.git?rev={matrix_ref}#{matrix_fragment}"'
        " },\n"
        '    { name = "medre-adapter-meshtastic", git = '
        f'"https://github.com/jeremiah-k/medre-adapter-meshtastic.git?rev={"c" * 40}#{"d" * 40}"'
        " },\n"
        "]\n"
        'entrypoints = [ { name = "medre", from = "medre" } ]\n'
    )


@pytest.fixture
def tool(tmp_path, monkeypatch):
    """A uv tool installation whose receipt the fake uv run can rewrite."""
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    monkeypatch.setattr(
        "medre.self_upgrade.installed_adapters", lambda **kwargs: PROVIDERS
    )
    monkeypatch.setattr(
        "medre.cli.install_commands._source_mutation_supported", lambda: True
    )
    from contextlib import nullcontext

    monkeypatch.setattr(
        "medre.source_overlay.source_state_lock", lambda *args: nullcontext(())
    )
    catalog = tm.sources_path()
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(
        "adapters:\n  matrix: medre-adapter-matrix @ git+https://github.com/jeremiah-k/medre-adapter-matrix.git@main\n"
    )
    original_path = il.lockfile_path
    monkeypatch.setattr(
        il,
        "lockfile_path",
        lambda path=None, *, environment=None: original_path(
            path, environment=environment or tmp_path
        ),
    )
    monkeypatch.setattr(
        il, "_metadata_sources", lambda prefix=None: il._receipt_sources(tmp_path)
    )
    write_receipt(tmp_path, "main", OLD_SHA)
    installation = tm.ToolInstallation.from_receipt(tmp_path, uv="/bin/uv")
    monkeypatch.setattr(tm.ToolInstallation, "inspect", lambda: installation)
    return installation


def fake_uv_run(installation, matrix_ref: str, matrix_fragment: str):
    """A package operation that installs by rewriting the receipt on disk."""

    def run(command, *args, **kwargs):
        write_receipt(Path(installation.prefix), matrix_ref, matrix_fragment)
        fresh = tm.ToolInstallation.from_receipt(installation.prefix)
        if command[2] == "install" and not any(
            MATRIX_DIST in command[i + 1]
            for i, value in enumerate(command)
            if value in {"--with", "--with-editable"}
        ):
            path = installation.prefix / "uv-receipt.toml"
            path.write_text(
                "\n".join(
                    line
                    for line in path.read_text().splitlines()
                    if f'name = "{MATRIX_DIST}"' not in line
                )
                + "\n"
            )
            fresh = tm.ToolInstallation.from_receipt(installation.prefix)
        installation.receipt.clear()
        installation.receipt.update(fresh.receipt)
        run.commands.append(command)
        return SimpleNamespace(returncode=0)

    run.commands = []
    return run


def seed_lockfile(record: il.InstallSource, installation) -> None:
    il.save_install_sources(
        {MATRIX_DIST: record}, environment=Path(installation.prefix)
    )


def tracked_record(resolved: str = OLD_SHA) -> il.InstallSource:
    return il.InstallSource(
        il.TRACK,
        "https://github.com/jeremiah-k/medre-adapter-matrix.git",
        "main",
        resolved,
        "2026-12-10T04:12:00Z",
    )


def pinned_record(ref: str, resolved: str = OLD_SHA) -> il.InstallSource:
    return il.InstallSource(
        il.PINNED,
        "https://github.com/jeremiah-k/medre-adapter-matrix.git",
        ref,
        resolved,
        "2026-12-10T04:12:00Z",
        "main",
    )


def expect_refusal(monkeypatch, arguments) -> None:
    monkeypatch.setattr(
        tm.subprocess, "run", lambda *a, **k: pytest.fail("refusal changed packages")
    )
    with pytest.raises(SystemExit) as exc:
        main(arguments)
    assert exc.value.code == 2


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


def test_install_tracks_main_and_records_what_it_resolved(tool, monkeypatch):
    run = fake_uv_run(tool, "main", MATRIX_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "install", "matrix"])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.TRACK
    assert record.ref == "main"
    assert record.resolved == MATRIX_SHA
    assert record.url == "https://github.com/jeremiah-k/medre-adapter-matrix.git"


def test_dry_run_changes_no_packages_and_records_nothing(tool, monkeypatch):
    monkeypatch.setattr(
        tm.subprocess, "run", lambda *a, **k: pytest.fail("dry run changed packages")
    )
    main(["adapters", "install", "matrix", "--dry-run"])
    assert not il.lockfile_path().exists()


def test_install_pin_installs_exactly_that_revision(tool, monkeypatch):
    run = fake_uv_run(tool, MOVED_SHA, MOVED_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "install", "matrix", "--pin", MOVED_SHA])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == MOVED_SHA
    assert record.resolved == MOVED_SHA
    assert any(
        f"git+https://github.com/jeremiah-k/medre-adapter-matrix.git@{MOVED_SHA}"
        in argument
        for argument in run.commands[0]
    )


def test_install_pin_extras_are_retained(tool, monkeypatch):
    run = fake_uv_run(tool, MOVED_SHA, MOVED_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "install", "matrix[e2e]", "--pin", MOVED_SHA])
    assert any(
        "medre-adapter-matrix[e2e] @ git+" in argument for argument in run.commands[0]
    )


def test_install_never_silently_moves_a_pinned_source(tool, monkeypatch):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    expect_refusal(monkeypatch, ["adapters", "install", "matrix"])
    assert (
        il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST].ref
        == MOVED_SHA
    )


def test_remove_drops_the_record(tool, monkeypatch):
    run = fake_uv_run(tool, "main", MATRIX_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "install", "matrix"])
    main(["adapters", "remove", "matrix"])
    assert MATRIX_DIST not in il.load_install_sources(environment=Path(tool.prefix))


# ---------------------------------------------------------------------------
# Update and reconciliation
# ---------------------------------------------------------------------------


def test_update_advances_a_tracked_source_and_records_it(tool, monkeypatch):
    seed_lockfile(tracked_record(), tool)
    run = fake_uv_run(tool, "main", MATRIX_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "update", "matrix"])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.TRACK
    assert record.ref == "main"
    assert record.resolved == MATRIX_SHA


def test_reconcile_leaves_agreeing_records_untouched(tool, monkeypatch):
    seed_lockfile(tracked_record(MATRIX_SHA), tool)
    run = fake_uv_run(tool, "main", MATRIX_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "update", "matrix"])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.resolved_at == "2026-12-10T04:12:00Z"


def test_update_refuses_a_pinned_source_without_a_target(tool, monkeypatch):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    expect_refusal(monkeypatch, ["adapters", "update", "matrix"])
    assert (
        il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST].resolved
        == MOVED_SHA
    )


def test_update_to_moves_a_pinned_source_explicitly(tool, monkeypatch):
    seed_lockfile(pinned_record(OLD_SHA), tool)
    run = fake_uv_run(tool, MOVED_SHA, MOVED_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "update", "matrix", "--to", MOVED_SHA])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == MOVED_SHA
    assert record.resolved == MOVED_SHA


def test_update_to_requires_a_pinned_source(tool, monkeypatch):
    expect_refusal(monkeypatch, ["adapters", "update", "matrix", "--to", MOVED_SHA])


def test_bulk_update_refuses_a_pin_the_request_can_move(tool, monkeypatch):
    seed_lockfile(pinned_record("v1.2.0"), tool)
    write_receipt(Path(tool.prefix), "v1.2.0", OLD_SHA)
    expect_refusal(monkeypatch, ["update"])


def test_bulk_update_keeps_an_enforced_pin_and_names_it(tool, monkeypatch, capsys):
    seed_lockfile(pinned_record(OLD_SHA), tool)
    write_receipt(tool.prefix, OLD_SHA, OLD_SHA)
    tool.receipt.update(tm.ToolInstallation.from_receipt(tool.prefix).receipt)
    run = fake_uv_run(tool, OLD_SHA, OLD_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["update"])
    assert "Pinned install sources are not advanced" in capsys.readouterr().out
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == OLD_SHA


def test_bulk_update_refuses_an_externally_changed_pin(tool, monkeypatch):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    expect_refusal(monkeypatch, ["update"])


def test_reset_skips_pinned_adapters_and_names_them(tool, monkeypatch, capsys):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    write_receipt(tool.prefix, MOVED_SHA, MOVED_SHA)
    tool.receipt.update(tm.ToolInstallation.from_receipt(tool.prefix).receipt)
    monkeypatch.setattr(
        tm.subprocess, "run", lambda *a, **k: pytest.fail("dry run changed packages")
    )
    main(["adapters", "reset", "--dry-run"])
    output = capsys.readouterr().out
    assert "Pinned adapters keep their recorded revision" in output
    assert MATRIX_DIST in output


# ---------------------------------------------------------------------------
# Pin and unpin
# ---------------------------------------------------------------------------


def test_pin_enforces_the_installed_commit_in_the_request(tool, monkeypatch):
    seed_lockfile(tracked_record(OLD_SHA), tool)
    run = fake_uv_run(tool, OLD_SHA, OLD_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "pin", "matrix"])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == OLD_SHA
    assert record.resolved == OLD_SHA
    assert any(
        f"git+https://github.com/jeremiah-k/medre-adapter-matrix.git@{OLD_SHA}"
        in argument
        for argument in run.commands[0]
    )


def test_pin_creates_the_policy_at_the_installed_commit(tool, monkeypatch):
    run = fake_uv_run(tool, OLD_SHA, OLD_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "pin", "matrix"])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == OLD_SHA


def test_pin_refuses_an_already_pinned_source(tool, monkeypatch):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    expect_refusal(monkeypatch, ["adapters", "pin", "matrix"])


def test_pin_to_reinstalls_at_the_explicit_revision(tool, monkeypatch):
    seed_lockfile(tracked_record(MATRIX_SHA), tool)
    run = fake_uv_run(tool, MOVED_SHA, MOVED_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "pin", "matrix", "--to", MOVED_SHA])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == MOVED_SHA
    assert record.resolved == MOVED_SHA


def test_unpin_restores_the_tracked_request(tool, monkeypatch, capsys):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    run = fake_uv_run(tool, "main", MATRIX_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "unpin", "matrix"])
    assert "Unpin: medre-adapter-matrix" in capsys.readouterr().out
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.TRACK
    assert record.ref == "main"
    assert record.resolved == MATRIX_SHA
    assert any(
        "medre-adapter-matrix @ git+https://github.com/jeremiah-k/"
        "medre-adapter-matrix.git@main" in argument
        for argument in run.commands[0]
    )


def test_unpin_refuses_a_tracked_source(tool, monkeypatch):
    seed_lockfile(tracked_record(MATRIX_SHA), tool)
    expect_refusal(monkeypatch, ["adapters", "unpin", "matrix"])


def test_unpin_retains_installed_extras(tool, monkeypatch):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    write_receipt(
        Path(tool.prefix),
        MOVED_SHA,
        MOVED_SHA,
    )
    tool.receipt["requirements"][1] = {
        "name": "medre-adapter-matrix",
        "extras": ["e2e"],
        "git": (
            "https://github.com/jeremiah-k/medre-adapter-matrix.git"
            f"?rev={MOVED_SHA}#{MOVED_SHA}"
        ),
    }
    run = fake_uv_run(tool, "main", MATRIX_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "unpin", "matrix"])
    assert any(
        "medre-adapter-matrix[e2e] @ git+" in argument for argument in run.commands[0]
    )


# ---------------------------------------------------------------------------
# Reporting through medre sources show
# ---------------------------------------------------------------------------


@pytest.fixture
def manifest(tmp_path, monkeypatch):
    path = tmp_path / "adapter-compatibility.json"
    path.write_text(
        json.dumps(
            [
                {
                    "transport": "matrix",
                    "repository": "jeremiah-k/medre-adapter-matrix",
                    "ref": MATRIX_SHA,
                    "distribution": MATRIX_DIST,
                }
            ]
        )
    )
    monkeypatch.setattr(il, "locate_compatibility_manifest", lambda: path)
    return path


def test_sources_show_reports_the_reconciled_policy(
    tool, monkeypatch, capsys, manifest
):
    run = fake_uv_run(tool, "main", MOVED_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "install", "matrix"])
    capsys.readouterr()
    main(["sources", "show", "--json"])

    output = capsys.readouterr().out
    # JSON is preceded by the human summary; take the JSON document only.
    report = json.loads(output[output.index("{") :])
    policy = report["install_policy"]
    assert policy["status"] == "recorded"
    row = policy["sources"][MATRIX_DIST]
    assert row["mode"] == "track"
    assert row["ref"] == "main"
    assert row["installed_ref"] == "main"
    assert row["state"] == "current"
    assert row["manifest_match"] == "different"


def test_sources_show_names_a_stale_policy(tool, monkeypatch, capsys, manifest):
    seed_lockfile(pinned_record(MOVED_SHA, MOVED_SHA), tool)
    main(["sources", "show"])
    output = capsys.readouterr().out
    assert "Install policy:" in output
    assert "stale" in output
    assert "the uv receipt and installed metadata are authoritative" in output


def test_sources_show_without_a_policy_prints_nothing(tool, capsys):
    main(["sources", "show"])
    assert "Install policy" not in capsys.readouterr().out


def test_adapters_sources_catalog_output_is_unchanged(tool, capsys):
    main(["adapters", "sources"])
    import yaml

    document = yaml.safe_load(capsys.readouterr().out)
    assert set(document) == {"adapters"}
    assert document["adapters"]["matrix"].startswith("medre-adapter-matrix")


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


def test_no_source_url_credential_reaches_reported_output(
    tool, monkeypatch, tmp_path, capsys, manifest
):
    """A credential-bearing URL in a record or catalog never reaches any report."""
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    il.lockfile_path().parent.mkdir(parents=True, exist_ok=True)
    il.lockfile_path().write_text(
        json.dumps(
            {
                "version": 1,
                "environment": str(Path(tool.prefix)),
                "sources": {
                    MATRIX_DIST: {
                        "mode": "track",
                        "url": "https://user:locksecret@example.com/medre-adapter-matrix.git",
                        "ref": "main",
                        "resolved": MATRIX_SHA,
                        "resolved_at": "2026-12-10T04:12:00Z",
                    }
                },
            }
        )
    )
    catalog = tmp_path / "sources.yaml"
    catalog.write_text(
        "adapters:\n"
        "  matrix: medre-adapter-matrix @ "
        "git+https://user:catalogsecret@example.com/repo.git@main\n"
    )

    main(["adapters", "sources", "--sources", str(catalog)])
    captured = capsys.readouterr()
    catalog_output = captured.out + captured.err
    assert "locksecret" not in catalog_output
    assert "catalogsecret" not in catalog_output
    assert "medre-adapter-matrix" in catalog_output

    main(["sources", "show", "--json"])
    captured = capsys.readouterr()
    show_output = captured.out + captured.err
    assert "locksecret" not in show_output
    assert "catalogsecret" not in show_output

    from medre.runtime.readiness_report import build_readiness_report

    report = json.dumps(build_readiness_report(None))
    assert "locksecret" not in report and "catalogsecret" not in report

    config = tmp_path / "config.yaml"
    config.write_text(FAKE_CONFIG)
    from tests.helpers.cli import _run_cli_both

    stdout, stderr = _run_cli_both("diagnostics", "--config", str(config))
    combined = stdout + stderr
    assert "locksecret" not in combined and "catalogsecret" not in combined


FAKE_CONFIG = """\
runtime:
  name: test-install-sources
storage:
  backend: memory
adapters:
  matrix:
    main:
      enabled: true
      adapter_kind: fake
      homeserver: https://matrix.test
      user_id: '@bot:test'
      access_token: tok
      room_allowlist: ['!room:test']
      encryption_mode: plaintext
"""


def test_update_to_refuses_a_pin_installed_from_another_repository(tool, monkeypatch):
    seed_lockfile(pinned_record(OLD_SHA), tool)
    # A direct installer run moved the adapter to a different repository.
    (Path(tool.prefix) / "uv-receipt.toml").write_text(
        "[tool]\n"
        "requirements = [\n"
        f'    {{ name = "medre", git = "https://example.com/core.git?rev={"a" * 40}#{"b" * 40}" }},\n'
        '    { name = "medre-adapter-matrix", git = '
        f'"https://github.com/elsewhere/matrix.git?rev={"e" * 40}#{"e" * 40}"'
        " },\n"
        "]\n"
    )
    tool.receipt.update(tm.ToolInstallation.from_receipt(tool.prefix).receipt)
    expect_refusal(monkeypatch, ["adapters", "update", "matrix", "--to", MOVED_SHA])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.url == "https://github.com/jeremiah-k/medre-adapter-matrix.git"


def test_pin_retry_keeps_the_tracked_revision(tool, monkeypatch):
    seed_lockfile(tracked_record(OLD_SHA), tool)
    # The first attempt installed the commit but could not publish the pin.
    write_receipt(Path(tool.prefix), MOVED_SHA, MOVED_SHA)
    tool.receipt.update(tm.ToolInstallation.from_receipt(tool.prefix).receipt)
    run = fake_uv_run(tool, MOVED_SHA, MOVED_SHA)
    monkeypatch.setattr(tm.subprocess, "run", run)
    main(["adapters", "pin", "matrix", "--to", MOVED_SHA])
    record = il.load_install_sources(environment=Path(tool.prefix))[MATRIX_DIST]
    assert record.mode == il.PINNED
    assert record.ref == MOVED_SHA
    assert record.tracking_ref == "main"


def test_update_to_refuses_to_refresh_an_unselected_moving_source(tool, monkeypatch):
    seed_lockfile(pinned_record(OLD_SHA), tool)
    write_receipt(Path(tool.prefix), MOVED_SHA, MOVED_SHA)
    receipt = Path(tool.prefix) / "uv-receipt.toml"
    # Core tracks a moving branch, so replaying the request would refresh it.
    receipt.write_text(receipt.read_text().replace(f"?rev={'a' * 40}", "?rev=main"))
    tool.receipt.update(tm.ToolInstallation.from_receipt(tool.prefix).receipt)
    expect_refusal(monkeypatch, ["adapters", "update", "matrix", "--to", MOVED_SHA])


def test_abbreviated_to_keeps_pin_commands_off_the_provider_path(monkeypatch):
    """The pre-scan consumes an option value for every spelling argparse accepts."""
    import importlib

    cli_main = importlib.import_module("medre.cli.main")

    seen: list[bool] = []

    def capture(*, include_adapter_cli=True):
        seen.append(include_adapter_cli)
        raise SystemExit(0)

    monkeypatch.setattr(cli_main, "_build_parser", capture)
    for arguments in (
        ["adapters", "--to", "main", "pin", "matrix"],
        ["adapters", "--t", "main", "pin", "matrix"],
        ["adapters", "--", "pin", "matrix"],
    ):
        with pytest.raises(SystemExit):
            cli_main.main(arguments)
    assert seen == [False, False, False]
