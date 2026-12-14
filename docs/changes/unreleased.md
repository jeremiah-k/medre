# Unreleased changes

Release summaries come from merged PR descriptions and GitHub's generated
release notes. Add a short entry here only when operator actions or a coherent
multi-PR explanation would otherwise be hard to find. See the
[change process](../dev/change-process.md).

## Configuration

- `content_ceiling` is enabled by default with the 24-hour window (86400
  seconds): omitted sections bound retained content at admission and keep
  reply-quote previews provisioned. Explicit `enabled: false` opts out and
  custom windows (1..31536000 seconds) remain supported, as does strict
  invalid-config and `MEDRE_CONTENT_CEILING__*` environment validation.
  Ceilings apply to later admissions only — previously admitted events keep
  their existing (possibly absent) ceilings, and deliveries already pending
  before the change keep their prior deadlines. The SDK-free diagnostic
  harnesses (`medre smoke`, `medre session`, failure drills, and the fake
  adapter campaign) inject through the direct pipeline path a ceiling
  refuses, so each compiles an explicit `enabled: false` opt-out for its own
  runtime. Smoke, session and load-based failure drills report
  `content_ceiling: opted-out-for-direct-ingress` when they change the flag.
  The fake adapter campaign writes the opt-out into its generated config;
  live runtimes keep the operator ceiling. Expired content is
  denied and new delivery submissions are bounded by the stored deadline;
  automatic logical purge (`retry.ceiling_sweep`) and deadline retirement
  (`retry.deadline_sweep`) remain separate, default-off policies.
- **Upgrade flag:** a section that previously only declared
  `max_age_seconds` relied on the old disabled default and stayed dormant;
  it now ENABLES that custom window at admission. Add `enabled: false` to
  keep such a section dormant. Conversely, `enabled: true` without a window
  no longer fails validation: it takes the default 86400 seconds.
  `max_age_seconds: null` is valid only with `enabled: false`. If your
  configuration sets a null window without `enabled`, add `enabled: false`
  to opt out or remove `max_age_seconds` to use the 24-hour default.
