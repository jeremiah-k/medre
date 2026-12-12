# Unreleased changes

Release summaries come from merged PR descriptions and GitHub's generated
release notes. Add a short entry here only when operator actions or a coherent
multi-PR explanation would otherwise be hard to find. See the
[change process](../dev/change-process.md).

- `medre smoke` now stops before the runtime is built when no adapter is
  enabled and reports how to fix it (install a sample-capable adapter and
  generate a new sample, or enable a configured fake adapter) instead of failing
  with a total startup failure. `config sample`, `config check`, and smoke
  runs with enabled adapters are unchanged.
