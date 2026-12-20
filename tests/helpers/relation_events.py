"""Shared event-building helpers for the relation-enricher test modules.
Extracted from test_relation_enricher.py so that split test modules can
reuse them without cross-module test imports (forbidden by suite policy)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from medre.core.events.canonical import (
    CanonicalEvent,
    EventRelation,
    NativeMessageRef,
    NativeRef,
)
from medre.core.events.metadata import EventMetadata, NativeMetadata


def _ts() -> datetime:
    return datetime.now(timezone.utc)


def make_source_event(
    event_id: str = "src-001",
    event_kind: str = "message.created",
    relations: tuple[EventRelation, ...] = (),
    source_channel_id: str | None = None,
    payload: dict[str, Any] | None = None,
    metadata: EventMetadata | None = None,
    source_adapter: str = "src",
    source_transport_id: str = "node-1",
) -> CanonicalEvent:
    """Build a source-adapter event carrying optional relations."""
    return CanonicalEvent(
        event_id=event_id,
        event_kind=event_kind,
        schema_version=1,
        timestamp=_ts(),
        source_adapter=source_adapter,
        source_transport_id=source_transport_id,
        source_channel_id=source_channel_id,
        parent_event_id=None,
        lineage=(),
        relations=relations,
        payload=payload or {"text": "hello"},
        metadata=metadata or EventMetadata(),
    )


def make_target_event(
    event_id: str = "target-001",
    text: str = "target body",
    source_transport_id: str = "node-t",
    native_data: dict[str, Any] | None = None,
) -> CanonicalEvent:
    """Build a target event, optionally carrying native metadata."""
    meta = EventMetadata()
    if native_data:
        meta = EventMetadata(native=NativeMetadata(data=native_data))
    return CanonicalEvent(
        event_id=event_id,
        event_kind="message.created",
        schema_version=1,
        timestamp=_ts(),
        source_adapter="src",
        source_transport_id=source_transport_id,
        source_channel_id=None,
        parent_event_id=None,
        lineage=(),
        relations=(),
        payload={"body": text, "text": text},
        metadata=meta,
    )


def make_native_ref(
    adapter: str = "mesh-1",
    channel: str | None = "0",
    msg_id: str = "native-msg-001",
    thread_id: str | None = None,
) -> NativeRef:
    """Build a NativeRef pointing at a platform-native message."""
    return NativeRef(
        adapter=adapter,
        native_channel_id=channel,
        native_message_id=msg_id,
        native_thread_id=thread_id,
    )


def make_native_message_ref(
    event_id: str = "target-001",
    adapter: str = "mesh-1",
    channel: str | None = "0",
    msg_id: str = "native-msg-001",
    direction: str = "outbound",
) -> NativeMessageRef:
    """Build the stored NativeMessageRef row for a target event."""
    return NativeMessageRef(
        id=f"nref-{msg_id}",
        event_id=event_id,
        adapter=adapter,
        native_channel_id=channel,
        native_message_id=msg_id,
        native_thread_id=None,
        native_relation_id=None,
        direction=direction,  # type: ignore[arg-type]
        metadata={},
        created_at=_ts(),
    )


def make_relation(
    target_event_id: str | None = "target-001",
    relation_type: str = "reply",
    target_native_ref: NativeRef | None = None,
    fallback_text: str | None = None,
    key: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> EventRelation:
    """Build an EventRelation targeting an event or a native ref."""
    return EventRelation(
        relation_type=relation_type,  # type: ignore[arg-type]
        target_event_id=target_event_id,
        target_native_ref=target_native_ref,
        key=key,
        fallback_text=fallback_text,
        metadata=metadata or {},
    )
