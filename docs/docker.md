# Running Sellbird with Docker (Linux AMD64)

This hardened Compose configuration requires Docker Engine **28.0 or newer**,
the Compose plugin, and Python 3.12-compatible Linux AMD64 wheels. It uses a
dedicated bridge network and publishes the dashboard only on the host's IPv4
loopback, `127.0.0.1:5555`. Older Docker releases had a localhost publishing
issue. Do not change the mapping to a public address or join other services
to this network. On a remote Linux host, use an SSH tunnel:

```bash
ssh -L 5555:127.0.0.1:5555 your-server
```

The application image is read-only at runtime, drops Linux capabilities, and
prevents privilege escalation. It is not an outbound firewall: Sellbird still
needs approved network access, and other processes on the Docker host or
attached network must be trusted. The dashboard still enforces owner tokens,
Host/Origin checks, and agent restrictions.

## Prepare a private environment

Use a clean checkout of the fork, with only generic defaults. Keep all business
configuration, learned skills, database, exports, and OAuth tokens outside it.
Do not mount your normal HOME or `~/.claude`.

```bash
export SELLBIRD_UID=$(id -u) SELLBIRD_GID=$(id -g)
export SELLBIRD_STATE_DIR="$HOME/.local/share/sellbird-container"
export SELLBIRD_CLAUDE_HOME="$HOME/.local/share/sellbird-claude-login"
install -d -m 700 "$SELLBIRD_STATE_DIR" "$SELLBIRD_CLAUDE_HOME"
```

Do not run as root. Both dedicated directories must belong to the selected
non-root UID/GID, with mode 0700; the image refuses unsafe mount ownership or modes. They survive container recreation and are sensitive:
restrict backups and disk access. This is filesystem isolation, not encryption.

## Review build inputs before building

Python dependencies are pinned with SHA256 hashes in
`requirements-linux-py312.lock`; the build installs only wheels and fails on
a missing/mismatched hash. The initial lock was resolved for Linux AMD64/Python
3.12. Update and review it deliberately:

```bash
uv pip compile --python-version 3.12 --python-platform x86_64-manylinux_2_28 \
  --generate-hashes --no-annotate requirements.txt -o requirements-linux-py312.lock
pip-audit --require-hashes --disable-pip -r requirements-linux-py312.lock
```

The installer for Claude Code is fetched over HTTPS but **must also match
reviewed installer bytes**. Choose a supported exact Claude CLI version and
review the vendor installer or obtain a trusted checksum before setting
`CLAUDE_CODE_VERSION` and `CLAUDE_INSTALLER_SHA256` (lowercase SHA256).
A hash calculated from an unreviewed download alone is not an authenticity
check. There is no fallback to latest or an unchecked installer. Set
`PYTHON_BASE_IMAGE` to an independently verified
`python:3.12-slim-bookworm@sha256:<digest>` reference. The Compose build
requires it and the Dockerfile rejects a mutable tag; the supplied digest is
the operator's responsibility.
System packages and the Chromium browser still need image-level vulnerability
scanning. No Claude login or model call happens at build time. The build
checks the installed version and required CLI isolation flags.

```bash
# Set the reviewed build inputs first; no credentials are build args.
docker compose build
docker compose up -d
docker compose exec sellbird python -m sellbird dashboard --url
```

Open the printed unlock URL privately. Do not share it or record it in public
logs. The normal dashboard log does not contain the owner unlock token.
On first start the app copies missing defaults to the state directory.
Use `docker compose down` to stop it; data is not deleted.

## Authentication and training (after test approval)

The bridge does not forward Gmail or Microsoft desktop OAuth callback ports.
For mailbox authorization, stop the container and use the matching host
installation with `SELLBIRD_HOME="$SELLBIRD_STATE_DIR"`, e.g.
`python -m sellbird gmail auth` or `python -m sellbird microsoft auth`. Use
only a dedicated approved mailbox. Do not copy personal mailbox tokens into
the container. For Claude, use the container's dedicated login home;
sign in intentionally via the vendor CLI, not via a mount of personal history.
The image does not include Codex. Do not enable automation or add a live
mailbox until the staging system has been validated.

Run training commands against the private state, e.g.
`docker compose run --rm sellbird train <product-url>` after credentials and
data sharing have been approved. Do not train real business details in the
checkout. Rebuild the image when source or dependencies change; do not
write code into the state directory.

Existing checkout-based Docker users must stop the old container, back up
their configuration and database, and explicitly migrate only required
state/config/knowledge files into the private directory. Never copy the
checkout, Git history, or personal Claude directory. Keep the old backup
until migration is verified. Changing state paths does not migrate data.

## Validation before production

On a disposable Linux host, inspect the resolved Compose configuration and
container mounts, confirm only 127.0.0.1 is published and a remote client
cannot reach it, verify unauthenticated dashboard requests are denied and
unlock-token output is not in service logs, test config writes and restart
persistence, inspect the image with a current vulnerability scanner, and
test providers using synthetic data. No real sending or browser automation
until separately approved.
