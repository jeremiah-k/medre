"""Shared pytest fixtures for the medre test suite.

Provides temporary SQLite storage, sample canonical events, routing
fixtures, and adapter context helpers used across all test modules.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator

import pytest

# Imported for import-order hermeticity: medre.cli.transports computes
# TRANSPORTS from the adapter registry at import time, so tests that swap
# ADAPTER_REGISTRY with synthetic specs must never be the process's first
# importer. Computing the table here pins it against the real registry for
# every invocation order.
from medre.cli import transports  # noqa: F401
from medre.core.events import (
    CanonicalEvent,
    EventMetadata,
    EventRelation,
    NativeMessageRef,
    NativeRef,
    RadioMetadata,
    RoutingMetadata,
    TransportMetadata,
)
from medre.core.rendering import RenderingPipeline, TextRenderer
from medre.core.routing import Route, Router, RouteSource, RouteTarget
from medre.core.storage.sqlite.storage import SQLiteStorage

# Imported for fixture registration: config-loading tests consume
# `isolated_config_env` directly or activate it with module-level
# ``pytest.mark.usefixtures`` markers.
from tests.helpers.config_env import isolated_config_env  # noqa: F401
from tests.helpers.source_overlay_env import (  # noqa: F401
    home,
    installation,
    installed_commits,
    managed_tool,
)
from tests.helpers.storage_outbox import admit_default_event

# ---------------------------------------------------------------------------
# Event fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_event() -> CanonicalEvent:
    """Basic canonical event fixture."""
    return CanonicalEvent(
        event_id="test-001",
        event_kind="message.created",
        schema_version=1,
        timestamp=datetime.now(timezone.utc),
        source_adapter="fake_transport",
        source_transport_id="node-123",
        source_channel_id="ch-0",
        parent_event_id=None,
        lineage=(),
        relations=(),
        payload={"text": "hello world"},
        metadata=EventMetadata(),
    )


@pytest.fixture
def sample_event_with_relations() -> CanonicalEvent:
    """Canonical event that carries a reply relation."""
    native_ref = NativeRef(
        adapter="fake_presentation",
        native_channel_id="ch-0",
        native_message_id="native-msg-001",
    )
    relation = EventRelation(
        relation_type="reply",
        target_event_id="test-000",
        target_native_ref=native_ref,
        key=None,
        fallback_text="original message",
    )
    return CanonicalEvent(
        event_id="test-002",
        event_kind="message.created",
        schema_version=1,
        timestamp=datetime.now(timezone.utc),
        source_adapter="fake_transport",
        source_transport_id="node-123",
        source_channel_id="ch-0",
        parent_event_id=None,
        lineage=(),
        relations=(relation,),
        payload={"text": "a reply"},
        metadata=EventMetadata(
            transport=TransportMetadata(protocol="test", delivery_confirmed=True),
            routing=RoutingMetadata(matched_routes=("test-route",)),
            radio=RadioMetadata(snr=7.5, rssi=-90.0, frequency=868.0),
        ),
    )


@pytest.fixture
def sample_native_ref() -> NativeRef:
    """A native-space message reference."""
    return NativeRef(
        adapter="fake_transport",
        native_channel_id="ch-0",
        native_message_id="native-msg-42",
    )


@pytest.fixture
def sample_native_message_ref() -> NativeMessageRef:
    """A persisted native-to-canonical mapping."""
    return NativeMessageRef(
        id="nref-001",
        event_id="test-001",
        adapter="fake_transport",
        native_channel_id="ch-0",
        native_message_id="native-msg-42",
        native_thread_id=None,
        native_relation_id=None,
        direction="inbound",
        metadata={},
        created_at=datetime.now(timezone.utc),
    )


# ---------------------------------------------------------------------------
# Storage fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def temp_storage() -> AsyncGenerator[SQLiteStorage, None]:
    """SQLiteStorage backed by a temporary file, cleaned up after test.

    When ``MEDRE_DOCKER_ARTIFACT_RUN_DIR`` is set, the database file is
    placed under that directory (with a unique suffix) and **not** deleted
    after the test so the artifact collector can retrieve it.

    The storage starts empty — tests that count canonical events see
    exactly the rows they create.  Tests that write outbox /
    native-ref rows directly (bypassing runtime admission) and rely on
    the :func:`tests.helpers.storage_outbox.make_outbox_item` default
    event id should request :func:`outbox_temp_storage` instead, which
    pre-admits the sentinel event required by ``PRAGMA foreign_keys=ON``.
    """
    artifact_dir = os.environ.get("MEDRE_DOCKER_ARTIFACT_RUN_DIR")
    if artifact_dir:
        ad = Path(artifact_dir)
        ad.mkdir(parents=True, exist_ok=True)
        import uuid

        db_path = str(ad / f"storage-{uuid.uuid4().hex[:12]}.db")
    else:
        f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db_path = f.name
        f.close()

    storage = SQLiteStorage(db_path=db_path)
    try:
        await storage.initialize()
    except BaseException:
        if not artifact_dir:
            with suppress(FileNotFoundError):
                os.unlink(db_path)
        raise
    try:
        yield storage
    finally:
        await storage.close()
        if not artifact_dir:
            with suppress(FileNotFoundError):
                os.unlink(db_path)


@pytest.fixture
async def outbox_temp_storage() -> AsyncGenerator[SQLiteStorage, None]:
    """:func:`temp_storage` plus a pre-admitted sentinel canonical event.

    Outbox tests that bypass the runtime admission path and write
    directly to ``delivery_outbox`` / ``native_message_refs`` with the
    default event id used by
    :func:`tests.helpers.storage_outbox.make_outbox_item` need the row
    to satisfy ``PRAGMA foreign_keys=ON``.  This fixture pre-admits a
    ``CanonicalEvent`` with that id so the plain factory works without
    each test appending its own event.  The sentinel id is deliberately
    unusual so it cannot collide with real fixture data.
    """
    artifact_dir = os.environ.get("MEDRE_DOCKER_ARTIFACT_RUN_DIR")
    if artifact_dir:
        ad = Path(artifact_dir)
        ad.mkdir(parents=True, exist_ok=True)
        import uuid

        db_path = str(ad / f"outbox-{uuid.uuid4().hex[:12]}.db")
    else:
        f = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        db_path = f.name
        f.close()

    storage = SQLiteStorage(db_path=db_path)
    try:
        await storage.initialize()
    except BaseException:
        if not artifact_dir:
            with suppress(FileNotFoundError):
                os.unlink(db_path)
        raise
    try:
        await admit_default_event(storage)
        yield storage
    finally:
        await storage.close()
        if not artifact_dir:
            with suppress(FileNotFoundError):
                os.unlink(db_path)


# ---------------------------------------------------------------------------
# Routing fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_route() -> Route:
    """Basic route: fake_transport -> fake_presentation."""
    return Route(
        id="test-route",
        source=RouteSource(
            adapter="fake_transport",
            event_kinds=("message.created",),
            channel="ch-0",
        ),
        targets=[RouteTarget(adapter="fake_presentation")],
    )


@pytest.fixture
def router_with_routes(sample_route: Route) -> Router:
    """Router pre-loaded with sample routes."""
    return Router(routes=[sample_route])


# ---------------------------------------------------------------------------
# Adapter context helpers
# ---------------------------------------------------------------------------


class _InboundCollector:
    """Callable that collects published inbound events into a list."""

    def __init__(self) -> None:
        self.events: list[CanonicalEvent] = []

    async def __call__(self, event: CanonicalEvent) -> None:
        self.events.append(event)


@pytest.fixture
def inbound_collector() -> _InboundCollector:
    """Callable that records every event passed to publish_inbound."""
    return _InboundCollector()


@pytest.fixture
def make_adapter_context(inbound_collector: _InboundCollector):
    """Factory that creates an AdapterContext wired to the inbound collector."""

    def _make(adapter_id: str = "test_adapter") -> Any:
        from medre.core.contracts.adapter import AdapterContext

        async def _report_delivery_feedback(_feedback: object) -> None:
            return None

        return AdapterContext(
            adapter_id=adapter_id,
            publish_inbound=inbound_collector,
            logger=logging.getLogger(f"test.{adapter_id}"),
            clock=lambda: datetime.now(timezone.utc),
            shutdown_event=asyncio.Event(),
            report_delivery_feedback=_report_delivery_feedback,
        )

    return _make


# ---------------------------------------------------------------------------
# CLI config fixtures (shared across test_cli_* and test_replay_* modules)
# ---------------------------------------------------------------------------

CONFIG_FAKE_MULTI = """\
runtime:
  name: workflow-test
  shutdown_timeout_seconds: 5
  limits:
    max_inflight_deliveries: 50
    max_inflight_replay_events: 25
    shutdown_drain_timeout_seconds: 3
    delivery_acquire_timeout_seconds: 0.5
logging:
  level: INFO
  format: text
storage:
  backend: memory
adapters:
  matrix:
    fake_matrix:
      enabled: true
      adapter_kind: fake
      homeserver: https://fake.local
      user_id: '@bot:fake.local'
      access_token: fake_tok
      room_allowlist: ['!room:fake.local']
      encryption_mode: plaintext
  meshtastic:
    fake_mesh:
      enabled: true
      adapter_kind: fake
      connection_type: fake
      startup_packet_drain_seconds: 0
      origin_label: TestMesh
routes:
  matrix_to_mesh:
    source_adapters: [fake_matrix]
    dest_adapters: [fake_mesh]
    directionality: source_to_dest
    enabled: true
    source_room: '!room:fake.local'
    dest_channel: '1'
  mesh_to_matrix:
    source_adapters: [fake_mesh]
    dest_adapters: [fake_matrix]
    directionality: source_to_dest
    enabled: false
  bidirectional_bridge:
    source_adapters: [fake_matrix]
    dest_adapters: [fake_mesh]
    directionality: bidirectional
    enabled: true
    policy:
      allowed_event_types: [message]
"""

CONFIG_MINIMAL_MEMORY = """\
runtime:
  name: minimal-workflow
storage:
  backend: memory
"""

CONFIG_SINGLE_ADAPTER = """\
runtime:
  name: single-adapter
storage:
  backend: memory
adapters:
  matrix:
    solo:
      enabled: true
      adapter_kind: fake
      homeserver: https://fake.local
      user_id: '@bot:fake.local'
      access_token: tok_single
      room_allowlist: ['!room:fake.local']
      encryption_mode: plaintext
"""


@pytest.fixture()
def config_fake_multi(tmp_path: Path) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG_FAKE_MULTI)
    return p


@pytest.fixture()
def config_minimal(tmp_path: Path) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG_MINIMAL_MEMORY)
    return p


@pytest.fixture()
def config_single(tmp_path: Path) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG_SINGLE_ADAPTER)
    return p


@pytest.fixture()
def tmp_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set MEDRE_HOME to a temp dir and return it."""
    monkeypatch.setenv("MEDRE_HOME", str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------------------
# Docker artifact fixtures (shared across test_docker_artifact_core.py)
# ---------------------------------------------------------------------------


@pytest.fixture
def tmp_base(tmp_path: Path) -> Path:
    """Provide a temporary base directory for artifact runs."""
    return tmp_path / "bridge-runs"


# ---------------------------------------------------------------------------
# Replay engine fixtures (shared across test_replay_* modules)
# ---------------------------------------------------------------------------


@pytest.fixture
def rendering_pipeline() -> RenderingPipeline:
    """RenderingPipeline with TextRenderer registered."""
    pipeline = RenderingPipeline()
    pipeline.register(TextRenderer(), priority=100)
    return pipeline


def pytest_addoption(parser):
    parser.addoption(
        "--core-only",
        action="store_true",
        help="Run every declared adapter-free test module",
    )

    parser.addoption(
        "--core-shard",
        type=int,
        default=None,
        help="Zero-based core-only shard index (requires --core-shards)",
    )
    parser.addoption(
        "--core-shards",
        type=int,
        default=None,
        help="Total core-only test shards (requires --core-shard)",
    )


def pytest_configure(config):
    from tests.helpers.core_sharding import validate_core_shard

    try:
        validate_core_shard(
            index=config.getoption("--core-shard"),
            count=config.getoption("--core-shards"),
            core_only=config.getoption("--core-only"),
        )
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc


def pytest_collection_modifyitems(config, items):
    index = config.getoption("--core-shard")
    if index is None:
        return
    from tests.helpers.core_sharding import partition_core_tests

    count = config.getoption("--core-shards")
    selected, deselected = partition_core_tests(items, index=index, count=count)
    if not selected:
        raise pytest.UsageError(
            f"Core shard {index + 1}/{count} selected no tests; reduce --core-shards"
        )
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected


def pytest_sessionstart(session):
    if not session.config.getoption("--core-only"):
        return
    from tests.helpers.suite_ownership import undeclared_dependencies

    problems = undeclared_dependencies(Path(__file__).resolve().parents[1])
    if problems:
        raise pytest.UsageError(
            "Undeclared adapter-dependent tests; remove the coupling or declare '# medre-test-tier: compatibility': "
            + repr(problems)
        )


def pytest_ignore_collect(collection_path, config):
    if not config.getoption("--core-only"):
        return None
    from tests.helpers.suite_ownership import is_compatibility

    if is_compatibility(collection_path, Path(__file__).resolve().parents[1]):
        return True
    return None
