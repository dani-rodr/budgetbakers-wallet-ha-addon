"""Minimal Gmail IMAP access: read one label, then move processed mail to another label."""

from __future__ import annotations

import email
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime

from src.email_parsers import html_to_text

logger = logging.getLogger(__name__)

GMAIL_IMAP_HOST = "imap.gmail.com"


@dataclass
class FetchedEmail:
    uid: bytes
    message_id: str  # Gmail's stable X-GM-MSGID, falls back to the Message-ID header
    sender: str
    subject: str
    body_text: str
    received_at: datetime


class GmailImapClient:
    def __init__(self, address: str, app_password: str, label: str, processed_label: str) -> None:
        self._address = address
        self._password = app_password.replace(" ", "")
        self.label = label
        self.processed_label = processed_label

    def fetch_and_process(self, handler) -> int:
        """Call handler(email) for each message in the label, oldest first.

        handler returns True when the message is done and should be moved to the
        processed label; False leaves it in place to be retried next poll.
        """
        imap = imaplib.IMAP4_SSL(GMAIL_IMAP_HOST, timeout=60)
        try:
            imap.login(self._address, self._password)
            status, _ = imap.select(_quote(self.label))
            if status != "OK":
                raise RuntimeError(f"Gmail label '{self.label}' not found; create it and a filter that applies it")
            self._ensure_label(imap, self.processed_label)

            status, data = imap.uid("SEARCH", None, "ALL")
            if status != "OK":
                raise RuntimeError(f"IMAP search failed: {data}")
            uids = data[0].split() if data and data[0] else []

            fetched = [item for item in (self._fetch(imap, uid) for uid in uids) if item]
            fetched.sort(key=lambda item: item.received_at)

            done = 0
            for item in fetched:
                if handler(item):
                    status, data = imap.uid("MOVE", item.uid, _quote(self.processed_label))
                    if status != "OK":
                        logger.warning("Could not move message %s to %s: %s", item.message_id, self.processed_label, data)
                    done += 1
            return done
        finally:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001 - best effort on teardown
                pass

    @staticmethod
    def _ensure_label(imap: imaplib.IMAP4_SSL, label: str) -> None:
        status, data = imap.list('""', _quote(label))
        if status == "OK" and data and data[0]:
            return
        status, data = imap.create(_quote(label))
        if status != "OK":
            raise RuntimeError(f"Could not create Gmail label '{label}': {data}")

    def _fetch(self, imap: imaplib.IMAP4_SSL, uid: bytes) -> FetchedEmail | None:
        status, data = imap.uid("FETCH", uid, "(X-GM-MSGID INTERNALDATE BODY.PEEK[])")
        if status != "OK" or not data:
            logger.warning("Could not fetch message uid %s: %s", uid, data)
            return None

        raw = None
        meta = b""
        for part in data:
            if isinstance(part, tuple):
                meta, raw = part[0], part[1]
                break
        if raw is None:
            return None

        message = email.message_from_bytes(raw)
        gm_id = re.search(rb"X-GM-MSGID (\d+)", meta)
        message_id = f"{int(gm_id.group(1)):x}" if gm_id else (message.get("Message-ID") or "").strip("<> ")

        try:
            received_at = parsedate_to_datetime(message.get("Date")).astimezone(timezone.utc)
        except (TypeError, ValueError):
            received_at = datetime.now(timezone.utc)

        return FetchedEmail(
            uid=uid,
            message_id=message_id,
            sender=email.utils.parseaddr(message.get("From", ""))[1].lower(),
            subject=str(make_header(decode_header(message.get("Subject", "")))),
            body_text=_body_text(message),
            received_at=received_at,
        )


def _body_text(message: email.message.Message) -> str:
    plain = None
    markup = None
    for part in message.walk():
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        content_type = part.get_content_type()
        if content_type not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True) or b""
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if content_type == "text/html" and markup is None:
            markup = text
        elif content_type == "text/plain" and plain is None:
            plain = text
    # Prefer HTML: these senders put the full receipt only in the HTML part.
    if markup:
        return html_to_text(markup)
    return plain or ""


def _quote(label: str) -> str:
    return '"' + label.replace("\\", "\\\\").replace('"', '\\"') + '"'
