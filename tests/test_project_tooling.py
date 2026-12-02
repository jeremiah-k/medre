"""Committed quality tools and dependency discovery share one policy."""

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_pinact_only_accepts_diagnostic_exit_codes():
    trunk = yaml.safe_load((ROOT / ".trunk/trunk.yaml").read_text())
    pinact = next(
        item for item in trunk["lint"]["definitions"] if item["name"] == "pinact"
    )
    lint = next(command for command in pinact["commands"] if command["name"] == "lint")
    assert lint["success_codes"] == [0, 1, 2]
    assert lint["output"] == "sarif"
    assert "--no-api" in lint["run"]


def test_renovate_extracts_every_annotated_tool_pin():
    trunk = (ROOT / ".trunk/trunk.yaml").read_text()
    config = json.loads((ROOT / "renovate.json").read_text())
    manager = next(
        item
        for item in config["customManagers"]
        if item["managerFilePatterns"] == [r"/^\.trunk/trunk\.yaml$/"]
    )
    # The committed RE2 pattern uses ECMAScript named groups; translate only
    # the group syntax for this lightweight extraction regression.
    pattern = re.sub(r"\(\?<([a-zA-Z]+)>", r"(?P<\1>", manager["matchStrings"][0])
    annotated = [line for line in trunk.splitlines() if "# renovate:" in line]
    assert annotated
    extracted = []
    for line in annotated:
        match = re.search(pattern, line)
        assert match is not None, line
        extracted.append(match.groupdict())
    data = yaml.safe_load(trunk)
    versions = [
        data["cli"]["version"],
        *(source["ref"].removeprefix("v") for source in data["plugins"]["sources"]),
        *(entry.rsplit("@", 1)[1] for entry in data["lint"]["enabled"] if "@" in entry),
    ]
    assert sorted(item["currentValue"] for item in extracted) == sorted(versions)
    assert len({item["depName"] for item in extracted}) == len(versions)
    cli = next(item for item in extracted if item["depName"] == "trunk-cli")
    assert cli["datasource"] == "custom.trunk-cli"
    registry = config["customDatasources"]["trunk-cli"]["defaultRegistryUrlTemplate"]
    assert registry in (ROOT / ".trunk/trunk").read_text()
    assert config["customDatasources"]["trunk-cli"]["format"] == "yaml"


def test_renovate_tracks_every_pin_in_the_adapter_family():
    manifest_path = ".github/adapter-compatibility.json"
    manifest = (ROOT / manifest_path).read_text()
    entries = json.loads(manifest)
    config = json.loads((ROOT / "renovate.json").read_text())
    managers = {
        item["depNameTemplate"]: item
        for item in config["customManagers"]
        if item.get("datasourceTemplate") == "git-refs"
        and item["managerFilePatterns"] == [r"/^\.github/adapter-compatibility\.json$/"]
    }
    distributions = {entry["distribution"] for entry in entries}
    assert managers.keys() == distributions
    for entry in entries:
        manager = managers[entry["distribution"]]
        assert manager["currentValueTemplate"] == "main"
        assert (
            manager["packageNameTemplate"]
            == f"https://github.com/{entry['repository']}"
        )
        pattern = manager["matchStrings"][0].replace(
            "(?<currentDigest>", "(?P<currentDigest>"
        )
        assert re.findall(pattern, manifest) == [entry["ref"]]
    family = next(
        rule
        for rule in config["packageRules"]
        if rule.get("groupName") == "medre family"
    )
    assert set(family["matchDepNames"]) == distributions
    assert any(
        rule.get("automerge")
        and set(rule.get("matchDepNames", ())) >= distributions
        and "digest" in rule.get("matchUpdateTypes", ())
        for rule in config["packageRules"]
    )
