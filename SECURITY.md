# Security Policy

## Reporting a vulnerability

Report vulnerabilities privately through GitHub's private vulnerability
reporting: open <https://github.com/jeremiah-k/medre/security/advisories/new>
(Security tab → Report a vulnerability). Do not open a public issue for
anything that describes an exploit, includes credentials, or exposes another
operator's data.

Include what you can of the following:

- MEDRE version (`medre version`) and install source.
- The affected surface: CLI command, adapter, storage, evidence, or docs.
- Reproduction steps or a minimal configuration, with all credentials and
  radio identifiers replaced by placeholders.
- What an attacker could observe or change, and whether content left the
  machine.

The security model, credential handling, and privacy boundaries are specified
in [docs/spec/security-privacy.md](docs/spec/security-privacy.md).

## What to expect

Reports are triaged and the reporter receives an assessment of severity and a
plan. Accepted reports are fixed on the default branch and land in the next
release. The published security advisory records the affected versions, the
fix, and the reporter's credit unless declined. Coordinated disclosure
applies: public discussion waits until the advisory is published or the
reporter and maintainer agree on an earlier date.

## Supported versions

Security fixes land on the default branch and ship in the next release. The
most recent release line receives fixes; earlier release lines are supported
by upgrading.

## Scope

In scope:

- credential or token leakage through logs, diagnostics, reports, or example
  files;
- violations of the content privacy ceiling and retention boundaries;
- storage integrity;
- evidence claims that overstate what was observed;
- unsafe defaults in the deployment surfaces (Docker, Compose, Helm).

Out of scope:

- attacks that require local shell access or control of the host's
  configuration files,
- denial of service against self-hosted deployments, and
- vulnerabilities in third-party chat or radio services themselves.
