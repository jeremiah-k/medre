"""Target delivery service - owns one-target execution.

This module extracts the single-target delivery logic from
:class:`~medre.core.engine.pipeline.runner.PipelineRunner` into a focused
service class.  :class:`TargetDeliveryService` owns:

* Rendering invocation.
* Adapter lookup / invocation.
* Adapter response normalisation.
* Rendering / adapter failure normalisation.
* Primary single-attempt receipt construction.
* Rendering evidence attachment.
* ``adapter_message_id`` extraction.
* Receipt status determination.

It does **not** own outbox creation, capacity acquisition / release, lease
ownership, retry scheduling, replay processing, route planning, relation
enrichment, or delivery lifecycle management.  Retry decisions, dead-letter
progression, attempt context, and retry lineage are delegated to
:class:`~medre.core.engine.pipeline.delivery_lifecycle.DeliveryLifecycleService`.

Relation enrichment ownership
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Per-target relation enrichment (resolving ``target_event_id`` -> target-adapter
native refs) is owned by :class:`~medre.core.engine.pipeline.runner.PipelineRunner`.
The runner enriches the event before calling this service and passes the
enriched event as the ``render_event`` parameter.  This service receives a
pre-enriched render event and does **not** depend on
:class:`~medre.core.planning.relation_enricher.RelationEnricher`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import (
    Any,
    Callable,
    Literal,
    cast,
    get_args,
)

from medre.core.contracts.adapter import (
    AdapterCapabilities,
    AdapterContract,
    AdapterPermanentError,
    AdapterSendError,
)
from medre.core.contracts.delivery import AdapterHandoffResult
from medre.core.engine.pipeline.adapter_health import (
    DEFERRAL_NEXT_ATTEMPT_PUSH_SECONDS,
    AdapterHealthGate,
)
from medre.core.engine.pipeline.delivery_evidence import DeliveryExecutionEvidence
from medre.core.engine.pipeline.delivery_lifecycle import DeliveryLifecycleService
from medre.core.engine.pipeline.radio_delivery import deliver_radio_plan
from medre.core.engine.pipeline.receipt_factory import (
    build_delivery_receipt,
    plan_capability_receipt_fields,
)
from medre.core.events.canonical import (
    CanonicalEvent,
    DeliveryReceipt,
    NativeMessageRef,
)
from medre.core.events.delivery import (
    DeliveryAttemptProvenance,
    DeliverySource,
    normalize_delivery_provenance,
)
from medre.core.observability.correlation import correlation_scope
from medre.core.observability.metrics import Diagnostician
from medre.core.planning.capabilities import resolve_adapter_capabilities
from medre.core.planning.delivery_plan import (
    DeliveryFailureKind,
    DeliveryPlan,
    DeliveryStrategyMethod,
)
from medre.core.planning.relation_binding import (
    MUTATION_RELATION_TYPES,
    mutation_binding_suppression_error,
)
from medre.core.rendering.renderer import CapabilityLevel as _CapLevel
from medre.core.rendering.renderer import RenderingPipeline, RenderingResult
from medre.core.routing.models import Route, RouteTarget
from medre.core.storage.backend import StorageBackend
from medre.core.storage.dispatch_bound import EffectiveDispatchBound

# ---------------------------------------------------------------------------
# Derived constants
# ---------------------------------------------------------------------------

_VALID_CAPABILITY_LEVELS: frozenset[str] = frozenset(get_args(_CapLevel))
# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Delivery strategy method validation
# ---------------------------------------------------------------------------

#: Mapping from raw strategy strings to their :data:`DeliveryStrategyMethod`
#: typed values.  Used by :func:`_validate_strategy_method` to validate and
#: narrow ``DeliveryStrategy.method`` (typed ``str``) to the strict
#: ``DeliveryStrategyMethod`` literal accepted by
#: :meth:`RenderingPipeline.render`.
_VALID_DELIVERY_STRATEGIES: dict[str, DeliveryStrategyMethod] = {
    m: m for m in get_args(DeliveryStrategyMethod)
}


#: Refusal vocabulary for a native start whose final pre-invocation clock
#: observation is at or after the earliest applicable effective deadline.
_DISPATCH_START_DEADLINE_ERROR = "Delivery deadline exceeded before native submission"


def _validate_strategy_method(method: str) -> DeliveryStrategyMethod:
    """Validate *method* against known delivery strategy literals.

    Returns the :data:`DeliveryStrategyMethod`-typed value on success so
    callers can pass it directly to :meth:`RenderingPipeline.render`.

    Raises :class:`ValueError` for unknown strategy strings.
    """
    try:
        return _VALID_DELIVERY_STRATEGIES[method]
    except KeyError:
        raise ValueError(f"Unknown delivery strategy method: {method!r}") from None


def _rendering_result_identity_mismatch(
    result: RenderingResult,
    *,
    event_id: str,
    target_adapter: str,
    target_channel: str | None,
) -> str | None:
    """Return why a renderer result contradicts the requested target, if any.

    Renderer output is adapter-facing data, not delivery authority. Validate
    its declared identity before attaching outbox provenance so direct/
    outbox-less calls receive the same fail-closed protection as durable
    attempts. Empty and absent channels share the persistence identity.
    """
    if not isinstance(result, RenderingResult):
        return f"renderer returned {type(result).__name__}, expected RenderingResult"
    expected_channel = None if target_channel in (None, "") else target_channel
    actual_channel = (
        None if result.target_channel in (None, "") else result.target_channel
    )
    if result.event_id != event_id:
        return f"event_id mismatch: renderer={result.event_id!r} expected={event_id!r}"
    if result.target_adapter != target_adapter:
        return (
            "target_adapter mismatch: "
            f"renderer={result.target_adapter!r} expected={target_adapter!r}"
        )
    if actual_channel != expected_channel:
        return (
            "target_channel mismatch: "
            f"renderer={actual_channel!r} expected={expected_channel!r}"
        )
    return None


# ---------------------------------------------------------------------------
# Metadata serialization helper
# ---------------------------------------------------------------------------


def _normalize_mapping(value: Any) -> Any:
    """Copy immutable contract metadata into JSON-native persistence values.

    Adapter hand-off metadata is deep-frozen at the contract boundary. Storage
    models intentionally use plain ``dict``/``list`` values, so this helper
    recursively converts generic mappings and tuple-like frozen arrays without
    mutating the adapter result.
    """
    if isinstance(value, dict):
        return {k: _normalize_mapping(v) for k, v in value.items()}
    # Generic Mapping subclasses (including FrozenDict) recurse into a plain dict.
    if isinstance(value, Mapping):
        return {k: _normalize_mapping(v) for k, v in value.items()}
    # Lists / tuples: recurse into elements in case they contain nested maps.
    # Tuples are normalised to lists because JSON has no tuple type and
    # msgspec.json.encode serialises both as JSON arrays.
    if isinstance(value, (list, tuple)):
        return [_normalize_mapping(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Delivery errors
# ---------------------------------------------------------------------------


class _AdapterDeliveryError(Exception):
    """Raised with typed delivery-failure evidence.

    A refused native start has no attempted handoff and carries no receipt;
    its outbox outcome is committed by the lifecycle authority. Executed
    attempts carry persisted evidence. ``original`` is retained only for
    exception classification and diagnostics.
    """

    def __init__(
        self,
        adapter_id: str,
        error: str,
        original: Exception | None = None,
        *,
        evidence: DeliveryExecutionEvidence,
    ) -> None:
        self.adapter_id = adapter_id
        self.error = error
        self.original = original
        self.evidence = evidence
        super().__init__(error)

    @property
    def receipt(self) -> DeliveryReceipt | None:
        """Return primary attempt evidence for diagnostics/tests."""
        return self.evidence.primary_receipt

    @property
    def lifecycle_receipt(self) -> DeliveryReceipt | None:
        """Return lifecycle-authority evidence, when one was produced."""
        return self.evidence.authority_receipt

    @property
    def failure_kind(self) -> DeliveryFailureKind | None:
        """Return the typed failure classification carried by evidence."""
        return self.evidence.failure_kind


class _DeliveryDeferred(Exception):
    """Raised when health-aware admission holds a delivery before any attempt.

    A deferral is not a failure: no ``deliver()`` invocation was made, no
    attempt receipt exists, and no attempt was consumed. The durable outbox
    row is released to ``retry_wait`` only when the fenced transition succeeds;
    otherwise the existing reservation is retained for reconciliation.
    Downstream finalization must be a no-op in either case.
    """

    def __init__(self, adapter_id: str, health: str, *, committed: bool) -> None:
        self.adapter_id = adapter_id
        self.health = health
        self.committed = committed
        super().__init__(
            f"Deferred: adapter={adapter_id} health={health}; "
            + (
                "obligation held for redispatch on recovery"
                if committed
                else "no native call; durable deferral not established (inspect retained work)"
            )
        )


class _DispatchStartDeadlineRefused(Exception):
    """The final dispatch-start fence observed the effective bound elapsed.

    Raised synchronously between the clock observation and the adapter
    invocation; the adapter is never called. Carries the observed instant
    and the bound for diagnostics only.
    """

    def __init__(self, observed: datetime, bound: EffectiveDispatchBound) -> None:
        super().__init__(_DISPATCH_START_DEADLINE_ERROR)
        self.observed = observed
        self.bound = bound


async def _dispatch_start_fenced_invoke(
    deliver_fn: Callable[[RenderingResult], Awaitable[AdapterHandoffResult]],
    rendering_result: RenderingResult,
    dispatch_bound: EffectiveDispatchBound | None,
) -> AdapterHandoffResult:
    """Invoke the adapter behind the final synchronous dispatch-start fence.

    MEDRE refuses to initiate a new local native submission when the final
    pre-invocation clock observation is at or after the earliest applicable
    effective deadline carried from storage authority. The clock observation
    and the ``deliver_fn`` invocation below are adjacent synchronous
    statements: no ``await`` may intervene on the proceed path, so awaited
    work cannot cross the deadline between the observation and the call. A
    refusal raises :class:`_DispatchStartDeadlineRefused` without invoking
    the adapter; it records local denial evidence only and never produces a
    native receipt.
    """
    observed = datetime.now(timezone.utc)
    if dispatch_bound is not None and observed >= dispatch_bound.deadline:
        raise _DispatchStartDeadlineRefused(observed, dispatch_bound)
    return await deliver_fn(rendering_result)


class _RendererDeliveryError(Exception):
    """Raised after renderer/planner failure evidence has been persisted."""

    def __init__(
        self,
        adapter_id: str,
        error: str,
        *,
        evidence: DeliveryExecutionEvidence,
    ) -> None:
        self.adapter_id = adapter_id
        self.error = error
        self.evidence = evidence
        super().__init__(error)

    @property
    def receipt(self) -> DeliveryReceipt | None:
        """Return primary evidence for diagnostics/tests."""
        return self.evidence.primary_receipt

    @property
    def failure_kind(self) -> DeliveryFailureKind | None:
        """Return the typed failure classification carried by evidence."""
        return self.evidence.failure_kind


# ---------------------------------------------------------------------------
# Rendering evidence serialisation
# ---------------------------------------------------------------------------


def _serialize_rendering_evidence_for_receipt(
    raw_evidence: object,
) -> str | None:
    """Serialize rendering evidence for attachment to a delivery receipt.

    Accepts:
    - ``str`` - passed through as-is (already serialized).
    - ``dict`` - serialized via ``json.dumps(sort_keys=True)``.
    - Objects with a ``.to_dict()`` method (e.g. :class:`RenderingEvidence`)
      - called and the result serialized.
    - Any other type - returns ``None`` (unsupported).

    Returns ``None`` if serialization fails (e.g. ``to_dict()`` raises),
    so the receipt is persisted without evidence rather than crashing.

    Raises :class:`asyncio.CancelledError` if caught during serialization,
    so task cancellation propagates correctly.
    """
    try:
        if isinstance(raw_evidence, str):
            return raw_evidence
        if isinstance(raw_evidence, dict):
            return json.dumps(raw_evidence, sort_keys=True)
        to_dict = getattr(raw_evidence, "to_dict", None)
        if callable(to_dict):
            return json.dumps(to_dict(), sort_keys=True)
        # Unsupported type - return None without stringifying.
        return None
    except Exception as exc:
        if isinstance(exc, asyncio.CancelledError):
            raise
        # Serialization failed - return None rather than crashing.
        _logger.warning(
            "Failed to serialize rendering evidence of type %s: %s",
            type(raw_evidence).__name__,
            exc,
        )
        return None


# ---------------------------------------------------------------------------
# Target delivery service
# ---------------------------------------------------------------------------


class TargetDeliveryService:
    """Owns single-target delivery execution.

    Coordinates rendering, adapter invocation, receipt creation, and
    native-ref persistence for a single delivery target.  Created and
    called by :class:`~medre.core.engine.pipeline.runner.PipelineRunner`.

    Relation enrichment is performed by the runner *before* calling
    this service.  The caller passes the enriched event as
    ``render_event``; this service does not depend on
    :class:`~medre.core.planning.relation_enricher.RelationEnricher`.

    Lifecycle decisions (retry, dead-letter, attempt context) are
    delegated to
    :class:`~medre.core.engine.pipeline.delivery_lifecycle.DeliveryLifecycleService`.

    Parameters
    ----------
    adapters:
        Mapping of adapter ID to adapter instance.
    rendering_pipeline:
        The rendering pipeline for converting events before delivery.
    storage:
        Storage backend for receipts and native refs.
    diagnostician:
        Failure diagnostic recorder.
    lifecycle:
        The delivery lifecycle service for retry/dead-letter/attempt decisions.
    logger:
        Logger instance.
    native_ref_persisted_fn:
        Optional callback invoked after a successful outbound native-reference
        write.  The pipeline uses it to repair derived conversation membership
        for children that were waiting on that native identity.  Callback
        failure is observational only after transport acceptance and never
        reclassifies the delivery as failed.
    """

    def __init__(
        self,
        *,
        adapters: dict[str, AdapterContract],
        rendering_pipeline: RenderingPipeline,
        storage: StorageBackend,
        diagnostician: Diagnostician,
        lifecycle: DeliveryLifecycleService,
        logger: logging.Logger,
        native_ref_persisted_fn: Callable[[str], Awaitable[None]] | None = None,
        adapter_health_gate: AdapterHealthGate | None = None,
    ) -> None:
        self._adapters = adapters
        self._rendering_pipeline = rendering_pipeline
        self._storage = storage
        self._diagnostician = diagnostician
        self._lifecycle = lifecycle
        self._log = logger
        self._native_ref_persisted_fn = native_ref_persisted_fn
        self._adapter_health_gate = adapter_health_gate

    def set_adapter_health_gate(
        self, adapter_health_gate: AdapterHealthGate | None
    ) -> None:
        """Attach the runtime's shared health admission gate after construction.

        The runtime builds the pipeline before adapters exist, so the health
        gate is injected at the post-adapter startup boundary, mirroring the
        retry worker's availability allow-list activation. The gate carries
        the runtime's health lookup plus the shared deferral-horizon state.
        """
        self._adapter_health_gate = adapter_health_gate

    def _radio_packet_health_probe(
        self, adapter_id: str, *, obligation_id: str | None
    ) -> Callable[[], str | None] | None:
        """Bind the current blocking-health lookup for radio packet-start grants.

        Each packet grant inside a multipart plan re-admits against the same
        gate the pre-plan admission used, so a mid-burst degradation refuses
        new grants through the existing deferral-horizon rules while granted
        and retained progress stays authoritative. ``None`` when no gate is
        wired: the plan executes exactly as before.
        """
        gate = self._adapter_health_gate
        if gate is None:
            return None
        return lambda: gate.blocking_health(adapter_id, obligation_id=obligation_id)

    # -- Public API ---------------------------------------------------------

    async def deliver_execution(
        self,
        event: CanonicalEvent,
        route: Route,
        plan: DeliveryPlan,
        *,
        render_event: CanonicalEvent | None = None,
        previous_receipt: DeliveryReceipt | None = None,
        source: str = "live",
        replay_run_id: str | None = None,
        outbox_id: str | None = None,
        reserved_attempt_number: int | None = None,
        expected_outbox_worker_id: str | None = None,
    ) -> DeliveryExecutionEvidence:
        """Execute one target and return its validated immutable evidence.

        Expected adapter/renderer failures still raise their typed internal
        exceptions, each carrying the same ``DeliveryExecutionEvidence``
        object. Successful, queued, and lifecycle-only outcomes return the
        evidence directly. This is the orchestration-facing API.
        """
        source, replay_run_id = normalize_delivery_provenance(source, replay_run_id)
        receipt_id = f"rcpt-{uuid.uuid4()}"
        target = plan.target
        with correlation_scope(
            trace_id=event.trace_id,
            event_id=event.event_id,
            conversation_id=event.conversation_id,
            route_id=route.id,
            delivery_plan_id=plan.plan_id,
            target_adapter=target.adapter,
            outbox_id=outbox_id,
            receipt_id=receipt_id,
            source=source,
            replay_run_id=replay_run_id,
        ):
            receipt = await self._deliver_to_target_scoped(
                event,
                route,
                plan,
                render_event=render_event,
                previous_receipt=previous_receipt,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
                reserved_attempt_number=reserved_attempt_number,
                expected_outbox_worker_id=expected_outbox_worker_id,
                _receipt_id=receipt_id,
            )
        if receipt.receipt_kind == "lifecycle":
            return DeliveryExecutionEvidence(authority_receipt=receipt)
        return DeliveryExecutionEvidence(attempt_receipt=receipt)

    async def _stale_mutation_target_error(
        self,
        render_event: CanonicalEvent,
        plan: DeliveryPlan,
        outbox_id: str | None,
    ) -> str | None:
        """Return the stable suppression reason for a superseded mutation.

        A mutation delivery is superseded when a newer mutation of the same
        native target message already landed in this destination: another
        event's ``edit`` / ``delete`` relation on the same native target
        whose delivery produced a ``sent`` receipt and whose durable
        obligation was scheduled after *outbox_id* was created.  The
        ordering fact is the sibling's admission position, never its
        receipt clock, so a late-landing older sibling never suppresses a
        newer event's own retry.

        Returns ``None`` when no durable obligation row backs this
        dispatch, when the relation is not a proven (``bound_owned``)
        mutation — the binding gate owns unbound suppression — or when no
        newer sibling landed.  Otherwise returns
        ``mutation_target_superseded:<sibling event id>``.
        """
        if outbox_id is None:
            return None
        for rel in render_event.relations:
            if rel.relation_type not in MUTATION_RELATION_TYPES:
                continue
            fact = rel.target_fact
            if fact is None or fact.status != "bound_owned":
                continue
            native_message_id = fact.native_message_id
            target_adapter = fact.adapter or plan.target.adapter
            if not native_message_id or not target_adapter:
                # Without the exact destination identity the ordering fact
                # is undecidable; the binding gate still owns authorization.
                continue
            sibling_event_id = await self._storage.get_newer_landed_mutation_sibling(
                outbox_id=outbox_id,
                event_id=render_event.event_id,
                target_adapter=target_adapter,
                native_channel_id=fact.native_channel_id,
                native_message_id=native_message_id,
                target_event_id=rel.target_event_id,
            )
            if sibling_event_id is not None:
                return f"mutation_target_superseded:{sibling_event_id}"
        return None

    async def _deliver_to_target_scoped(
        self,
        event: CanonicalEvent,
        route: Route,
        plan: DeliveryPlan,
        *,
        render_event: CanonicalEvent | None = None,
        previous_receipt: DeliveryReceipt | None = None,
        source: DeliverySource = "live",
        replay_run_id: str | None = None,
        outbox_id: str | None = None,
        reserved_attempt_number: int | None = None,
        expected_outbox_worker_id: str | None = None,
        _receipt_id: str | None = None,
    ) -> DeliveryReceipt:
        """Deliver *event* to a single target adapter and record the receipt.

        Steps:

        1. Look up the target adapter from the config.
        2. Render the event via the rendering pipeline.
        3. Call the adapter's ``deliver`` method.
        4. Record a :class:`DeliveryReceipt` in storage with receipt
           lineage (``attempt_number``, ``parent_receipt_id``).
        5. Store a :class:`NativeMessageRef` mapping.
        6. If the delivery fails and a :class:`RetryPolicy` is configured,
           compute the next retry state.  If retries are exhausted, record
           a ``dead_lettered`` receipt.

        Retry is opt-in through the delivery plan. Without a retry policy, a
        failed dispatch is terminal evidence: the failed attempt is paired with
        linked ``dead_lettered`` lifecycle evidence at the same attempt number.
        For retryable failures under a retry policy, a scheduler or manual replay
        re-invokes this method with the ``previous_receipt`` parameter for a later
        dispatch generation.

        Parameters
        ----------
        event:
            The canonical event to deliver.  Used for receipt identity
            (``event_id``) - the original (non-enriched) event.
        route:
            The route that matched the event.
        plan:
            The delivery plan for this target.
        render_event:
            The pre-enriched event to use for rendering.  When ``None``,
            *event* is used directly (no enrichment applied).  The runner
            is responsible for per-target relation enrichment before
            calling this method.
        previous_receipt:
            The receipt from the previous delivery attempt, if this is a
            retry.  ``None`` for the first attempt.
        outbox_id:
            Internal correlation key from the durable outbox item tracking
            this delivery attempt.  Stamped onto the
            :class:`~medre.core.rendering.renderer.RenderingResult` so
            deferred adapters can carry it with local work for exact
            asynchronous feedback correlation. ``None`` when no outbox item was
            created.
        reserved_attempt_number:
            The durable outbox attempt identity for this dispatch. Retry
            workers supply the attempt reserved at dispatch-begin; the
            coordinator supplies the attempt of a directly-created live or
            replay outbox generation. When provided it overrides the
            receipt-lineage attempt number for everything stamped onto this
            dispatch (the rendered result and every receipt it produces) so
            adapter callbacks and receipts carry the exact identity the
            outbox will admit. Receipt lineage (``parent_receipt_id``) is
            still derived from *previous_receipt*. ``None`` is only valid
            when no durable outbox attempt identity exists.

        expected_outbox_worker_id:
            Independently held dispatch worker, forwarded by the coordinator or
            retry owner. Guarded radio packets retain this exact identity at
            every native boundary; they never adopt a worker read back from
            the current database row. None matches only a genuinely unowned row.

        Returns
        -------
        DeliveryReceipt
            The receipt recording the delivery outcome.
        """
        target = plan.target
        adapter_id = target.adapter
        receipt_id = _receipt_id or f"rcpt-{uuid.uuid4()}"

        # Compute attempt number and parent receipt for lineage.  A reserved
        # attempt identity is authoritative over the lineage computation:
        # the outbox reservation is what callback validators compare
        # against, so the dispatch must carry exactly that number.
        attempt_number, parent_receipt_id = self._lifecycle.compute_attempt_context(
            previous_receipt
        )
        if reserved_attempt_number is not None:
            attempt_number = reserved_attempt_number

        adapter = self._adapters.get(adapter_id) if adapter_id else None

        if adapter is None:
            self._log.warning(
                "Target adapter %r not found; event_id=%s",
                adapter_id,
                event.event_id,
            )
            _missing_error = (
                f"Adapter {adapter_id!r} is not registered - "
                f"check if the adapter was configured and built successfully"
            )
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=_missing_error,
                failure_kind=DeliveryFailureKind.ADAPTER_MISSING,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
            )
            raise _AdapterDeliveryError(
                adapter_id or "",
                _missing_error,
                evidence=evidence,
            ) from None

        # Health-aware admission: never hand native work to a target whose
        # current health the runtime already knows is not healthy. A degraded
        # adapter (for example a link in reconnect backoff) would turn every
        # dispatch into an expected transient failure. Instead the delivery
        # is held: deliver() is not invoked, no attempt is consumed, and the
        # durable obligation's next attempt is pushed out by a bounded
        # horizon. Each obligation carries its own horizon keyed by the
        # outbox identity, so later-arriving work in a continuously
        # unhealthy lane starts a fresh horizon instead of inheriting an
        # adapter-wide episode. The runtime notifies the retry worker on the
        # degraded -> healthy transition, which redispatches held
        # obligations. When no health observation exists the delivery
        # proceeds unchanged.
        async def check_health() -> None:
            gate = self._adapter_health_gate
            if gate is None:
                return
            # Episode bookkeeping happens before the blocking decision: a
            # re-arm of an obligation already inside its deferral episode
            # reschedules silently, keeping the one-line-per-episode
            # logging and diagnostics contract.
            episode_held = outbox_id is not None and gate.holds_obligation(
                adapter_id or "", outbox_id
            )
            health = gate.blocking_health(adapter_id or "", obligation_id=outbox_id)
            if health is None:
                return
            committed = False
            if (
                outbox_id is not None
                and expected_outbox_worker_id
                and reserved_attempt_number is not None
            ):
                deferred_until = datetime.now(timezone.utc) + timedelta(
                    seconds=DEFERRAL_NEXT_ATTEMPT_PUSH_SECONDS
                )
                try:
                    committed = await self._lifecycle.defer_unsubmitted_attempt(
                        self._storage,
                        outbox_id,
                        worker_id=expected_outbox_worker_id,
                        attempt_number=reserved_attempt_number,
                        next_attempt_at=deferred_until.isoformat(),
                    )
                except Exception:
                    self._log.exception(
                        "Could not persist health deferral for outbox %s; retaining reservation for reconciliation",
                        outbox_id,
                    )
            if not committed:
                self._log.warning(
                    "Health deferral did not commit for outbox %s; no native call made",
                    outbox_id,
                )
            deferred = _DeliveryDeferred(adapter_id or "", health, committed=committed)
            if not episode_held:
                self._diagnostician.record_deferral(
                    event.event_id, adapter_id or "", str(deferred)
                )
            raise deferred from None

        # Check delivery plan deadline.
        now = datetime.now(tz=timezone.utc)
        if plan.deadline is not None and now >= plan.deadline:
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error="Delivery deadline exceeded",
                failure_kind=DeliveryFailureKind.DEADLINE_EXCEEDED,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
                created_at=now,
            )
            raise _AdapterDeliveryError(
                adapter_id or "",
                "Delivery deadline exceeded",
                evidence=evidence,
            ) from None

        # MEDRE's SQLite authority is consulted before rendering, then again
        # immediately before native submission. No new native operation may
        # start on an expired or missing target dependency. This does not
        # rewrite prior accepted or uncertain native-attempt evidence.
        if outbox_id is not None:
            authorize_content = self._storage.authorize_native_submission
            if (
                not expected_outbox_worker_id
                or reserved_attempt_number is None
                or not await authorize_content(
                    event.event_id,
                    outbox_id,
                    worker_id=expected_outbox_worker_id,
                    attempt_number=reserved_attempt_number,
                )
            ):
                raise _AdapterDeliveryError(
                    adapter_id or "",
                    "content_authority_denied",
                    evidence=DeliveryExecutionEvidence(
                        failure_kind=DeliveryFailureKind.DEADLINE_EXCEEDED,
                        error="content_authority_denied",
                    ),
                ) from None

        # Observe the earliest applicable effective dispatch-start bound from
        # the same storage-authoritative state the native-start authorization
        # above just validated, composed with the plan's own deadline, and
        # carry it through rendering to the adapter invocation site. No later
        # metadata guess replaces it; the final synchronous fence before the
        # native call refuses when the local UTC clock reaches this bound.
        dispatch_bound = await self._observe_dispatch_start_bound(
            event, plan, outbox_id
        )

        await check_health()

        # Render the event into a RenderingResult before adapter delivery.
        # Pass the adapter's platform so renderers can match on platform
        # identity instead of adapter-name heuristics.
        #
        # The caller (PipelineRunner) is responsible for per-target
        # relation enrichment.  When render_event is provided, it
        # carries target-adapter native refs for structured replies /
        # reactions.  When None, the original event is used as-is.
        _render_event = render_event if render_event is not None else event
        target_platform = getattr(adapter, "platform", None)
        if isinstance(target_platform, str):
            platform_param: str | None = target_platform
        else:
            platform_param = None
        # Resolve adapter capabilities to pass text budgets to renderers.
        _caps = self._get_adapter_capabilities(target)
        _max_text_chars = _caps.max_text_chars
        _max_text_bytes = _caps.max_text_bytes

        # Resolve capability level for rendering context from the
        # delivery plan.  The plan carries the capability decision made
        # during Phase 2.5 planning; using it here avoids re-resolving
        # and preserves planning authority.  Defaults to "native" when
        # the plan has no explicit capability_level (e.g. plans
        # constructed outside the normal planning path).
        _plan_cap_level = plan.capability_level
        if _plan_cap_level is None:
            _plan_cap_level = "native"
        if _plan_cap_level not in _VALID_CAPABILITY_LEVELS:
            _invalid_cap_error = (
                f"Unexpected capability_level "
                f"{_plan_cap_level!r} from delivery plan "
                f"(expected one of {sorted(_VALID_CAPABILITY_LEVELS)}) "
                f"for event_kind={event.event_kind!r}"
            )
            self._diagnostician.record_planner_failure(
                event.event_id, _invalid_cap_error
            )
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=_invalid_cap_error,
                failure_kind=DeliveryFailureKind.PLANNER_FAILURE,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
            )
            raise _RendererDeliveryError(
                adapter_id or "",
                _invalid_cap_error,
                evidence=evidence,
            ) from None
        _capability_level = cast(_CapLevel, _plan_cap_level)

        # Honor the delivery plan's strategy: validate and narrow the
        # method string to a typed DeliveryStrategyMethod before passing
        # it to the rendering pipeline.
        _strategy_method = plan.primary_strategy.method

        if _strategy_method == "skip":
            # Defense-in-depth only: the canonical skip path is in
            # _deliver_single_target() Phase 2.75 which runs BEFORE outbox
            # creation, capacity acquisition, and rendering.  This block
            # handles edge cases where deliver_execution() is called
            # directly by an external caller.  A plan-level skip is
            # NOT a renderer failure - it is a suppressed delivery.
            _skip_error = (
                f"delivery_skipped: plan strategy is 'skip' "
                f"(event_kind={event.event_kind})"
            )
            _skip_receipt = build_delivery_receipt(
                receipt_id=receipt_id,
                event_id=event.event_id,
                delivery_plan_id=plan.plan_id,
                target_adapter=adapter_id or "",
                target_channel=target.channel,
                route_id=route.id,
                status="suppressed",
                receipt_kind="lifecycle",
                error=_skip_error,
                failure_kind=DeliveryFailureKind.CAPABILITY_SUPPRESSED.value,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
                **plan_capability_receipt_fields(plan),
                **self._lifecycle.extract_retry_fields(plan),
            )
            await self._storage.append_receipt(_skip_receipt)
            return _skip_receipt

        # Phase 2.75 (dynamic): relation-target binding gate for mutation
        # events.  A ``message.edited`` / ``message.deleted`` event whose
        # destination fact for its edit/delete relation is NOT
        # ``bound_owned`` must not reach the renderer or the adapter: no
        # native mutation is authorized in this destination, and no
        # fallback ordinary message may be substituted.  The fact was
        # computed by the runner-owned per-target enrichment from stored
        # evidence immediately before this call, so replay and retry
        # attempts re-bind at execution time and fail closed identically.
        # The error string carries the stable reason code from the fact
        # (``relation_target_not_bindable:<status>:<reason>``), distinct
        # from the static ``capability_suppressed:`` reasons above.
        _mutation_suppression_error = mutation_binding_suppression_error(_render_event)
        if _mutation_suppression_error is not None:
            self._log.info(
                "relation_target_not_bindable: suppressing mutation delivery: "
                "event_id=%s target_adapter=%s route_id=%s reason=%s",
                event.event_id,
                adapter_id,
                route.id,
                _mutation_suppression_error,
            )
            _gate_receipt = build_delivery_receipt(
                receipt_id=receipt_id,
                event_id=event.event_id,
                delivery_plan_id=plan.plan_id,
                target_adapter=adapter_id or "",
                target_channel=target.channel,
                route_id=route.id,
                status="suppressed",
                receipt_kind="lifecycle",
                error=_mutation_suppression_error,
                failure_kind=DeliveryFailureKind.CAPABILITY_SUPPRESSED.value,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
                **plan_capability_receipt_fields(plan),
                **self._lifecycle.extract_retry_fields(plan),
            )
            await self._storage.append_receipt(_gate_receipt)
            return _gate_receipt

        # Phase 2.75 (ordering): newest-delivered-wins for native mutation
        # targets.  The durable outbox orders retries by due time across
        # events, so a retry of an older ``message.edited`` /
        # ``message.deleted`` event can be claimed after a newer mutation
        # of the SAME native target message already landed — applying it
        # would overwrite the newer delivered state.  For every bound
        # mutation relation, a newer landed sibling proves this delivery's
        # content is older than the target's current state.  Such a
        # delivery is SUPPRESSED with evidence before rendering and
        # adapter dispatch, exactly like the binding gate above: the
        # suppressed lifecycle receipt finalizes the durable obligation as
        # a terminal abandon, and the newest delivered state stands.  The
        # check compares against a durable obligation row, so dispatches
        # without an outbox identity are not ordered here.
        _stale_mutation_error = await self._stale_mutation_target_error(
            _render_event, plan, outbox_id
        )
        if _stale_mutation_error is not None:
            self._log.info(
                "mutation_target_superseded: suppressing stale mutation delivery: "
                "event_id=%s target_adapter=%s route_id=%s reason=%s",
                event.event_id,
                adapter_id,
                route.id,
                _stale_mutation_error,
            )
            _stale_receipt = build_delivery_receipt(
                receipt_id=receipt_id,
                event_id=event.event_id,
                delivery_plan_id=plan.plan_id,
                target_adapter=adapter_id or "",
                target_channel=target.channel,
                route_id=route.id,
                status="suppressed",
                receipt_kind="lifecycle",
                error=_stale_mutation_error,
                failure_kind=DeliveryFailureKind.CAPABILITY_SUPPRESSED.value,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
                **plan_capability_receipt_fields(plan),
                **self._lifecycle.extract_retry_fields(plan),
            )
            await self._storage.append_receipt(_stale_receipt)
            return _stale_receipt

        # Validate the strategy method against the strict
        # DeliveryStrategyMethod literal type accepted by
        # RenderingPipeline.render().  Unknown methods are pipeline
        # configuration errors - the strategy string is invalid before
        # any rendering is attempted.
        try:
            _validated_strategy: DeliveryStrategyMethod = _validate_strategy_method(
                _strategy_method
            )
        except ValueError:
            _invalid_error = (
                f"Invalid delivery strategy method "
                f"{_strategy_method!r}: not a known strategy"
            )
            self._diagnostician.record_planner_failure(event.event_id, _invalid_error)
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=_invalid_error,
                failure_kind=DeliveryFailureKind.PLANNER_FAILURE,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
            )
            raise _RendererDeliveryError(
                adapter_id or "",
                _invalid_error,
                evidence=evidence,
            ) from None

        try:
            rendering_result = await self._rendering_pipeline.render(
                _render_event,
                adapter_id or "",
                target.channel,
                target_platform=platform_param,
                max_text_chars=_max_text_chars,
                max_text_bytes=_max_text_bytes,
                delivery_strategy=_validated_strategy,
                capability_level=_capability_level,
                source_origin_label=route.source.origin_label,
                target_destination=target.destination,
            )
        except Exception as exc:
            rendering_error = f"Rendering failed: {type(exc).__name__}: {exc}"
            self._diagnostician.record_renderer_failure(
                event.event_id, adapter_id or "", rendering_error
            )
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=rendering_error,
                failure_kind=DeliveryFailureKind.RENDERER_FAILURE,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
            )
            raise _RendererDeliveryError(
                adapter_id or "",
                rendering_error,
                evidence=evidence,
            ) from None

        # Freeze the exact attempt identity and dispatch mechanism before
        # adapter hand-off. Deferred adapters carry this immutable envelope
        # through local work and asynchronous feedback; scalar fields remain compatibility
        # mirrors only. Direct/outbox-less calls have no durable attempt to bind.
        # Renderer output is untrusted: a result whose identity contradicts the
        # requested delivery raises envelope validation, which must fail
        # through the same evidence path as a rendering failure.
        try:
            render_identity_mismatch = _rendering_result_identity_mismatch(
                rendering_result,
                event_id=event.event_id,
                target_adapter=adapter_id or "",
                target_channel=target.channel,
            )
            if render_identity_mismatch is not None:
                raise ValueError(render_identity_mismatch)
            attempt_provenance = (
                DeliveryAttemptProvenance(
                    event_id=event.event_id,
                    delivery_plan_id=plan.plan_id,
                    target_adapter=adapter_id or "",
                    target_channel=target.channel,
                    outbox_id=outbox_id,
                    attempt_number=attempt_number,
                    source=source,
                    replay_run_id=replay_run_id,
                )
                if outbox_id is not None
                else None
            )
            rendering_result = replace(
                rendering_result,
                delivery_plan_id=plan.plan_id,
                outbox_id=outbox_id,
                attempt_number=attempt_number,
                attempt_provenance=attempt_provenance,
                before_native_send=None,
            )
        except (TypeError, ValueError) as exc:
            provenance_error = f"Invalid rendering attempt provenance: {exc}"
            self._diagnostician.record_renderer_failure(
                event.event_id, adapter_id or "", provenance_error
            )
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=provenance_error,
                failure_kind=DeliveryFailureKind.RENDERER_FAILURE,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
            )
            raise _RendererDeliveryError(
                adapter_id or "",
                provenance_error,
                evidence=evidence,
            ) from None

        # Guard: adapter must expose a callable deliver() method.
        deliver_fn: Callable[..., Any] | None = getattr(adapter, "deliver", None)
        if deliver_fn is None or not callable(deliver_fn):
            no_deliver_error = "Adapter has no deliver() method"
            self._log.warning(
                "Adapter %r has no deliver() method; event_id=%s",
                adapter_id,
                event.event_id,
            )
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=no_deliver_error,
                failure_kind=DeliveryFailureKind.ADAPTER_PERMANENT,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
            )
            raise _AdapterDeliveryError(
                adapter_id or "",
                no_deliver_error,
                evidence=evidence,
            ) from None

        # Rendering and relation enrichment may cross the plan deadline.
        # Recheck before native handoff; a pre-render deadline check alone
        # cannot authorize a later native operation. The final synchronous
        # dispatch-start fence below is the last gate before the adapter
        # call and compares the carried effective bound, which is the
        # earliest of this plan deadline and the storage-authoritative
        # bounds observed before rendering.
        async def check_dispatch_deadline() -> None:
            submission_time = datetime.now(timezone.utc)
            if plan.deadline is not None and submission_time >= plan.deadline:
                evidence = await self._persist_failure_evidence(
                    event=event,
                    route=route,
                    plan=plan,
                    adapter_id=adapter_id or "",
                    receipt_id=receipt_id,
                    error=_DISPATCH_START_DEADLINE_ERROR,
                    failure_kind=DeliveryFailureKind.DEADLINE_EXCEEDED,
                    attempt_number=attempt_number,
                    parent_receipt_id=parent_receipt_id,
                    source=source,
                    replay_run_id=replay_run_id,
                    outbox_id=outbox_id,
                    created_at=submission_time,
                )
                raise _AdapterDeliveryError(
                    adapter_id or "",
                    _DISPATCH_START_DEADLINE_ERROR,
                    evidence=evidence,
                ) from None

        await check_dispatch_deadline()

        # Deliver the rendered result via adapter.
        delivery_exc: Exception | None = None
        adapter_result: AdapterHandoffResult | None = None
        try:
            predecessor = None
            if (
                source == "retry"
                and outbox_id is not None
                and reserved_attempt_number is not None
            ):
                predecessor = await self._storage.get_latest_radio_attempt(
                    outbox_id, before_attempt=reserved_attempt_number
                )
                if predecessor is not None and (
                    rendering_result.radio_plan is None
                    or rendering_result.radio_plan != predecessor.progress.plan
                ):
                    raise AdapterPermanentError(
                        "retained radio plan differs from retry rendering; native work held"
                    )
            resume_from = None
            if predecessor is not None and any(
                part.state != "unsent" for part in predecessor.progress.parts
            ):
                if plan.retry_policy is None:
                    raise AdapterPermanentError(
                        "radio continuation requires a configured retry policy"
                    )
                resume_from = predecessor
            if outbox_id is not None:
                # Phase 2.8 (native-start ordering): the Phase 2.75 snapshot
                # was read before rendering, and rendering plus the
                # retained-plan lookups above can wait arbitrarily long.
                # Nothing serializes that wait against a newer sibling's
                # landing — deferred hand-off finalization and concurrent
                # adapter lanes commit outside this pipeline task — so the
                # fenced native call re-runs the same storage-authoritative
                # read before starting native work. Applying an older
                # mutation over a sibling that landed inside the window
                # would overwrite newer delivered state; the suppression
                # evidence and terminal-abandon settlement match the
                # Phase 2.75 gate exactly. The read runs before the final
                # authorization below: it can wait on storage for an
                # unbounded time, and a worker lease that expires while it
                # waits must be caught by the authority fence rather than
                # reach the native call on stale authority. The
                # authorization is therefore the last storage-authoritative
                # check before the fenced invocation.
                _native_stale_error = await self._stale_mutation_target_error(
                    _render_event, plan, outbox_id
                )
                if _native_stale_error is not None:
                    self._log.info(
                        "mutation_target_superseded: suppressing stale mutation "
                        "at native start: event_id=%s target_adapter=%s route_id=%s "
                        "reason=%s",
                        event.event_id,
                        adapter_id,
                        route.id,
                        _native_stale_error,
                    )
                    _native_stale_receipt = build_delivery_receipt(
                        receipt_id=receipt_id,
                        event_id=event.event_id,
                        delivery_plan_id=plan.plan_id,
                        target_adapter=adapter_id or "",
                        target_channel=target.channel,
                        route_id=route.id,
                        status="suppressed",
                        receipt_kind="lifecycle",
                        error=_native_stale_error,
                        failure_kind=DeliveryFailureKind.CAPABILITY_SUPPRESSED.value,
                        attempt_number=attempt_number,
                        parent_receipt_id=parent_receipt_id,
                        source=source,
                        replay_run_id=replay_run_id,
                        outbox_id=outbox_id,
                        **plan_capability_receipt_fields(plan),
                        **self._lifecycle.extract_retry_fields(plan),
                    )
                    await self._storage.append_receipt(_native_stale_receipt)
                    return _native_stale_receipt
                if (
                    not expected_outbox_worker_id
                    or reserved_attempt_number is None
                    or not await authorize_content(
                        event.event_id,
                        outbox_id,
                        worker_id=expected_outbox_worker_id,
                        attempt_number=reserved_attempt_number,
                    )
                ):
                    raise _AdapterDeliveryError(
                        adapter_id or "",
                        "content_authority_denied",
                        evidence=DeliveryExecutionEvidence(
                            failure_kind=DeliveryFailureKind.DEADLINE_EXCEEDED,
                            error="content_authority_denied",
                        ),
                    ) from None
            # Authorization and retained-plan lookup can themselves wait, so
            # the final dispatch-start fence is synchronous. For the direct
            # path the clock observation and the adapter invocation are
            # adjacent statements inside _dispatch_start_fenced_invoke with
            # no await on the proceed path. For packetized radio plans the
            # fence rechecks at every packet-start authorization through the
            # existing one-use grant; a later packet refused after the bound
            # preserves the checkpointed handoff facts of the accepted prefix.
            # A direct fence refusal carries local denial evidence without an
            # attempt receipt. Radio failures keep their existing aggregate
            # receipt/checkpoint semantics and never turn accepted work unsent.
            await check_health()
            if rendering_result.radio_plan is not None:
                if getattr(adapter, "supports_radio_multipart", False) is not True:
                    raise AdapterPermanentError(
                        "adapter does not support guarded radio plans"
                    )
                raw_result = await deliver_radio_plan(
                    self._storage,
                    rendering_result,
                    expected_outbox_worker_id,
                    deliver_fn,
                    deadline=(
                        dispatch_bound.deadline if dispatch_bound is not None else None
                    ),
                    resume_from=resume_from,
                    health_probe=self._radio_packet_health_probe(
                        adapter_id or "", obligation_id=outbox_id
                    ),
                )
            else:
                try:
                    raw_result = await _dispatch_start_fenced_invoke(
                        deliver_fn, rendering_result, dispatch_bound
                    )
                except _DispatchStartDeadlineRefused as refused:
                    raise _AdapterDeliveryError(
                        adapter_id or "",
                        _DISPATCH_START_DEADLINE_ERROR,
                        evidence=DeliveryExecutionEvidence(
                            failure_kind=DeliveryFailureKind.DEADLINE_EXCEEDED,
                            error=_DISPATCH_START_DEADLINE_ERROR,
                        ),
                    ) from refused
            if not isinstance(raw_result, AdapterHandoffResult):
                raise AdapterPermanentError(
                    f"adapter {adapter_id!r} violated the delivery contract: "
                    "deliver() must return AdapterHandoffResult on success"
                )
            adapter_result = raw_result
            if (
                adapter_result.disposition == "deferred"
                and rendering_result.attempt_provenance is None
            ):
                raise AdapterPermanentError(
                    f"adapter {adapter_id!r} violated the delivery contract: "
                    "deferred hand-off requires durable attempt provenance"
                )
            status: Literal["sent", "failed", "queued"] = (
                "queued" if adapter_result.disposition == "deferred" else "sent"
            )
            error: str | None = None
            self._log.info(
                "%s: adapter=%s event=%s attempt=%d confirmation=%s",
                (
                    "Delivery queued"
                    if adapter_result.disposition == "deferred"
                    else "Handoff accepted"
                ),
                adapter_id,
                event.event_id,
                attempt_number,
                adapter_result.confirmation_level,
                extra={
                    "event_id": event.event_id,
                    "adapter_id": adapter_id,
                    "plan_id": plan.plan_id,
                    "attempt_number": attempt_number,
                    "handoff": adapter_result.disposition,
                },
            )
        except (_AdapterDeliveryError, _DeliveryDeferred):
            # Core dispatch refusals already carry their exact evidence.
            raise
        except asyncio.CancelledError:
            # CancelledError must propagate directly - never caught and
            # classified as a delivery failure.
            raise
        except Exception as exc:
            status = "failed"
            error = f"{type(exc).__name__}: {exc}"
            delivery_exc = exc
            # Logging discipline: a typed transient adapter failure (for
            # example a degraded link's "session is not connected") is an
            # expected outcome whose retry is already scheduled by the
            # lifecycle authority. It carries exactly one WARN line with the
            # exception message and ids — never a chained traceback. Traceback
            # logging stays reserved for non-transient and unexpected
            # exceptions, which are real bugs needing the full stack.
            if isinstance(exc, AdapterSendError) and exc.transient:
                self._diagnostician.record_adapter_failure(
                    event.event_id,
                    adapter_id or "",
                    f"Transient delivery failure: attempt={attempt_number} error={error}",
                )
            else:
                self._log.exception(
                    "Delivery failed: event_id=%s -> adapter=%s attempt=%d",
                    event.event_id,
                    adapter_id,
                    attempt_number,
                )

        # Normalize the execution result into immutable evidence. Failures
        # persist an attempt receipt and, when terminal, a linked lifecycle
        # receipt at the *same* attempt number. Successful immediate/deferred hand-off
        # produces attempt evidence only.
        _classified_failure_kind: DeliveryFailureKind | None = None
        if status == "failed" and delivery_exc is not None:
            _classified_failure_kind = self._lifecycle.classify_failure(
                delivery_exc,
                adapter_registered=True,
            )

        now_persist = datetime.now(tz=timezone.utc)
        _retry_after_seconds = (
            delivery_exc.retry_after_seconds
            if isinstance(delivery_exc, AdapterSendError)
            else None
        )
        _next_retry_at: datetime | None = self._lifecycle.compute_next_retry_at(
            status,
            _classified_failure_kind,
            plan,
            attempt_number,
            now_persist,
            retry_after_seconds=_retry_after_seconds,
        )

        if status == "failed":
            failure_kind = (
                _classified_failure_kind or DeliveryFailureKind.ADAPTER_TRANSIENT
            )
            evidence = await self._persist_failure_evidence(
                event=event,
                route=route,
                plan=plan,
                adapter_id=adapter_id or "",
                receipt_id=receipt_id,
                error=error or "Adapter delivery failed",
                failure_kind=failure_kind,
                attempt_number=attempt_number,
                parent_receipt_id=parent_receipt_id,
                source=source,
                replay_run_id=replay_run_id,
                outbox_id=outbox_id,
                next_retry_at=_next_retry_at,
                created_at=now_persist,
            )
            raise _AdapterDeliveryError(
                adapter_id or "",
                error or "Adapter delivery failed",
                delivery_exc,
                evidence=evidence,
            ) from None

        # Successful immediate/deferred hand-off remains dispatch-attempt evidence.
        assert adapter_result is not None
        _adapter_message_id = (
            adapter_result.native_message_id if status == "sent" else None
        )
        _confirmation_level = adapter_result.confirmation_level

        _rendering_evidence: str | None = None
        _raw_evidence = getattr(rendering_result, "rendering_evidence", None)
        if _raw_evidence is not None:
            _rendering_evidence = _serialize_rendering_evidence_for_receipt(
                _raw_evidence
            )
            if _rendering_evidence is None:
                self._log.warning(
                    "rendering_evidence is unsupported type %s; "
                    "persisting receipt without evidence",
                    type(_raw_evidence).__name__,
                )

        receipt = build_delivery_receipt(
            receipt_id=receipt_id,
            event_id=event.event_id,
            delivery_plan_id=plan.plan_id,
            target_adapter=adapter_id or "",
            target_channel=target.channel,
            route_id=route.id,
            status=status,
            adapter_message_id=_adapter_message_id,
            created_at=now_persist,
            attempt_number=attempt_number,
            parent_receipt_id=parent_receipt_id,
            source=source,
            replay_run_id=replay_run_id,
            **plan_capability_receipt_fields(plan),
            **self._lifecycle.extract_retry_fields(plan),
            rendering_evidence=_rendering_evidence,
            outbox_id=outbox_id,
            confirmation_level=_confirmation_level,
        )
        await self._storage.append_receipt(receipt)

        # Store native ref mapping (outbound direction) ONLY on success.
        # Use adapter-provided native IDs; never fabricate synthetic IDs.
        if status == "sent" and adapter_result.native_message_id is not None:
            outbound_meta: dict[str, object] = (
                _normalize_mapping(adapter_result.metadata)
                if adapter_result.metadata
                else {}
            )
            native_ref = NativeMessageRef(
                id=f"nref-{uuid.uuid4()}",
                event_id=event.event_id,
                adapter=adapter_id or "",
                native_channel_id=adapter_result.native_channel_id,
                native_message_id=adapter_result.native_message_id,
                native_thread_id=adapter_result.native_thread_id,
                native_relation_id=adapter_result.native_relation_id,
                direction="outbound",
                metadata=outbound_meta,
                created_at=now_persist,
            )
            await self._storage.store_native_ref(native_ref)
            if self._native_ref_persisted_fn is not None:
                try:
                    await self._native_ref_persisted_fn(event.event_id)
                except Exception:
                    # Native delivery and its durable reference are already
                    # committed. Derived conversation repair is recoverable on
                    # startup and must not convert an accepted send into a
                    # transport failure that could be retried and duplicated.
                    self._log.exception(
                        "Conversation projection repair failed after outbound "
                        "native-ref persistence: event_id=%s",
                        event.event_id,
                    )

        return receipt

    async def _observe_dispatch_start_bound(
        self,
        event: CanonicalEvent,
        plan: DeliveryPlan,
        outbox_id: str | None,
    ) -> EffectiveDispatchBound | None:
        """Compose the earliest applicable effective dispatch-start bound.

        The storage observation reads the same authoritative rows the
        native-start authorization checks: the immutable event ceiling, the
        frozen plan deadline riding the row's dispatch snapshot, and the
        adopted target dependency deadline. The plan's own deadline rides
        the composition so a plan shorter than any stored bound still
        fences, and dispatches without an outbox generation fence on the
        plan deadline alone. ``None`` leaves the final synchronous fence
        dormant because no bound is applicable.
        """
        bounds: list[EffectiveDispatchBound] = []
        if plan.deadline is not None:
            bounds.append(
                EffectiveDispatchBound(
                    plan.deadline,
                    "delivery_plan_deadline",
                )
            )
        if outbox_id is not None:
            observed = await self._storage.observe_effective_dispatch_bound(
                event.event_id, outbox_id
            )
            if observed is not None:
                bounds.append(observed)
        if not bounds:
            return None
        return min(bounds, key=lambda bound: bound.deadline)

    async def _persist_failure_evidence(
        self,
        *,
        event: CanonicalEvent,
        route: Route,
        plan: DeliveryPlan,
        adapter_id: str,
        receipt_id: str,
        error: str,
        failure_kind: DeliveryFailureKind,
        attempt_number: int,
        parent_receipt_id: str | None,
        source: DeliverySource,
        replay_run_id: str | None,
        outbox_id: str | None,
        next_retry_at: datetime | None = None,
        created_at: datetime | None = None,
    ) -> DeliveryExecutionEvidence:
        """Persist attempt evidence and, when terminal, linked lifecycle evidence."""
        attempt_receipt = build_delivery_receipt(
            receipt_id=receipt_id,
            event_id=event.event_id,
            delivery_plan_id=plan.plan_id,
            target_adapter=adapter_id,
            target_channel=plan.target.channel,
            route_id=route.id,
            status="failed",
            error=error,
            failure_kind=failure_kind.value,
            next_retry_at=next_retry_at,
            created_at=created_at,
            attempt_number=attempt_number,
            parent_receipt_id=parent_receipt_id,
            source=source,
            replay_run_id=replay_run_id,
            outbox_id=outbox_id,
            **plan_capability_receipt_fields(plan),
            **self._lifecycle.extract_retry_fields(plan),
        )
        await self._storage.append_receipt(attempt_receipt)

        authority_receipt: DeliveryReceipt | None = None
        if self._lifecycle.is_terminal_failure(
            failure_kind,
            next_retry_at=next_retry_at,
        ):
            authority_receipt = self._lifecycle.build_terminal_lifecycle_receipt(
                attempt_receipt,
                status="dead_lettered",
                error=error,
                failure_kind=failure_kind.value,
            )
            # Outbox-backed lifecycle authority is committed atomically with
            # the terminal outbox transition by DeliveryLifecycleService.
            # Outbox-less delivery has no mutable authority pointer, so append
            # the lifecycle evidence here.
            if outbox_id is None:
                await self._storage.append_receipt(authority_receipt)

        return DeliveryExecutionEvidence(
            attempt_receipt=attempt_receipt,
            authority_receipt=authority_receipt,
            failure_kind=failure_kind,
            error=error,
        )

    # -- Internal helpers ---------------------------------------------------

    def _get_adapter_capabilities(self, target: RouteTarget) -> AdapterCapabilities:
        """Retrieve the :class:`AdapterCapabilities` for a target adapter.

        Delegates to :func:`~medre.core.planning.capabilities.resolve_adapter_capabilities`
        with the configured adapter registry.  When the adapter is missing
        from the registry (yields ``None``), falls back to a default
        :class:`AdapterCapabilities` as a conservative internal default
        used only after adapter-missing checks - the pipeline has its own
        adapter-missing check at Phase 2.5.
        """
        caps = resolve_adapter_capabilities(self._adapters, target)
        if caps is None:
            return AdapterCapabilities()
        return caps
