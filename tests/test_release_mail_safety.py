"""Offline regression coverage for mail durability, authorization and pause gates."""
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from sellbird.agents.handler import BOUNCE_COUNT_KEY
from sellbird.agents.sender import Sender
from sellbird.integrations import gmail, smtp_mail
from sellbird.integrations.mail_provider import InboundMessage
from sellbird.models.campaign import Campaign, EmailStep
from sellbird import consent, leads
from sellbird.csv_safety import safe_cell
from sellbird.gate import find_link_domains
from tests.test_outbox_native import (state, FakeProvider, make_handler, seed_prospect,
                                     seed_campaign, Cfg, Env, _now_iso)  # noqa: F401


def smtp(port=587):
    return smtp_mail.SmtpImapProvider(
        SimpleNamespace(), SimpleNamespace(),
        smtp=smtp_mail.SmtpSettings(host="smtp.example.invalid", port=port,
                                    username="owner@example.invalid", password="synthetic"))


class FakeImap:
    def __init__(self, monkeypatch):
        self.unseen = [b"2", b"1"]
        self.validity = b"123"
        self.events = []
        fake = self

        class Connection:
            def __init__(self, host, port, **kwargs):
                context = kwargs["ssl_context"]
                assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
                assert kwargs["timeout"] == 30

            def login(self, *_):
                pass

            def select(self, folder, readonly):
                fake.events.append(("select", folder, readonly))
                return "OK", [b"2"]

            def response(self, key):
                assert key == "UIDVALIDITY"
                return key, [fake.validity]

            def uid(self, command, *args):
                fake.events.append((command, *args))
                if command == "SEARCH":
                    return "OK", [b" ".join(fake.unseen)]
                if command == "FETCH":
                    uid, query = args
                    assert "BODY.PEEK[]" in query
                    return "OK", [(b"1 (UID " + uid + b" BODY[] {140}",
                                  b"From: jane@acme.com\r\nSubject: Re: hello\r\n\r\nPlease stop emailing me") , b")"]
                if command == "STORE":
                    assert args[1:] == ("+FLAGS.SILENT", r"(\Seen)")
                    for uid in args[0].split(b","):
                        fake.unseen.remove(uid)
                    return "OK", [None]
                raise AssertionError(command)

            def logout(self):
                pass

        monkeypatch.setattr(smtp_mail.imaplib, "IMAP4_SSL", Connection)


@pytest.mark.asyncio
async def test_imap_peek_oldest_first_and_ack_only_after_success(monkeypatch):
    server = FakeImap(monkeypatch)
    provider = smtp()
    first = await provider.get_replies(limit=1)
    assert server.unseen == [b"2", b"1"]
    assert first[0].provider_id.endswith(":123:1")
    assert (await provider.get_replies(limit=1))[0].provider_id == first[0].provider_id
    assert not await provider.acknowledge_read()  # backlog holds sending
    assert server.unseen == [b"2"]
    assert (await provider.get_replies(limit=1))[0].provider_id.endswith(":123:2")
    assert await provider.acknowledge_read()
    assert server.unseen == []


@pytest.mark.asyncio
async def test_imap_uidvalidity_change_cannot_ack_a_different_message(monkeypatch):
    server = FakeImap(monkeypatch)
    provider = smtp()
    await provider.get_replies()
    server.validity = b"124"
    with pytest.raises(smtp_mail.ImapReadError, match="UIDVALIDITY changed"):
        await provider.acknowledge_read()
    assert server.unseen == [b"2", b"1"]
    assert not any(e[0] == "STORE" for e in server.events)


@pytest.mark.asyncio
@pytest.mark.parametrize("port", [25, 465, 587, 2525])
async def test_smtp_tls_required_on_every_port(monkeypatch, port):
    send = AsyncMock()
    monkeypatch.setattr(smtp_mail.aiosmtplib, "send", send)
    assert (await smtp(port).send_email("reader@example.invalid", "Hi", "Test")).ok
    kw = send.await_args.kwargs
    assert kw["start_tls"] == (port != 465)
    assert kw["use_tls"] == (port == 465)
    assert kw["tls_context"].verify_mode == ssl.CERT_REQUIRED
    assert kw["tls_context"].check_hostname


@pytest.mark.asyncio
async def test_transient_handler_failure_never_marks_reply_processed(state, monkeypatch):
    await seed_prospect(state, status="contacted")
    provider = FakeProvider()
    provider.inbound = [InboundMessage("id1", "jane@acme.com", body="Please unsubscribe me")]
    handler = make_handler(state, provider)
    real = handler._process_reply
    monkeypatch.setattr(handler, "_process_reply", AsyncMock(side_effect=RuntimeError("disk busy")))
    assert not await handler._read_inbox(provider, None)
    assert not await state.is_reply_processed("id1")
    monkeypatch.setattr(handler, "_process_reply", real)
    assert await handler._read_inbox(provider, None)
    assert await state.is_reply_processed("id1")
    assert await state.is_suppressed("jane@acme.com") == "opted_out"


@pytest.mark.asyncio
async def test_failed_imap_processing_does_not_acknowledge(state, monkeypatch):
    server = FakeImap(monkeypatch)
    provider = smtp()
    handler = make_handler(state, provider)
    monkeypatch.setattr(handler, "_process_reply", AsyncMock(side_effect=RuntimeError("disk busy")))
    assert not await handler._read_inbox(provider, None)
    assert server.unseen == [b"2", b"1"]
    assert not any(e[0] == "STORE" for e in server.events)


@pytest.mark.asyncio
async def test_alias_optout_stops_followups_and_flags_owner_review(state):
    pid = await seed_prospect(state, status="contacted")
    sent = await state.add_outbox_item(prospect_id=pid, to_email="jane@acme.com",
                                      subject="hello", body="Offer", send_at=_now_iso(),
                                      status="approved")
    await state.update_outbox_item(sent, status="sent", message_id="<sent@acme.invalid>")
    queued = await state.add_outbox_item(prospect_id=pid, to_email="jane@acme.com",
                                        subject="follow up", body="Offer", send_at=_now_iso(),
                                        step=2, status="approved")
    provider = FakeProvider()
    provider.inbound = [InboundMessage("alias1", "assistant@acme.com", body="Please unsubscribe me",
                                       in_reply_to="<sent@acme.invalid>")]
    handler = make_handler(state, provider)
    assert await handler._read_inbox(provider, None)
    assert await state.is_suppressed("assistant@acme.com") == "opted_out"
    assert (await state.get_prospect(pid)).status == "replied"
    assert (await state.get_outbox_item(queued))["status"] == "cancelled"
    [review] = await state.get_leads()
    assert review["status"] == "held" and review["prospect_id"] == pid
    assert provider.sent == []


@pytest.mark.asyncio
async def test_unmatched_optout_is_suppressed_and_retained_for_review(state):
    provider = FakeProvider()
    provider.inbound = [InboundMessage("unknown1", "new@example.invalid", body="Please unsubscribe me")]
    handler = make_handler(state, provider)
    assert await handler._read_inbox(provider, None)
    assert await state.is_suppressed("new@example.invalid") == "opted_out"
    assert (await state.get_leads())[0]["status"] == "held"


@pytest.mark.asyncio
async def test_unmatched_bounce_does_not_pollute_rate(state):
    provider = FakeProvider()
    provider.inbound = [InboundMessage("bounce", "postmaster@other.invalid",
                                       subject="Undeliverable", is_bounce=True)]
    assert await make_handler(state, provider)._read_inbox(provider, None)
    assert not await state.get_setting(BOUNCE_COUNT_KEY)
    assert not await state.get_setting("sending_paused")


class Tokens:
    def __init__(self, scope):
        self.data = {"refresh_token": "synthetic", "scope": scope}

    def load(self):
        return self.data


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [None, "", "https://www.googleapis.com/auth/gmail.modify",
                                   gmail.SCOPE + " https://www.googleapis.com/auth/gmail.modify"])
async def test_gmail_incompatible_saved_grant_never_reaches_google(scope):
    tokens = Tokens(scope)
    provider = gmail.GmailProvider(SimpleNamespace(),
                                  SimpleNamespace(gmail_client_id="i", gmail_client_secret="s"),
                                  tokens=tokens, transport=httpx.MockTransport(
                                      lambda _: pytest.fail("unexpected network request")))
    assert not provider.is_configured()
    assert await provider._token() is None
    assert "Revoke" in provider._token_problem


@pytest.mark.asyncio
async def test_gmail_refresh_rejects_unexpected_scope():
    provider = gmail.GmailProvider(SimpleNamespace(),
                                  SimpleNamespace(gmail_client_id="i", gmail_client_secret="s"),
                                  tokens=Tokens(gmail.SCOPE), transport=httpx.MockTransport(
                                      lambda _: httpx.Response(200, json={
                                          "access_token": "synthetic",
                                          "scope": "https://www.googleapis.com/auth/gmail.modify"})))
    assert await provider._token() is None


@pytest.mark.asyncio
async def test_reply_queue_idempotent_after_ack_failure(state):
    pid = await seed_prospect(state)
    fields = dict(prospect_id=pid, to_email="jane@acme.com", subject="hi", body="test",
                  send_at=_now_iso(), kind="reply", reply_key="inbox:reply1")
    assert await state.add_outbox_item(**fields)
    assert await state.add_outbox_item(**fields) is None
    assert len(await state.get_outbox()) == 1


@pytest.mark.asyncio
async def test_global_pause_stops_new_instantly_deploy(state, monkeypatch):
    cfg = Cfg()
    monkeypatch.setattr(cfg.channels.email, "require_approval", False)
    sender = Sender(brain=None, state=state, config=cfg, env=Env())
    sender.instantly = SimpleNamespace(create_campaign=AsyncMock())
    campaign = Campaign(id="c1", name="test", sequence=[
        EmailStep(step=1, subject="hi", body="Hello.", delay_days=0)])
    await state.set_setting("sending_paused", "owner pause")
    await sender._deploy_campaign(campaign)
    sender.instantly.create_campaign.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["agent", "sellbird"])
async def test_agent_answers_wait_even_with_both_approval_flags_off(state, by):
    from sellbird.config import InboundConfig
    cfg = SimpleNamespace(inbound=InboundConfig(answers_wait_for_approval=False),
                          channels=SimpleNamespace(email=SimpleNamespace(require_approval=False, provider="smtp")))
    lead = await leads.add_lead(state, cfg, email="test@example.invalid", message="Hi")
    result = await leads.queue_answer(state, cfg, lead["lead_id"], body="Hello", by=by)
    assert result["status"] == "pending_review"


def test_explicit_optouts_links_and_extra_formula_prefixes():
    for words in ("Please stop texting me", "Don't contact me again", "No more texts please"):
        assert consent.is_stop(words)
    assert find_link_domains("go to example.support or example.help or example.unfamiliar") == [
        "example.support", "example.help", "example.unfamiliar"]
    assert safe_cell("|foo") == "'|foo"
    assert safe_cell("%foo") == "'%foo"
