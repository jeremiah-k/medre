"""Protect operator-facing smoke instructions from overstating their evidence."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "docs" / "ops"


def test_operator_workflow_smoke_is_persistent_without_config_rewrites():
    guide = (OPS / "operator-workflows.md").read_text(encoding="utf-8")
    assert "--storage-path /tmp/medre-walkthrough.db" in guide
    assert "medre config sample > /tmp/medre-walkthrough.yaml" in guide
    assert "# Edit storage section" not in guide
    assert "inbound codec decoding" in guide.lower()
    assert "--source-adapter INSTANCE_ID" in guide


def test_diagnostics_smoke_examples_share_the_generated_config():
    guide = (OPS / "diagnostics-and-evidence.md").read_text(encoding="utf-8")
    assert "medre config sample > /tmp/medre-smoke.yaml" in guide
    assert "--storage-path /tmp/medre-smoke.db" in guide
    assert "/tmp/medre-sqlite.yaml" not in guide
    assert "inbound codec decoding" in guide.lower()
    assert "does not accept a bridge configuration" in guide


def test_onboarding_distinguishes_sample_from_bidirectional_bridge():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (OPS / "getting-started.md").read_text(encoding="utf-8")
    # The sample must read as a simulated one-way check, not a real bridge;
    # phrasing may vary as long as both properties stay stated.
    assert "one-way" in readme
    assert "simulated adapters" in readme
    assert "one-way forwarding only" in guide
    assert "guided-configuration.md" in guide
    advanced = (OPS / "guided-configuration.md").read_text(encoding="utf-8")
    assert "--source-context" in advanced


def test_readme_installs_demo_adapters_before_first_sample():
    # A sample is generated from installed providers, so a quick path that
    # generates a sample before installing the demo adapters produces an
    # empty configuration and the smoke run cannot start the runtime.
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    install = readme.index("medre adapters install matrix meshtastic")
    sample = readme.index("medre config sample")
    assert install < sample


def test_fake_smoke_spec_states_the_no_adapter_refusal():
    spec = (ROOT / "docs" / "spec" / "adapter-runtime.md").read_text(encoding="utf-8")
    assert "no enabled adapter" in spec
    assert "**MUST** return a failed report before the runtime is built" in spec
