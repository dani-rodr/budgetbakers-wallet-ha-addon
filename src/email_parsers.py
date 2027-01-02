"""Turn MariBank and BPI alerts and Grab receipt emails into structured events.

Parsers work on whitespace-collapsed plain text so they tolerate both the raw HTML
bodies seen over IMAP and Gmail's own plain-text rendering.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser

MARIBANK_SENDER = "alerts@maribank.com.ph"
BPI_INSTAPAY_SENDER = "bpiinstapay@bpi.com.ph"
GRAB_SENDER = "no-reply@grab.com"

# Event kinds
CARD_CHARGE = "card_charge"
SHOPEE_PAYMENT = "shopee_payment"
BILL_PAYMENT = "bill_payment"
TRANSFER_OUT = "transfer_out"
TRANSFER_IN = "transfer_in"
TRANSFER_REFUND = "transfer_refund"
CREDIT_REPAYMENT = "credit_repayment"
GRAB_RECEIPT = "grab_receipt"
GRAB_CANCELLED = "grab_cancelled"


@dataclass
class EmailEvent:
    kind: str
    amount: float  # always positive; the importer applies the sign
    currency: str
    occurred_at: datetime  # aware UTC, from the email's Date header
    message_id: str
    counterparty: str | None = None
    card: str | None = None  # "credit" or "debit" for card charges
    reference: str | None = None
    details: dict = field(default_factory=dict)


class _TextExtractor(HTMLParser):
    _BLOCK_TAGS = {"br", "p", "div", "tr", "td", "th", "li", "table", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        elif tag in self._BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(markup)
    extractor.close()
    return "".join(extractor.parts)


def normalize_text(text: str) -> str:
    text = html.unescape(text).replace("\u00a0", " ").replace("|", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_amount(value: str) -> float:
    return float(value.replace(",", "").replace(" ", ""))


_AMOUNT = r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
_CURRENCY_AMOUNT = r"([A-Z]{3}) ?" + _AMOUNT


def parse_email(sender: str, subject: str, body_text: str, occurred_at: datetime, message_id: str) -> EmailEvent | None:
    """Return an event for a supported email, or None when the email is not a transaction."""
    sender = (sender or "").lower()
    subject = normalize_text(subject or "")
    text = normalize_text(body_text or "")

    if MARIBANK_SENDER in sender:
        return _parse_maribank(subject, text, occurred_at, message_id)
    if BPI_INSTAPAY_SENDER in sender:
        return _parse_bpi(subject, text, occurred_at, message_id)
    if GRAB_SENDER in sender:
        return _parse_grab(subject, text, occurred_at, message_id)
    return None


def _search(pattern: str, text: str, flags: int = 0) -> re.Match | None:
    return re.search(pattern, text, flags)


def _parse_maribank(subject: str, text: str, occurred_at: datetime, message_id: str) -> EmailEvent | None:
    subject_lower = subject.lower()

    if subject_lower in ("successful credit card transaction", "successful debit card transaction"):
        match = _search(r"Transaction Amount: " + _CURRENCY_AMOUNT + r" Merchant: (.+?) Please save", text)
        if not match:
            return None
        return EmailEvent(
            kind=CARD_CHARGE,
            amount=parse_amount(match.group(2)),
            currency=match.group(1),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=match.group(3).strip(),
            card="credit" if "credit" in subject_lower else "debit",
        )

    if subject_lower == "successful shopee payment":
        match = _search(r"Paid to: (.+?) Amount: " + _CURRENCY_AMOUNT, text)
        if not match:
            return None
        reference = _search(r"Reference No: (\S+)", text)
        return EmailEvent(
            kind=SHOPEE_PAYMENT,
            amount=parse_amount(match.group(3)),
            currency=match.group(2),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=match.group(1).strip(),
            reference=reference.group(1) if reference else None,
        )

    # MariBank's own subjects are inconsistent ("Successful BiIl Payment to PLDT"), so detect by body.
    if re.match(r"successful bi[il1]l payment", subject_lower) or ("Biller:" in text and "Bill Amount:" in text):
        match = _search(r"Biller: (.+?) Bill Amount: " + _CURRENCY_AMOUNT, text)
        if not match:
            return None
        reference = _search(r"Reference No: (\S+)", text)
        return EmailEvent(
            kind=BILL_PAYMENT,
            amount=parse_amount(match.group(3)),
            currency=match.group(2),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=match.group(1).strip(),
            reference=reference.group(1) if reference else None,
        )

    if subject_lower.startswith("refunded") and "transfer" in subject_lower:
        match = _search(r"Transfer to: (.+?) Transfer amount: " + _CURRENCY_AMOUNT, text)
        if not match:
            return None
        return EmailEvent(
            kind=TRANSFER_REFUND,
            amount=parse_amount(match.group(3)),
            currency=match.group(2),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=match.group(1).strip(),
        )

    if subject_lower.startswith("successful") and subject_lower.endswith("transfer"):
        match = _search(r"Transfer to: (.+?) Transfer amount: " + _CURRENCY_AMOUNT, text)
        if not match:
            return None
        reference = _search(r"Reference No: (\S+)", text)
        channel = "instapay" if "instapay" in subject_lower else "maribank"
        return EmailEvent(
            kind=TRANSFER_OUT,
            amount=parse_amount(match.group(3)),
            currency=match.group(2),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=match.group(1).strip(),
            reference=reference.group(1) if reference else None,
            details={"channel": channel},
        )

    if subject_lower == "maribank transfer notification" and "received a funds transfer" in text:
        match = _search(r"Transfer from: (.+?) Transfer to: .+? Transfer amount: " + _CURRENCY_AMOUNT, text)
        if not match:
            return None
        reference = _search(r"Reference No: (\S+)", text)
        return EmailEvent(
            kind=TRANSFER_IN,
            amount=parse_amount(match.group(3)),
            currency=match.group(2),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=match.group(1).strip(),
            reference=reference.group(1) if reference else None,
        )

    if "credit bill" in subject_lower and "repayment" in subject_lower:
        match = _search(r"amounting to " + _CURRENCY_AMOUNT, text)
        if not match:
            return None
        return EmailEvent(
            kind=CREDIT_REPAYMENT,
            amount=parse_amount(match.group(2)),
            currency=match.group(1),
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty="MariCard Credit",
        )

    return None


def _parse_bpi(subject: str, text: str, occurred_at: datetime, message_id: str) -> EmailEvent | None:
    if subject.lower() != "incoming interbank funds transfer confirmation":
        return None
    match = _search(
        r"Transfer From:? X*(\d{3,}) Transfer To:? X*(\d{3,}) Bank Name:? (.+?) Transfer Amount:? " + _CURRENCY_AMOUNT, text
    )
    if not match:
        return None
    reference = _search(r"Reference Number:? (\S+)", text)
    return EmailEvent(
        kind=TRANSFER_IN,
        amount=parse_amount(match.group(5)),
        currency=match.group(4),
        occurred_at=occurred_at,
        message_id=message_id,
        counterparty=f"{match.group(3).strip()} - {match.group(1)[-4:]}",  # same shape as MariBank's alerts
        reference=reference.group(1) if reference else None,
        details={"to_last4": match.group(2)[-4:]},
    )


_GRAB_TOTAL = r"₱ ?" + _AMOUNT


def _parse_grab(subject: str, text: str, occurred_at: datetime, message_id: str) -> EmailEvent | None:
    subject_lower = subject.lower()

    if "cancelled" in subject_lower:
        booking = _search(r"Booking ID: (A-[A-Z0-9]+)", text)
        total = _search(r"Total " + _AMOUNT, text)
        merchant = _search(r"Merchant (.+?) Status", text)
        charged = "not charged" not in text.lower() and "won't be charged" not in text.lower()
        return EmailEvent(
            kind=GRAB_CANCELLED,
            amount=parse_amount(total.group(1)) if total else 0.0,
            currency="PHP",
            occurred_at=occurred_at,
            message_id=message_id,
            counterparty=merchant.group(1).strip() if merchant else None,
            reference=booking.group(1) if booking else None,
            details={"charged": charged},
        )

    if "e-receipt" not in subject_lower:
        return None

    if "Vehicle type: GrabFood" in text:
        total = _search(r"TOTAL " + _GRAB_TOTAL, text)
        booking = _search(r"Booking code (A-[A-Z0-9]+)", text)
        merchant = _search(r"Pick up location: (.+?) Drop off location", text)
        service = "food"
    elif "Ordered with: GrabMart" in text:
        total = _search(r"TOTAL " + _GRAB_TOTAL, text)
        booking = _search(r"Order ID (A-[A-Z0-9]+)", text)
        merchant = _search(r"Ordered from: (.+?) Delivered to", text)
        service = "mart"
    elif "enjoyed your ride" in text:
        total = _search(r"Total Paid " + _GRAB_TOTAL, text)
        booking = _search(r"Booking ID: (A-[A-Z0-9]+)", text)
        merchant = None
        service = "ride"
    else:
        return None

    if not total:
        return None

    card = _search(r"(?:Payment Method: \w+ |Paid by )(\d{4})\b", text)
    return EmailEvent(
        kind=GRAB_RECEIPT,
        amount=parse_amount(total.group(1)),
        currency="PHP",
        occurred_at=occurred_at,
        message_id=message_id,
        counterparty=merchant.group(1).strip() if merchant else None,
        reference=booking.group(1) if booking else None,
        details={
            "service": service,
            "card_last4": card.group(1) if card else None,
            "adjusted": "total has been adjusted" in text.lower(),  # e.g. items were out of stock
        },
    )
