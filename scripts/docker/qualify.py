"""Validate image qualification evidence independently of CLI exit status."""

from __future__ import annotations

import re
from typing import Any


def _name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def validate_installation(
    record: dict[str, Any], manifest: list[dict[str, Any]], version: str
) -> None:
    """The official image must contain the selected provider commits, not only names."""
    if (
        record["core"] != version
        or sorted(record["providers"])
        != sorted(entry["transport"] for entry in manifest)
        or len(record["providers"]) != len(manifest)
    ):
        raise ValueError(
            "Installed core version or provider inventory differs from selection"
        )
    sources = {_name(name): source for name, source in record["direct_sources"].items()}
    for entry in manifest:
        source = sources.get(_name(entry["distribution"]), {})
        vcs = source.get("vcs_info", {})
        if (
            source.get("url")
            not in {
                f"https://github.com/{entry['repository']}",
                f"https://github.com/{entry['repository']}.git",
            }
            or vcs.get("vcs") != "git"
            or vcs.get("commit_id") != entry["ref"]
        ):
            raise ValueError(
                f"Installed provider provenance mismatch: {entry['transport']}"
            )


def validate_sample_inventory(
    inventory: dict[str, Any], manifest: list[dict[str, Any]]
) -> set[str]:
    """Prove the full-image sample exercises one enabled fake per provider."""
    transports = {entry["transport"] for entry in manifest}
    if len(transports) != len(manifest) or set(inventory) != transports:
        raise ValueError("Sample provider inventory differs from selection")
    adapter_ids: set[str] = set()
    for transport, instances in inventory.items():
        if not isinstance(instances, dict) or len(instances) != 1:
            raise ValueError(f"Expected one sample instance for {transport}")
        adapter_id, config = next(iter(instances.items()))
        if (
            adapter_id in adapter_ids
            or not isinstance(config, dict)
            or config.get("enabled") is not True
            or config.get("adapter_kind") != "fake"
        ):
            raise ValueError(f"Invalid enabled fake sample for {transport}")
        adapter_ids.add(adapter_id)
    return adapter_ids


def startup_ready(logs: str, *, adapter_count: int) -> bool:
    """Wait for the selected image's complete, healthy startup banner."""
    expected_banner = f" — startup ({adapter_count} adapter(s))"
    messages = [
        line.split(" [INFO] medre: ", 1)[1]
        for line in logs.splitlines()
        if " [INFO] medre: " in line
    ]
    observed_banner = False
    for message in messages:
        if message.startswith("MEDRE ") and " — startup (" in message:
            observed_banner = message.endswith(expected_banner)
        elif (
            observed_banner and message == "All adapters ready — MEDRE runtime running"
        ):
            return True
    return False


def validate_shutdown(
    state: dict[str, Any], snapshot: dict[str, Any], *, adapter_count: int
) -> None:
    """A zero process exit alone does not prove that the runtime stopped."""
    lifecycle = snapshot["lifecycle"]
    adapters = lifecycle["adapters"]
    if (
        state["ExitCode"] != 0
        or state["OOMKilled"]
        or state["Running"]
        or lifecycle["runtime_state"] != "stopped"
        or len(adapters) != adapter_count
        or any(value != "stopped" for value in adapters.values())
    ):
        raise ValueError("Runtime or adapter shutdown was not clean")
