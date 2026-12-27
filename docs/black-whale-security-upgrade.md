# Security hardening upgrade (development fork)

Package version: `0.5.0+blackwhale.1` (based on upstream 0.5.0).
This is a development candidate, not a published production release. The
original upstream license and attribution remain in effect.

## Before an existing installation upgrades

1. Stop the heartbeat, dashboard and any remote campaigns. Make a private
   backup of your configuration, state database and credentials. Do not put
   them in this public repository, a pull request, or build context.
2. Cold sends require both a configured postal address and a nonempty opt-out
   line. The outbox holds cold sends with a reason until these are supplied.
   Keep approval on. An agent's draft of a first answer to an inbound lead
   always requires human approval.
3. Revoke the previous Gmail OAuth grant in your Google account and authorize
   again. The main mailbox needs `sellbird gmail auth`; reconnect separate
   inboxes using their own inbox connection flow. The app refuses legacy
   `gmail.modify`, unknown or unverifiable saved scope grants, and refresh
   responses with unexpected scopes. The keychain now retains the validated
   Gmail scope. Microsoft OAuth is unchanged.
4. SMTP requires certificate-verified TLS: implicit TLS on port 465; mandatory
   STARTTLS on other ports. IMAP uses verified implicit TLS. A server with an
   invalid certificate or no STARTTLS must be fixed rather than bypassed.
5. IMAP uses mailbox-scoped UIDVALIDITY/UID identifiers, peeks at messages,
   and acknowledges only successfully handled batches. An unread backlog,
   failed fetch or failed acknowledgement holds sending. If replacing an
   existing installation, review previously read or manually unread mail;
   old message-ID dedup records are not UID records. Gmail/Microsoft extra
   inbox dedup is now mailbox-scoped, so old unscoped records may replay.
   An alias opt-out suppresses that sender, stops pending outreach to a
   matching sent-message contact, and creates a held review item in Inbound
   Leads. Confirm the identity before permanently suppressing a different
   address. Unmatched opt-outs are also recorded. No automatic alias reply.
6. Global pause holds local native email, approved SMS, new Instantly
   deployments and Instantly direct replies. It does not recall in-flight
   sends or stop schedules already running on a third-party provider: pause
   those independently and confirm they stopped. Text opt-out requests are
   recorded before inbound SMS acknowledgement. Ambiguous domain-looking
   strings in autopilot content now require review, including some punctuation
   mistakes in ordinary prose.
7. Existing Docker users must migrate state/login to dedicated 0700
   directories as described in [Docker](docker.md). Supply a reviewed
   Python base-image digest plus exact CLI version and reviewed installer
   checksum. Windows credential protection still relies on the directory ACL.

## Native Linux staging

The reviewed lock targets Linux AMD64 with Python 3.12. It can be used natively
as well as in Docker:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --require-hashes --only-binary=:all: -r requirements-linux-py312.lock
python -m pip check
python -m sellbird --help
```

Run from the reviewed source checkout. Use a separate private
`SELLBIRD_HOME`; do not sign in or enable outreach during offline staging.
The standard native install on other platforms still resolves version ranges.
Platform-specific lock generation, signed release provenance, OS/browser/CLI
artifact scanning, an actual Docker build and runtime isolation tests remain
release work. The container image is Claude-only; consult [Codex](codex.md) for
the native Codex provider.

## Release gates

- [ ] Draft PR reviewed and all Linux, macOS and Windows CI jobs green on
  the final head commit, including locked-runtime audit and mocked CLI tests.
- [ ] Native platform chosen; verify its installation and CLI version on a
  credentials-free staging environment. Lock/audit its dependencies.
- [ ] Review remaining parser/identity and retry edge cases, especially
  message side effects outside one database transaction. A retry may repeat
  human-review or conversation records after a partial database-write
  failure, even though native queued reply identities are deduplicated.
- [ ] No privileged external CLA workflow in the fork after merge; preserve
  upstream CLA documentation for upstream contributions.
- [ ] Owner explicitly reviews migration, verified signing/provenance options,
  and release contents before merge/tag. No real mail, OAuth tokens, prospect
  lists or campaigns in test fixtures or CI.
- [ ] Separately approve a live, approval-only pilot after obtaining an
  authorized dedicated mailbox and confirming applicable requirements.

A passing test suite is not proof of production safety. No live mailbox,
external campaign, or real AI account is exercised in these checks.
