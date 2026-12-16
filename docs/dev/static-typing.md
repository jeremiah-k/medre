# Incremental strict typing across MEDRE

MEDRE core and eight adapter source trees — matrix, meshtastic, meshcore,
lxmf, xmpp, chatmail, simplexchat, and bitchat — are covered by the
configured strict-mypy gate. Core and four adapters (meshcore, xmpp,
chatmail, bitchat) analyze clean at their manifest pins; matrix, lxmf,
meshtastic, and simplexchat report errors at their pins (see Status).
Optional SDK import exemptions remain explicit;
this is not a claim that third-party SDK interfaces are fully typed. The
compatibility manifest additionally publishes telegram, discord, and irc
distributions, which the gate does not cover until each declares its own
`[tool.mypy]` section.
Core targets Python 3.11. Each adapter targets its own supported Python
floor (for example, Matrix 3.12 and XMPP 3.13); use the repository's declared
configuration when developing on newer interpreters.

## Source and execution model

Restore core and the eight independent adapter distributions as sibling
repositories. From the MEDRE core checkout run:

```console
uv sync --locked --extra dev
uv run --no-sync python scripts/check_strict_typing.py
uv run --no-sync python scripts/check_strict_typing.py --all
```

The pinned mypy tool ships in the locked `dev` extra; `msgspec` is a core
runtime dependency of every synced environment.

The default check and `--all` analyze the same whole-tree targets and both
return a nonzero status on failure. They check the sibling working trees as
provided; they do not select or verify compatibility manifest revisions.
Use checkouts at the manifest pins when reproducing pin-specific results.
Both run the real
`mypy --strict` checker and analyze imported core symbols for adapters through
`MYPYPATH`, not by replacing MEDRE core with an untyped stub. Each repository
declares its typing semantics in its own `pyproject.toml` under `[tool.mypy]`:
its Python target, strict mode, explicit package bases, silent follow-imports,
and per-module exemptions for exactly that repository's optional transport
SDKs, because those SDKs are not part of the offline typing toolchain. The
checker runs mypy from each repository root so the repository's own
configuration applies. Every named repository must declare `[tool.mypy]`
with strict mode enabled; relying on mypy defaults is not sufficient.
Any other unresolved import — including a
misspelled MEDRE-owned module — fails the gate instead of degrading to `Any`.
Caller-provided `MYPYPATH` entries are kept after the workspace roots, so
external stub paths stay usable without shadowing the trees under check.
Core declares its own `src` root through `mypy_path`, so standalone mypy
commands and CI share the same module identities as the workspace check.
The SDK exemptions must be removed or
replaced with precise typed SDK boundaries before claiming full strict typing.
Do **not** silence local error codes globally, use `Any` to bypass a concrete
known type, or add broad per-module ignores to make this migration look complete.

`--workspace` can point to a different directory containing `medre` and the
adapter repos; the default is the core repository's parent. The gate requires
all eight adapter repositories to be present, and fails if one is
missing rather than claiming incomplete coverage as success.

## Status

The manifest-pinned review snapshot on 2026-12-16 covered 494 source files
in total: core's whole tree (303 files) and the eight covered adapters (191 files — matrix 41, meshtastic 24,
meshcore 21, lxmf 30, xmpp 17, chatmail 16, simplexchat 19, bitchat 23).
Core and four adapters (meshcore, xmpp, chatmail, bitchat) analyze clean
at their manifest pins. lxmf, meshtastic, and simplexchat each report one
strict-typing error at their manifest pins — `native_worker.py:369`
(union-attr), `adapter.py:1280` (assignment), and `codec.py:244`
(arg-type). These diagnostics identify typing gaps; fixes belong in the adapter repositories.
Advance the manifest pins after the fixes merge and rerun the checker before
claiming that the full covered set analyzes clean.
The matrix pin predates session-null fixes already on matrix main: at
the pin, `adapter.py:883`, `:897`, and `:946` carry three union-attr
errors a current matrix checkout does not; advancing the pin picks up the
fixes. The 2026-10-20 baseline recorded 604
diagnostics across the workspace (core 393, Matrix 30, XMPP 30, Chatmail
72, SimpleX 79). `types-PyYAML` in the `dev` extra keeps core's
yaml usage typed, and each repository's `[tool.mypy]` owns its
semantics.

## Next work, in risk order

1. **Pin-carried errors.** lxmf, meshtastic, and simplexchat each carry
   one strict-typing error at their manifest pins; fix each in its
   adapter repository and advance the pin so the covered set analyzes
   clean. Advance the matrix pin to pick up its repository's
   session-null fixes.
2. **Optional SDK typing.** Install pinned runtime dependencies in dedicated
   adapter CI jobs, add precise stubs or SDK-specific protocols for untyped
   APIs, and remove the missing-import exemption when packages/stubs are
   available. Keep adapter discovery SDK-free.
3. **Adapter CI enforcement.** Core's required quality job runs
   `uv run --no-sync mypy --no-incremental src/medre` under its repository
   configuration. Extend mandatory adapter checks to the independent adapter
   workflows; the multi-repository checker remains the local developer gate.
4. **Remaining adapters.** Add the compatibility manifest's telegram,
   discord, and irc distributions to the checker once each declares a
   `[tool.mypy]` section and analyzes clean under strict mode.

This is not a request to change transport runtime behavior merely to appease a
checker. Guard optional lifecycle state honestly, narrow at validation
boundaries, and protect existing native protocol semantics with tests.
