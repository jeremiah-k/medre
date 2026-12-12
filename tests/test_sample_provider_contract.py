"""Samples depend on installed capabilities, without native field inference."""

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from medre import adapter_registry
from medre.adapter_registry import AdapterTypeRegistry
from medre.adapter_spec import AdapterSample, SymbolRef
from medre.config._yaml import parse_yaml_config
from medre.config.loader import load_config
from medre.config.sample import generate_sample_config
from medre.runtime.smoke import run_fake_bridge_smoke
from tests.helpers.adapter_spec import make_adapter_spec


def sample():
    return AdapterSample(
        {"label": "private sensor", "contexts": ["opaque-conversation"]},
        "opaque-conversation",
    )


@dataclass
class SyntheticProviderConfig:
    """Minimal adapter config surface for registry-driven smoke tests.

    Mirrors the contract ``GenericAdapterRuntimeConfig.from_transport_dict``
    relies on: plain fields plus a ``validate`` method.
    """

    adapter_id: str = ""
    label: str = ""
    contexts: list[str] = field(default_factory=list)

    def validate(self) -> "SyntheticProviderConfig":
        return self


def test_core_only_sample_loads_without_unknown_providers(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry(()))
    text = generate_sample_config()
    data = parse_yaml_config(text)
    assert data["adapters"] == data["routes"] == {}
    schema = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "docs/schemas/runtime-config.schema.json"
        ).read_text()
    )
    Draft202012Validator(schema).validate(data)
    assert "Install an adapter" in text
    path = tmp_path / "sample.yaml"
    path.write_text(text)
    load_config(str(path))


def test_arbitrary_provider_owns_sample_fields_and_addresses(monkeypatch):
    spec = replace(
        make_adapter_spec("independent_chat"),
        sample_config=SymbolRef(__name__, "sample"),
    )
    monkeypatch.setattr(
        adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry((spec,))
    )
    data = parse_yaml_config(generate_sample_config())
    assert set(data["adapters"]) == {"independent_chat"}
    assert set(data["adapters"]["independent_chat"]) == {
        "independent_chat_1",
        "independent_chat_2",
    }
    assert data["routes"]["sample_bridge"]["dest_channel"] == "opaque-conversation"
    assert (
        data["adapters"]["independent_chat"]["independent_chat_1"]["label"]
        == "private sensor"
    )


def test_provider_without_fake_is_not_given_a_fake_sample(monkeypatch):
    spec = replace(
        make_adapter_spec("real_only"),
        fake_adapter=None,
        sample_config=SymbolRef(__name__, "sample"),
    )
    monkeypatch.setattr(
        adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry((spec,))
    )
    assert parse_yaml_config(generate_sample_config())["adapters"] == {}


def test_independent_sample_contributors_never_collide_on_instance_ids(monkeypatch):
    specs = tuple(
        replace(make_adapter_spec(name), sample_config=SymbolRef(__name__, "sample"))
        for name in ("first", "second")
    )
    monkeypatch.setattr(
        adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry(specs)
    )
    data = parse_yaml_config(generate_sample_config())
    assert set(data["adapters"]["first"]) == {"first_1"}
    assert set(data["adapters"]["second"]) == {"second_1"}
    assert data["routes"]["sample_bridge"]["source_adapters"] == ["first_1"]


def _sample_capable_registry(monkeypatch, count: int) -> None:
    specs = tuple(
        replace(
            make_adapter_spec(name),
            config=SymbolRef(__name__, "SyntheticProviderConfig"),
            sample_config=SymbolRef(__name__, "sample"),
            fake_adapter=SymbolRef(
                "medre.adapters.fakes.transport", "FakeTransportAdapter"
            ),
        )
        for name in (f"provider_{index}" for index in range(count))
    )
    monkeypatch.setattr(
        adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry(specs)
    )
    # The loader freezes the accepted transport names at import time; the
    # synthetic providers must appear in that snapshot to load a config.
    from medre.config import loader as _loader

    monkeypatch.setattr(
        _loader, "_KNOWN_TRANSPORTS", frozenset(spec.transport for spec in specs)
    )


def test_smoke_docstring_states_the_no_adapter_refusal():
    doc = run_fake_bridge_smoke.__doc__ or ""
    assert "no adapter is enabled" in doc
    assert "failed report" in doc
    assert "before the runtime is built" in doc


async def test_core_only_smoke_refuses_before_runtime_build(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter_registry, "ADAPTER_REGISTRY", AdapterTypeRegistry(()))
    path = tmp_path / "sample.yaml"
    path.write_text(generate_sample_config(), encoding="utf-8")
    storage_path = tmp_path / "smoke.sqlite3"
    report = await run_fake_bridge_smoke(str(path), storage_path=str(storage_path))
    assert report["status"] == "failed"
    assert "No adapter is enabled" in report["fail_reason"]
    assert "contributes a sample" in report["fail_reason"]
    assert "medre adapters install" in report["fail_reason"]
    assert "generate a new sample" in report["fail_reason"]
    assert "Runtime start error" not in report["fail_reason"]
    assert report["command"] == "smoke"
    assert report["evidence_level"] == "fake_bridge"
    assert report["sanitized"] is True
    assert report["preflight"]["adapter_count"] == 0
    assert report["preflight"]["adapter_enabled"] == 0
    assert report["shutdown_status"] is None
    assert report["adapter_lifecycle"] == {}
    assert not storage_path.exists()


async def test_smoke_refuses_when_every_configured_adapter_is_disabled(
    monkeypatch, tmp_path
):
    _sample_capable_registry(monkeypatch, 1)
    text = generate_sample_config()
    assert "enabled: true" in text
    path = tmp_path / "disabled.yaml"
    path.write_text(text.replace("enabled: true", "enabled: false"), encoding="utf-8")
    report = await run_fake_bridge_smoke(str(path))
    assert report["status"] == "failed"
    assert "Every configured adapter is disabled" in report["fail_reason"]
    assert "adapter_kind: fake" in report["fail_reason"]
    assert "run smoke again" in report["fail_reason"]
    assert "Runtime start error" not in report["fail_reason"]
    assert report["preflight"]["adapter_count"] == 2
    assert report["preflight"]["adapter_enabled"] == 0
    assert report["shutdown_status"] is None


async def test_enabling_a_disabled_real_adapter_reports_the_fake_kind_refusal(
    monkeypatch, tmp_path
):
    _sample_capable_registry(monkeypatch, 1)
    text = generate_sample_config()
    # Step one: a disabled configuration passes the fake-kind validation
    # regardless of its declared kind, so smoke reaches the refusal.
    disabled_real = text.replace("enabled: true", "enabled: false").replace(
        "adapter_kind: fake", "adapter_kind: real"
    )
    path = tmp_path / "disabled-real.yaml"
    path.write_text(disabled_real, encoding="utf-8")
    report = await run_fake_bridge_smoke(str(path))
    assert report["status"] == "failed"
    assert "Every configured adapter is disabled" in report["fail_reason"]
    # Step two: enabling that real-kind adapter trips the same validation the
    # refusal advice must describe, so the guidance names the accepted kind.
    path = tmp_path / "enabled-real.yaml"
    path.write_text(
        text.replace("adapter_kind: fake", "adapter_kind: real"), encoding="utf-8"
    )
    report = await run_fake_bridge_smoke(str(path))
    assert report["status"] == "failed"
    assert "Config load error" in report["fail_reason"]
    assert "adapter_kind: fake" in report["fail_reason"]


@pytest.mark.parametrize("count", [1, 2])
async def test_smoke_reaches_runtime_with_sample_capable_providers(
    monkeypatch, tmp_path, count
):
    _sample_capable_registry(monkeypatch, count)
    text = generate_sample_config()
    path = tmp_path / "sample.yaml"
    path.write_text(text, encoding="utf-8")
    instance_count = sum(
        len(group) for group in parse_yaml_config(text)["adapters"].values()
    )
    report = await run_fake_bridge_smoke(str(path))
    assert report["status"] == "passed", report.get("fail_reasons")
    assert report["accounting"]["outbound_delivered"] >= 1
    assert report["shutdown_status"] == "stopped"
    assert report["preflight"]["adapter_count"] == instance_count
    assert report["preflight"]["adapter_enabled"] == instance_count
