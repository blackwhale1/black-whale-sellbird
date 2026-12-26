"""Generic SMTP + IMAP mailbox provider.

Works with any real mailbox: AgentMail (their IMAP/SMTP relay), Fastmail,
a Google Workspace account with an app password, or self-hosted mail.

.env:
    SMTP_HOST=            IMAP_HOST=
    SMTP_PORT=587         IMAP_PORT=993
    SMTP_USERNAME=        IMAP_USERNAME=   (defaults to SMTP_USERNAME)
    SMTP_PASSWORD=        IMAP_PASSWORD=   (defaults to SMTP_PASSWORD)

Sends as the configured persona (name + email). IMAP polling fetches
UNSEEN inbox messages without marking them read until the Handler confirms processing.
"""

import asyncio
import email
import email.policy
import imaplib
import hashlib
import re
import ssl
import logging
from dataclasses import asdict, dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

import aiosmtplib

from sellbird.integrations.mail_provider import (
    InboundMessage,
    MailIdentity,
    MailProvider,
    SendResult,
    identity_from_config,
    looks_like_bounce,
)
from sellbird.integrations.signature import SignatureError, load_signature, set_body

_AUTO_REPLY_HEADERS = ("Auto-Submitted", "X-Autoreply", "X-Autorespond", "X-Autoresponse",
                       "Precedence")
logger = logging.getLogger("sellbird.smtp")


# Refused or never connected: the server definitely has no copy. Anything else
# (a drop or timeout mid-conversation, an unknown error) might have come after
# DATA was accepted, so the outcome is uncertain.
_DEFINITE_SMTP_ERRORS = (
    aiosmtplib.SMTPConnectError, aiosmtplib.SMTPConnectTimeoutError,
    aiosmtplib.SMTPAuthenticationError, aiosmtplib.SMTPHeloError,
    aiosmtplib.SMTPNotSupported, aiosmtplib.SMTPRecipientsRefused,
    aiosmtplib.SMTPSenderRefused, aiosmtplib.SMTPDataError,
)


class ImapReadError(Exception):
    """The inbox couldn't be read. Raised (not swallowed into "no replies")
    so the Handler holds sending and Today says why: an unread reply can't
    stop its follow-ups."""


def imap_problem(user: str, error: Exception) -> str:
    """A plain reason for a failed IMAP read, with the fix when it's known."""
    text = error.args[0] if getattr(error, "args", None) else error
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = str(text).strip()
    low = text.lower()
    who = f"IMAP login for {user}" if user else "IMAP login"
    if "application-specific password" in low:
        return (f"{who} needs an app password: the mail provider refused the account "
                "password. Create an app password and reconnect this inbox with it.")
    if "authenticationfailed" in low or "invalid credentials" in low:
        return f"{who} was refused (invalid credentials). Reconnect this inbox with a working password."
    return f"Couldn't read the inbox over IMAP: {text[:200]}"


@dataclass
class SmtpSettings:
    """Another inbox's server settings, for a caller that keeps them itself.
    Store the password somewhere safe; only public() is fit for a database."""

    host: str
    username: str
    password: str = field(repr=False)
    port: int = 587
    imap_host: str = ""
    imap_port: int = 993

    def public(self) -> dict:
        data = asdict(self)
        data.pop("password")
        return data


class SmtpImapProvider(MailProvider):
    name = "smtp"
    carries_headers = True

    def __init__(self, config, env, *, identity: MailIdentity | None = None,
                 smtp: SmtpSettings | None = None):
        self.config = config
        self._pending_read: tuple[str, list[bytes]] | None = None
        # Settable: a mailbox transport points it at the inbox it sends from.
        self.identity = identity or identity_from_config(config)
        if smtp is not None:  # another inbox: its own settings, not the .env's
            self.smtp_host, self.smtp_port = smtp.host, int(smtp.port or 587)
            self.smtp_user, self.smtp_pass = smtp.username, smtp.password
            self.imap_host = smtp.imap_host or smtp.host
            self.imap_port = int(smtp.imap_port or 993)
            self.imap_user, self.imap_pass = smtp.username, smtp.password
            return
        self.smtp_host = getattr(env, "smtp_host", "")
        self.smtp_port = int(getattr(env, "smtp_port", 587) or 587)
        self.smtp_user = getattr(env, "smtp_username", "")
        self.smtp_pass = getattr(env, "smtp_password", "")
        self.imap_host = getattr(env, "imap_host", "") or self.smtp_host
        self.imap_port = int(getattr(env, "imap_port", 993) or 993)
        self.imap_user = getattr(env, "imap_username", "") or self.smtp_user
        self.imap_pass = getattr(env, "imap_password", "") or self.smtp_pass

    def is_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_pass)

    async def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        thread_ref: str = "",
        in_reply_to: str = "",
        headers=(),
    ) -> SendResult:
        try:
            sig = load_signature(self.config)
        except SignatureError as e:
            return SendResult(ok=False, error=f"signature: {e}"[:300])
        address = self.identity.address or self.smtp_user
        msg = EmailMessage()
        msg["To"] = to_email
        msg["From"] = formataddr((self.identity.display_name, address))
        msg["Subject"] = subject
        for name, value in headers:
            msg[name] = value
        message_id = make_msgid(domain=address.split("@")[-1])
        msg["Message-ID"] = message_id
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        set_body(msg, body, sig)

        try:
            await aiosmtplib.send(
                msg,
                hostname=self.smtp_host,
                port=self.smtp_port,
                username=self.smtp_user,
                password=self.smtp_pass,
                start_tls=(self.smtp_port != 465),
                use_tls=(self.smtp_port == 465),
                tls_context=ssl.create_default_context(),
                timeout=30,
            )
        except Exception as e:
            logger.error(f"SMTP send failed to {to_email}: {e}")
            return SendResult(ok=False, error=str(e)[:300],
                              uncertain=not isinstance(e, _DEFINITE_SMTP_ERRORS))
        return SendResult(ok=True, message_id=message_id, thread_ref=message_id)

    async def get_replies(self, limit: int = 50) -> list[InboundMessage]:
        loop = asyncio.get_event_loop()
        try:
            return await loop.run_in_executor(None, self._fetch_unseen, limit)
        except ImapReadError:
            raise
        except Exception as e:
            problem = imap_problem(self.imap_user, e)
            logger.error(f"IMAP fetch failed: {problem}")
            raise ImapReadError(problem) from e

    def _connect_imap(self):
        # imaplib's default context is not certificate-verifying.
        return imaplib.IMAP4_SSL(self.imap_host, self.imap_port,
                                ssl_context=ssl.create_default_context(), timeout=30)

    @staticmethod
    def _select_inbox(conn, *, readonly: bool) -> str:
        status, _ = conn.select("INBOX", readonly=readonly)
        if status != "OK":
            raise ImapReadError("Could not select IMAP INBOX.")
        _, values = conn.response("UIDVALIDITY")
        value = values[0] if values else None
        if not isinstance(value, bytes) or not value.isdigit():
            raise ImapReadError("IMAP server did not provide UIDVALIDITY.")
        return value.decode("ascii")

    @staticmethod
    def _unseen(conn) -> list[bytes]:
        status, data = conn.uid("SEARCH", None, "UNSEEN")
        if status != "OK" or not data or not isinstance(data[0], bytes):
            raise ImapReadError("IMAP search for new mail failed.")
        ids = data[0].split()
        if any(not uid.isdigit() for uid in ids):
            raise ImapReadError("IMAP returned an invalid message UID.")
        return sorted(ids, key=int)

    def _fetch_unseen(self, limit: int) -> list[InboundMessage]:
        self._pending_read = None
        out: list[InboundMessage] = []
        conn = self._connect_imap()
        try:
            conn.login(self.imap_user, self.imap_pass)
            validity = self._select_inbox(conn, readonly=True)
            ids = self._unseen(conn)[:max(1, limit)]
            mailbox = hashlib.sha256(
                f"{self.imap_host.lower()}:{self.imap_port}:{self.imap_user}".encode()
            ).hexdigest()
            for uid in ids:
                status, parts = conn.uid("FETCH", uid, "(UID BODY.PEEK[])")
                literals = [part for part in (parts or []) if isinstance(part, tuple)
                            and len(part) == 2 and isinstance(part[0], bytes)
                            and isinstance(part[1], bytes)]
                metadata = b" ".join(part[0] if isinstance(part, tuple) else part
                                     for part in (parts or [])
                                     if isinstance(part, bytes) or
                                     (isinstance(part, tuple) and part and isinstance(part[0], bytes)))
                if (status != "OK" or len(literals) != 1
                        or not re.search(rb"\bUID " + uid + rb"\b", metadata)):
                    raise ImapReadError("An unread IMAP message could not be fetched.")
                parsed = self._parse_rfc822(literals[0][1])
                if parsed is None:
                    raise ImapReadError("An unread IMAP message could not be parsed; review it in your mailbox.")
                # Sequence numbers and Message-ID headers are not reliable
                # identities. Scope the UID to mailbox and UIDVALIDITY.
                parsed.provider_id = f"imap:{mailbox}:{validity}:{uid.decode('ascii')}"
                out.append(parsed)
            self._pending_read = (validity, ids)
        finally:
            try:
                conn.logout()
            except Exception:
                pass
        return out

    async def acknowledge_read(self) -> bool:
        """Mark just the confirmed batch seen. False when unread mail remains."""
        return await asyncio.to_thread(self._acknowledge_read)

    def _acknowledge_read(self) -> bool:
        pending = self._pending_read
        if pending is None:
            return False
        validity, ids = pending
        if not ids:
            self._pending_read = None
            return True
        conn = self._connect_imap()
        try:
            conn.login(self.imap_user, self.imap_pass)
            if self._select_inbox(conn, readonly=False) != validity:
                raise ImapReadError("IMAP UIDVALIDITY changed; retry before acknowledging mail.")
            # Never use sequence numbers: expunge can renumber them.
            status, _ = conn.uid("STORE", b",".join(ids), "+FLAGS.SILENT", r"(\Seen)")
            if status != "OK":
                raise ImapReadError("IMAP could not acknowledge processed mail.")
            remaining = self._unseen(conn)
            self._pending_read = None
            return not remaining
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    @staticmethod
    def _parse_rfc822(raw: bytes) -> InboundMessage | None:
        try:
            msg = email.message_from_bytes(raw, policy=email.policy.default)
        except Exception:
            return None
        from_email = parseaddr(str(msg.get("From", "")))[1].lower()
        if not from_email:
            return None
        subject = str(msg.get("Subject", ""))

        body = ""
        try:
            part = msg.get_body(preferencelist=("plain", "html"))
            if part is not None:
                body = part.get_content()
                if part.get_content_type() == "text/html":
                    import re
                    body = re.sub(r"<[^>]+>", " ", body)
        except Exception:
            pass

        message_id = str(msg.get("Message-ID", "")).strip()
        return InboundMessage(
            provider_id=message_id or f"{from_email}:{subject}",
            from_email=from_email,
            subject=subject,
            body=(body or "")[:5000],
            message_id=message_id,
            in_reply_to=str(msg.get("In-Reply-To", "")).strip(),
            thread_ref=str(msg.get("In-Reply-To", "")).strip(),
            date=str(msg.get("Date", "")),
            is_bounce=looks_like_bounce(from_email, subject),
            # Hosted H7: what tells an automatic reply from a person's.
            headers={name.lower(): str(msg.get(name, "")) for name in _AUTO_REPLY_HEADERS
                     if msg.get(name)},
        )

    async def test_connection(self) -> tuple[bool, str]:
        if not self.is_configured():
            return False, "SMTP_HOST / SMTP_USERNAME / SMTP_PASSWORD missing from .env"
        # SMTP handshake
        try:
            smtp = aiosmtplib.SMTP(
                hostname=self.smtp_host, port=self.smtp_port,
                start_tls=(self.smtp_port != 465),
                use_tls=(self.smtp_port == 465), tls_context=ssl.create_default_context(), timeout=15,
            )
            await smtp.connect()
            await smtp.login(self.smtp_user, self.smtp_pass)
            await smtp.quit()
        except Exception as e:
            return False, f"SMTP login failed: {str(e)[:200]}"
        # IMAP handshake
        loop = asyncio.get_event_loop()

        def _imap_check():
            conn = self._connect_imap()
            try:
                conn.login(self.imap_user, self.imap_pass)
            finally:
                try:
                    conn.logout()
                except Exception:
                    pass

        try:
            await loop.run_in_executor(None, _imap_check)
        except Exception as e:
            return False, f"SMTP OK but IMAP login failed: {str(e)[:200]}"
        return True, f"SMTP + IMAP connected as {self.smtp_user}"
