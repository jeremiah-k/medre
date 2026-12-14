"""Tests for CLI argument parsing and dispatch."""

from __future__ import annotations

import pytest

from medre.cli import main


class TestCLIParser:
    """Tests for CLI argument parsing and dispatch."""

    def test_routes_validate_requires_subcommand(self) -> None:
        with pytest.raises(SystemExit):
            main(["routes"])

    def test_routes_unknown_subcommand(self) -> None:
        with pytest.raises(SystemExit):
            main(["routes", "nonexistent"])

    def test_routes_validate_has_config_flag(self) -> None:
        with pytest.raises(SystemExit):
            main(["routes", "validate", "--config", "/nonexistent/path.toml"])

    def test_routes_topology_has_config_flag(self) -> None:
        with pytest.raises(SystemExit):
            main(["routes", "topology", "--config", "/nonexistent/path.toml"])

    def test_routes_list_has_config_flag(self) -> None:
        with pytest.raises(SystemExit):
            main(["routes", "list", "--config", "/nonexistent/path.toml"])


def test_matrix_not_toplevel() -> None:
    """'matrix' must not be accepted as a top-level command."""
    with pytest.raises(SystemExit):
        main(["matrix"])


def test_meshtastic_not_toplevel() -> None:
    """'meshtastic' must not be accepted as a top-level command."""
    with pytest.raises(SystemExit):
        main(["meshtastic"])


def test_lxmf_not_toplevel() -> None:
    """'lxmf' must not be accepted as a top-level command."""
    with pytest.raises(SystemExit):
        main(["lxmf"])


def test_auth_not_toplevel() -> None:
    """'auth' must not be accepted as a top-level command (moved to adapter namespace)."""
    with pytest.raises(SystemExit):
        main(["auth"])


def test_adapter_abbrev_rejected_in_auth_login() -> None:
    """--adapter must not be accepted as abbreviation for --adapter-id in auth login."""
    from medre.cli.main import _build_parser

    parser = _build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "adapter",
                "matrix",
                "auth",
                "login",
                "--config",
                "/tmp/x.toml",
                "--adapter",
                "m",
                "--homeserver",
                "https://x.org",
                "--user",
                "@x:x.org",
            ]
        )


# ---------------------------------------------------------------------------
# Global --version flag
# ---------------------------------------------------------------------------


def test_version_flag_prints_same_report_as_version_command(capsys) -> None:
    """``medre --version`` prints the same report as ``medre version``."""
    main(["version"])
    version_report = capsys.readouterr().out

    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    flag_report = capsys.readouterr().out

    assert excinfo.value.code == 0
    assert flag_report == version_report


def test_version_flag_exits_zero_without_subcommand() -> None:
    """``medre --version`` must exit 0 instead of demanding a subcommand."""
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])

    assert excinfo.value.code == 0


# ---------------------------------------------------------------------------
# 'adapters list' alias for the no-action adapter inventory
# ---------------------------------------------------------------------------


def test_bare_adapters_still_prints_inventory(capsys) -> None:
    """``medre adapters`` with no action keeps printing the inventory."""
    main(["adapters"])

    assert "Adapter types:" in capsys.readouterr().out


def test_adapters_list_prints_same_inventory_as_bare_adapters(capsys) -> None:
    """``medre adapters list`` prints the same inventory as bare ``adapters``."""
    main(["adapters"])
    bare = capsys.readouterr().out

    main(["adapters", "list"])
    listed = capsys.readouterr().out

    assert listed == bare


def test_adapters_list_json_matches_bare_adapters_json(capsys) -> None:
    """``medre adapters list --json`` matches ``medre adapters --json``."""
    main(["adapters", "--json"])
    bare = capsys.readouterr().out

    main(["adapters", "list", "--json"])
    listed = capsys.readouterr().out

    assert listed == bare


@pytest.mark.parametrize("action", ["check", "sources", "install", "upgrade"])
def test_adapters_existing_actions_keep_handlers(action, monkeypatch) -> None:
    """check/sources/install/upgrade keep routing to their original handlers."""
    calls: list[str] = []
    monkeypatch.setattr(
        "medre.cli.config_commands._adapters",
        lambda *args, **kwargs: calls.append("inventory"),
    )
    monkeypatch.setattr(
        "medre.cli.config_commands._adapters_check",
        lambda *args, **kwargs: calls.append("check"),
    )
    monkeypatch.setattr(
        "medre.cli.install_commands._manage_installation",
        lambda *args, **kwargs: calls.append("manage"),
    )

    argv = ["adapters", action] + (["matrix"] if action == "install" else [])
    main(argv)

    if action == "check":
        assert calls == ["check"]
    else:
        assert calls == ["manage"]
