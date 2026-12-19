"""Installed provider fakes accept their route-declared destinations.

The binding probe loads provider-owned fake factories through the adapter
registry, so this module declares compatibility ownership explicitly and
stays out of the adapter-free core tier.
"""

# medre-test-tier: compatibility

from __future__ import annotations

from inspect import signature

import pytest

from medre.adapter_registry import get_adapter_spec
from medre.runtime.builder import _build_fake_adapter


@pytest.mark.parametrize("transport", ["discord", "telegram"])
def test_installed_fake_binds_declared_destinations(transport: str) -> None:
    spec = get_adapter_spec(transport)
    if spec is None or spec.fake_adapter is None:
        pytest.skip(f"{transport} provider is outside this adapter selection")
    factory = spec.fake_adapter.load()
    names = {
        name
        for name, parameter in signature(factory).parameters.items()
        if name.endswith("_allowlist")
        and parameter.kind in (parameter.POSITIONAL_OR_KEYWORD, parameter.KEYWORD_ONLY)
    }
    if not names:
        pytest.skip(f"the installed {transport} fake declares no allowlist parameter")
    adapter = _build_fake_adapter(spec, "destination-probe", ("123",))
    assert tuple(getattr(adapter, name) for name in sorted(names)) == (("123",),)
