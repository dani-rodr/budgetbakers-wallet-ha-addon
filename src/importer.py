"""Turn parsed email events into Wallet records.

The bank alert is the source of truth for account, amount and time. Grab receipts only
enrich a record that a card charge already created; Grab cancellations delete it.
The importer only ever patches or deletes records it created itself (tracked in its ledger).
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from itertools import combinations

from src import email_parsers as ep
from src.wallet_api import WalletApiClient, parse_timestamp

logger = logging.getLogger(__name__)

PHARMACY_WORDS = ("drug", "pharma", "botika", "medic", "southstar", "mercury", "watsons", "generika", "chemist")

DEFAULT_MERCHANT_RULES = [
    {"match": "GRAB", "category": "Restaurants & fast food", "labels": ["Grabfood"]},
    {"match": "BRUNOS", "category": "Wellness & beauty"},
    # LRT2, LRT-1, LRT 1, MRT3, DOTR MRT-3, LRTA, LRMC (LRT-1 operator); not e.g. SMRT or HYPERMRT
    {"pattern": r"(?<![a-z])(?:[lm]rt|lrta|lrmc)(?![a-z])|\b(?:light|metro) rail\b", "category": "Transportation"},
]
DEFAULT_GRAB_RULES = {
    "food": {"category": "Restaurants & fast food", "labels": ["Grabfood"]},
    "mart_pharmacy": {"category": "Health care & doctor", "labels": ["Grabfood"]},
    "mart": {"category": "Groceries", "labels": ["Grabfood"]},
    "ride": {"category": "Transportation", "labels": ["Grabcar"]},
}

RECEIPT_WINDOW_BEFORE = timedelta(hours=1)  # receipt email may arrive slightly before the alert
RECEIPT_WINDOW_AFTER = timedelta(hours=12)
SPLIT_CHARGE_WINDOW = timedelta(minutes=2)  # Grab may charge one booking in parts, seconds apart
MAX_SPLIT_CHARGES = 3
SPREAD_CHARGE_WINDOW = timedelta(hours=3)  # parts charged further apart must add up to the receipt exactly
RIDE_CHARGE_WINDOW = timedelta(hours=3)  # booking to ride receipt
RIDE_FARE_TOLERANCE = 0.20  # how far the final fare may be from what was charged at booking
TOP_UP_WINDOW = timedelta(hours=3)  # a top-up alert may arrive after the ride receipt
DUPLICATE_WINDOW = timedelta(minutes=15)
PLANNED_WINDOW = timedelta(days=10)
LEDGER_TTL = timedelta(days=14)
PENDING_RECEIPT_TTL = timedelta(hours=24)
PROCESSED_TTL = timedelta(days=90)
MAX_ATTEMPTS = 3


class ImportState:
    def __init__(self, path: str) -> None:
        self.path = path
        self.data = {"live_since": None, "processed": {}, "failures": {}, "ledger": [], "pending_receipts": []}
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                self.data.update(json.load(handle))

    def save(self) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.data, handle, indent=1)
        os.replace(tmp, self.path)

    def prune(self, now: datetime) -> None:
        def fresh(iso: str, ttl: timedelta) -> bool:
            return now - parse_timestamp(iso) < ttl

        self.data["processed"] = {k: v for k, v in self.data["processed"].items() if fresh(v["at"], PROCESSED_TTL)}
        self.data["ledger"] = [e for e in self.data["ledger"] if fresh(e["occurred_at"], LEDGER_TTL)]
        kept = []
        for receipt in self.data["pending_receipts"]:
            if fresh(receipt["occurred_at"], PENDING_RECEIPT_TTL):
                kept.append(receipt)
            else:
                logger.info("Grab receipt %s (₱%.2f) never matched a bank alert; dropping it", receipt.get("reference"), receipt["amount"])
        self.data["pending_receipts"] = kept


class WalletLookups:
    """Name → id resolution for accounts, categories and labels, refreshed hourly."""

    def __init__(self, client: WalletApiClient) -> None:
        self._client = client
        self._loaded_at: datetime | None = None
        self.accounts: list[dict] = []
        self.categories: list[dict] = []
        self.labels: list[dict] = []
        self.standing_orders: list[dict] = []

    def refresh(self, now: datetime, force: bool = False) -> None:
        if not force and self._loaded_at and now - self._loaded_at < timedelta(hours=1):
            return
        self.accounts = self._client.fetch_accounts().payload["accounts"]
        self.categories = self._client.fetch_categories()
        self.labels = self._client.fetch_labels()
        self.standing_orders = self._client.fetch_standing_orders()
        self._loaded_at = now

    def account(self, name_or_id: str) -> dict:
        by_id = [a for a in self.accounts if a.get("id") == name_or_id]
        if by_id:
            return by_id[0]
        by_name = [a for a in self.accounts if (a.get("name") or "").lower() == name_or_id.lower()]
        if len(by_name) == 1:
            return by_name[0]
        if not by_name:
            raise RuntimeError(f"Wallet account '{name_or_id}' not found")
        raise RuntimeError(f"Wallet account name '{name_or_id}' is ambiguous; use its id instead")

    def category_id(self, name: str | None) -> str | None:
        if not name:
            return None
        matches = [c for c in self.categories if c.get("id") == name or (c.get("name") or "").lower() == name.lower()]
        matches.sort(key=lambda c: bool(c.get("customCategory")))  # base categories first
        if not matches:
            logger.warning("Wallet category '%s' not found; leaving the record uncategorised", name)
            return None
        return matches[0]["id"]

    def label_ids(self, names: list[str] | None) -> list[str]:
        ids = []
        for name in names or []:
            match = next((l for l in self.labels if l.get("id") == name or (l.get("name") or "").lower() == name.lower()), None)
            if match:
                ids.append(match["id"])
            else:
                logger.warning("Wallet label '%s' not found; skipping it", name)
        return ids


class EmailImporter:
    def __init__(self, client: WalletApiClient, config: dict, notifier, state_dir: str = "/data") -> None:
        self._client = client
        self._notifier = notifier
        self.dry_run = bool(config.get("gmail_dry_run", True))
        self._credit_account = config["maribank_credit_account"]
        self._debit_account = config["maribank_debit_account"]
        self._shopee_account = config.get("shopee_payment_account") or self._credit_account
        # User rules are checked first; the defaults still apply to anything they don't match.
        self._default_card_category = config.get("default_card_category") or None
        self._merchant_rules = list(config.get("merchant_rules") or []) + DEFAULT_MERCHANT_RULES
        self._bill_notify = bool(config.get("bill_payment_notify", True))
        self._grab_rules = {**DEFAULT_GRAB_RULES, **(config.get("grab_rules") or {})}
        self._ignore_incoming = [s.lower() for s in config.get("ignore_incoming_from", ["Wise"])]
        self._planned_mode = config.get("planned_payment_mode", "notify")
        self._import_since = config.get("gmail_import_since")
        self.lookups = WalletLookups(client)
        filename = "gmail_state_dry_run.json" if self.dry_run else "gmail_state.json"
        self.state = ImportState(os.path.join(state_dir, filename))
        self.recent_actions: deque[dict] = deque(maxlen=25)

    # ---- entry points -------------------------------------------------------------------

    def begin_poll(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        self.lookups.refresh(now)
        self.state.prune(now)
        if not self.dry_run and not self.state.data.get("live_since"):
            self.state.data["live_since"] = now.isoformat()
            logger.info("Gmail import is live from %s; older emails are skipped", now.isoformat())
        self.state.save()

    def handle(self, sender: str, subject: str, body_text: str, received_at: datetime, message_id: str) -> bool:
        """Process one email. Return True when it is finished and can be moved out of the label."""
        processed = self.state.data["processed"]
        if message_id in processed:
            return processed[message_id].get("action") != "failed"

        cutoff = self._cutoff()
        if cutoff and received_at < cutoff:
            self._mark(message_id, "skipped_before_start")
            return True

        event = ep.parse_email(sender, subject, body_text, received_at, message_id)
        if event is None:
            self._mark(message_id, "ignored")
            return True

        try:
            action = self._apply(event)
        except Exception as exc:  # noqa: BLE001 - one bad email must not stop the rest
            failures = self.state.data["failures"]
            failures[message_id] = failures.get(message_id, 0) + 1
            logger.error("Failed to import %s '%s' (attempt %s): %s", sender, subject, failures[message_id], exc, exc_info=True)
            if failures[message_id] >= MAX_ATTEMPTS:
                self._mark(message_id, "failed")
                self._notify("Wallet import failed", f"Could not import email '{subject}' after {MAX_ATTEMPTS} attempts: {exc}")
            self.state.save()
            return False

        self.state.data["failures"].pop(message_id, None)
        self._mark(message_id, action)
        self._log_action(event, action)
        return True

    # ---- dispatch -----------------------------------------------------------------------

    def _apply(self, event: ep.EmailEvent) -> str:
        handler = {
            ep.CARD_CHARGE: self._on_card_charge,
            ep.SHOPEE_PAYMENT: self._on_shopee_payment,
            ep.BILL_PAYMENT: self._on_bill_payment,
            ep.TRANSFER_OUT: self._on_transfer_out,
            ep.TRANSFER_IN: self._on_transfer_in,
            ep.TRANSFER_REFUND: self._on_transfer_refund,
            ep.CREDIT_REPAYMENT: self._on_credit_repayment,
            ep.GRAB_RECEIPT: self._on_grab_receipt,
            ep.GRAB_CANCELLED: self._on_grab_cancelled,
        }[event.kind]
        return handler(event)

    def _on_card_charge(self, event: ep.EmailEvent) -> str:
        account = self.lookups.account(self._credit_account if event.card == "credit" else self._debit_account)
        if not self._same_currency(event, account):
            return "skipped_foreign_currency"
        if self._find_ledger(kinds=[ep.SHOPEE_PAYMENT], amount=event.amount, around=event.occurred_at, window=DUPLICATE_WINDOW):
            return "duplicate_of_shopee_payment"
        if _is_grab(event.counterparty) and self._covered_by_ride_receipt(event, account):
            return "covered_by_ride_receipt"

        rule = _match_rule(self._merchant_rules, event.counterparty) or {}
        category = rule.get("category") or self._default_card_category
        labels, counterparty, note = rule.get("labels", []), event.counterparty, None
        enriched = False
        if _is_grab(event.counterparty):
            receipt = self._take_pending_receipt(event)
            if receipt:
                category, labels = self._grab_category(receipt)
                counterparty = receipt.get("counterparty") or counterparty
                note = _grab_note(receipt)
                enriched = True

        record_id = self._create_expense(event, account, category, labels, counterparty, note)
        self._remember(event, account, record_id, enriched=enriched)
        if enriched:
            return "created_and_enriched"
        if _is_grab(event.counterparty) and self._merge_pending_receipt():
            return "created_and_merged"
        return "created"

    def _on_shopee_payment(self, event: ep.EmailEvent) -> str:
        account = self.lookups.account(self._shopee_account)
        if not self._same_currency(event, account):
            return "skipped_foreign_currency"
        if self._find_ledger(kinds=[ep.CARD_CHARGE], amount=event.amount, around=event.occurred_at, window=DUPLICATE_WINDOW):
            return "duplicate_of_card_charge"
        record_id = self._create_expense(event, account, "Shopping", ["Shopee"], event.counterparty, f"Shopee ref {event.reference}")
        self._remember(event, account, record_id)
        return "created"

    def _on_bill_payment(self, event: ep.EmailEvent) -> str:
        # Bills (MERALCO, PLDT) are tracked with planned payments and envelope accounts in Wallet,
        # so they are never recorded here; a notification makes sure an extra payment isn't missed.
        if not self._bill_notify:
            return "bill_ignored"
        self._notify(
            "Wallet: bill paid",
            f"{event.counterparty} {event.currency} {event.amount:,.2f} paid from MariBank on "
            f"{event.occurred_at:%b %d} (ref {event.reference}). Bills are not recorded automatically; "
            "confirm the planned payment or add it in Wallet.",
        )
        return "bill_notified"

    def _on_transfer_out(self, event: ep.EmailEvent) -> str:
        account = self.lookups.account(self._debit_account)
        own = self._own_account(event.counterparty, exclude=account)
        if own:
            return self._own_transfer(event, account, own, -event.amount)
        if self._planned_payment_handled(event, account):
            return "planned_payment_notified"
        labels = ["Instapay"] if event.details.get("channel") == "instapay" else []
        record_id = self._create_expense(event, account, None, labels, event.counterparty, f"Transfer ref {event.reference}")
        self._remember(event, account, record_id)
        return "created"

    def _on_transfer_in(self, event: ep.EmailEvent) -> str:
        sender = (event.counterparty or "").lower()
        if any(word in sender for word in self._ignore_incoming):
            return "ignored_by_rule"
        account = self.lookups.account(self._debit_account)
        own = self._own_account(event.counterparty, exclude=account)
        if own:
            return self._own_transfer(event, account, own, event.amount)
        body = self._record_body(event, account, event.amount, "Unknown income", [], event.counterparty, f"Transfer ref {event.reference}")
        record_id = self._create(body)
        self._remember(event, account, record_id)
        return "created"

    def _on_transfer_refund(self, event: ep.EmailEvent) -> str:
        entry = self._find_ledger(
            kinds=[ep.TRANSFER_OUT, ep.BILL_PAYMENT],
            amount=event.amount,
            around=event.occurred_at,
            window=timedelta(days=7),
            counterparty=event.counterparty,
        )
        if entry:
            self._delete([entry["record_id"]])
            self.state.data["ledger"].remove(entry)
            return "deleted_refunded_transfer"
        self._notify(
            "Wallet import: transfer refunded",
            f"{event.currency} {event.amount:,.2f} to {event.counterparty} was refunded, but no imported record matched. "
            "Check Wallet in case it was recorded by hand.",
        )
        return "refund_without_record"

    def _on_credit_repayment(self, event: ep.EmailEvent) -> str:
        debit = self.lookups.account(self._debit_account)
        credit = self.lookups.account(self._credit_account)
        if self._planned_payment_handled(event, debit, keyword="credit card"):
            return "planned_payment_notified"
        body = {
            "accountId": debit["id"],
            "amount": -round(event.amount, 2),
            "recordDate": event.occurred_at.isoformat(),
            "note": _note("MariCard Credit repayment", event.message_id),
            "transfer": {"pairingMode": "new", "accountId": credit["id"]},
        }
        record_id = self._create(body)
        self._remember(event, debit, record_id)
        return "created_transfer"

    def _on_grab_receipt(self, event: ep.EmailEvent) -> str:
        receipt = _receipt_dict(event)
        entries = self._find_grab_charges(event.amount, event.occurred_at)
        if not entries and receipt["service"] == "ride":
            bookings = self._find_ride_bookings(event.amount, event.occurred_at)
            if len(bookings) > 1:
                totals = " or ".join(f"{event.currency} {_total(booking):,.2f}" for booking in bookings)
                self._notify(
                    "Wallet: check Grab ride",
                    f"The {event.currency} {event.amount:,.2f} ride receipt ({event.reference}) could belong to the charge of "
                    f"{totals}. Nothing was changed; update the right record in Wallet and delete any cancelled booking.",
                )
                self.state.data["pending_receipts"].append(receipt)
                return "ambiguous_ride_notified"
            entries = bookings[0] if bookings else []
        if not entries:
            self.state.data["pending_receipts"].append(receipt)
            return "waiting_for_bank_alert"
        self._apply_receipt(entries, receipt)
        return "enriched" if len(entries) == 1 else "enriched_and_merged"

    def _on_grab_cancelled(self, event: ep.EmailEvent) -> str:
        self.state.data["pending_receipts"] = [
            r for r in self.state.data["pending_receipts"] if not event.reference or r.get("reference") != event.reference
        ]
        if event.amount <= 0:
            return "cancelled_no_amount"
        entries = self._find_grab_charges(event.amount, event.occurred_at, before_only=True)
        if not entries:
            return "cancelled_not_charged"
        self._delete([entry["record_id"] for entry in entries])
        for entry in entries:
            self.state.data["ledger"].remove(entry)
        return "deleted_cancelled_order"

    # ---- helpers ------------------------------------------------------------------------

    def _own_account(self, counterparty: str | None, exclude: dict) -> dict | None:
        """A Wallet account whose bank account number ends with the digits after the name ("BPI - 5829")."""
        match = re.search(r"(\d{4})\s*$", counterparty or "")
        if not match:
            return None
        for account in self.lookups.accounts:
            number = re.sub(r"\D", "", account.get("bankAccountNumber") or "")
            if account.get("id") != exclude.get("id") and not account.get("archived") and number.endswith(match.group(1)):
                return account
        return None

    def _own_transfer(self, event: ep.EmailEvent, account: dict, other: dict, amount: float) -> str:
        body = {
            "accountId": account["id"],
            "amount": round(amount, 2),
            "recordDate": event.occurred_at.isoformat(),
            "note": _note(f"Transfer ref {event.reference}", event.message_id),
            "transfer": {"pairingMode": "new", "accountId": other["id"]},
        }
        record_id = self._create(body)
        self._remember(event, account, record_id)
        return f"created_transfer_{'from' if amount > 0 else 'to'}_{other.get('name')}"

    def _grab_category(self, receipt: dict) -> tuple[str | None, list[str]]:
        service = receipt.get("service")
        if service == "mart" and any(w in (receipt.get("counterparty") or "").lower() for w in PHARMACY_WORDS):
            service = "mart_pharmacy"
        rule = self._grab_rules.get(service) or self._grab_rules["food"]
        return rule.get("category"), list(rule.get("labels", []))

    def _find_grab_charges(self, amount: float, at: datetime, before_only: bool = False) -> list[dict]:
        """The Grab charge for this amount, or the split charges that add up to it (largest first)."""
        lower = timedelta(0) if before_only else -RECEIPT_WINDOW_BEFORE
        candidates = [
            entry
            for entry in self.state.data["ledger"]
            if entry["kind"] == ep.CARD_CHARGE
            and not entry.get("enriched")
            and _is_grab(entry.get("counterparty"))
            and lower <= at - parse_timestamp(entry["occurred_at"]) <= RECEIPT_WINDOW_AFTER
        ]

        def distance(group) -> timedelta:
            return min(abs(at - parse_timestamp(entry["occurred_at"])) for entry in group)

        for size in range(1, MAX_SPLIT_CHARGES + 1):
            groups = [g for g in combinations(candidates, size) if _is_split_charge(g) and abs(sum(e["amount"] for e in g) - amount) <= 0.005]
            if groups:
                return sorted(min(groups, key=distance), key=lambda entry: entry["amount"], reverse=True)
        if before_only:
            return []

        # Parts charged further apart: an order that was added to, or a fare top-up.
        recent = [e for e in candidates if at - parse_timestamp(e["occurred_at"]) <= SPREAD_CHARGE_WINDOW]
        for size in range(2, MAX_SPLIT_CHARGES + 1):
            for group in combinations(recent, size):
                if len({e["account_id"] for e in group}) == 1 and abs(_total(group) - amount) <= 0.005:
                    return sorted(group, key=lambda entry: entry["amount"], reverse=True)
        return []

    def _find_ride_bookings(self, amount: float, at: datetime) -> list[list[dict]]:
        """Bookings a ride receipt may belong to when no charge made at booking matches it exactly.

        The bank alerts show what Grab charged at booking; the receipt has the final fare, so every
        booking close to the fare is returned.
        """
        candidates = sorted(
            (
                entry
                for entry in self.state.data["ledger"]
                if entry["kind"] == ep.CARD_CHARGE
                and not entry.get("enriched")
                and _is_grab(entry.get("counterparty"))
                and timedelta(0) <= at - parse_timestamp(entry["occurred_at"]) <= RIDE_CHARGE_WINDOW
            ),
            key=lambda entry: entry["occurred_at"],
        )

        def largest_first(group) -> list[dict]:
            return sorted(group, key=lambda entry: entry["amount"], reverse=True)

        bookings: list[list[dict]] = []
        for entry in candidates:
            if bookings and _is_split_charge([*bookings[-1], entry]):
                bookings[-1].append(entry)
            else:
                bookings.append([entry])
        return [largest_first(b) for b in bookings if abs(_total(b) - amount) <= RIDE_FARE_TOLERANCE * amount]

    def _covered_by_ride_receipt(self, event: ep.EmailEvent, account: dict) -> bool:
        """True for a top-up alert that arrives after the receipt already set the record to the higher fare."""
        for entry in self.state.data["ledger"]:
            if (
                entry.get("top_up_due")
                and entry["account_id"] == account["id"]
                and abs(entry["top_up_due"] - event.amount) <= 0.005
                and abs(event.occurred_at - parse_timestamp(entry["receipt_at"])) <= TOP_UP_WINDOW
            ):
                entry["top_up_due"] = 0
                return True
        return False

    def _apply_receipt(self, entries: list[dict], receipt: dict) -> None:
        """Enrich the first record with the receipt; fold any other split charges into it."""
        main, extra = entries[0], entries[1:]
        difference = round(receipt["amount"] - _total(entries), 2)
        category, labels = self._grab_category(receipt)
        patch = {"id": main["record_id"], "note": _grab_note(receipt)}
        category_id = self.lookups.category_id(category)
        if category_id:
            patch["categoryId"] = category_id
        patch["labelIds"] = self.lookups.label_ids(labels)
        if receipt.get("counterparty"):
            patch["counterParty"] = receipt["counterparty"][:255]
        if extra or difference:
            patch["amount"] = -round(receipt["amount"], 2)
        # The ledger only changes once both writes succeed, so a failed merge can be retried safely.
        self._patch([patch])
        if extra:
            self._delete([entry["record_id"] for entry in extra])
            for entry in extra:
                self.state.data["ledger"].remove(entry)
        main.update(amount=receipt["amount"], enriched=True, reference=receipt.get("reference"))
        if difference > 0:
            main.update(top_up_due=difference, receipt_at=receipt["occurred_at"])

    def _merge_pending_receipt(self) -> bool:
        """Apply a waiting receipt whose last split charge has just arrived."""
        for receipt in self.state.data["pending_receipts"]:
            entries = self._find_grab_charges(receipt["amount"], parse_timestamp(receipt["occurred_at"]))
            if not entries:
                continue
            try:
                self._apply_receipt(entries, receipt)
            except Exception as exc:  # noqa: BLE001 - the charge is already recorded; failing here would record it twice
                logger.warning("Could not merge split Grab charges for %s: %s", receipt.get("reference"), exc)
                return False
            self.state.data["pending_receipts"].remove(receipt)
            return True
        return False

    def _take_pending_receipt(self, event: ep.EmailEvent) -> dict | None:
        for receipt in self.state.data["pending_receipts"]:
            delta = parse_timestamp(receipt["occurred_at"]) - event.occurred_at
            if abs(receipt["amount"] - event.amount) <= 0.005 and -RECEIPT_WINDOW_BEFORE <= delta <= RECEIPT_WINDOW_AFTER:
                self.state.data["pending_receipts"].remove(receipt)
                return receipt
        return None

    def _find_ledger(self, kinds, amount, around, window, counterparty: str | None = None) -> dict | None:
        for entry in self.state.data["ledger"]:
            if entry["kind"] not in kinds or abs(entry["amount"] - amount) > 0.005:
                continue
            if abs(parse_timestamp(entry["occurred_at"]) - around) > window:
                continue
            if counterparty and _first_word(entry.get("counterparty")) != _first_word(counterparty):
                continue
            return entry
        return None

    def _planned_payment_handled(self, event: ep.EmailEvent, account: dict, keyword: str | None = None) -> bool:
        if self._planned_mode != "notify":
            return False
        order = find_planned_payment(self.lookups.standing_orders, account["id"], event, keyword, transfer=event.kind == ep.CREDIT_REPAYMENT)
        if not order:
            return False
        self._notify(
            "Wallet: confirm planned payment",
            f"{event.currency} {event.amount:,.2f} to {event.counterparty} on {event.occurred_at:%b %d} looks like "
            f"planned payment '{order.get('name')}'. No record was created; confirm the payment in Wallet "
            "with this amount.",
        )
        return True

    def _same_currency(self, event: ep.EmailEvent, account: dict) -> bool:
        account_currency = account.get("currencyCode") or (account.get("balance") or {}).get("currencyCode") or "PHP"
        if event.currency == account_currency:
            return True
        self._notify(
            "Wallet import: foreign charge",
            f"{event.currency} {event.amount:,.2f} at {event.counterparty} on {account.get('name')} was not recorded "
            f"automatically. Add it in Wallet with the final {account_currency} amount from your MariBank app.",
        )
        return False

    def _create_expense(self, event, account, category, labels, counterparty, note) -> str:
        return self._create(self._record_body(event, account, -event.amount, category, labels, counterparty, note))

    def _record_body(self, event, account, amount, category, labels, counterparty, note) -> dict:
        body = {
            "accountId": account["id"],
            "amount": round(amount, 2),
            "recordDate": event.occurred_at.isoformat(),
            "note": _note(note, event.message_id),
        }
        category_id = self.lookups.category_id(category)
        if category_id:
            body["categoryId"] = category_id
        label_ids = self.lookups.label_ids(labels)
        if label_ids:
            body["labelIds"] = label_ids
        if counterparty:
            body["counterParty"] = counterparty[:255]
        return body

    def _create(self, body: dict) -> str:
        if self.dry_run:
            logger.info("[dry run] would create record: %s", body)
            return f"dry-run-{uuid.uuid4().hex[:12]}"
        return self._client.create_records([body])[0]["id"]

    def _patch(self, patches: list[dict]) -> None:
        if self.dry_run:
            logger.info("[dry run] would update records: %s", patches)
            return
        self._client.patch_records(patches)

    def _delete(self, record_ids: list[str]) -> None:
        if self.dry_run:
            logger.info("[dry run] would delete records: %s", record_ids)
            return
        self._client.delete_records(record_ids)

    def _remember(self, event: ep.EmailEvent, account: dict, record_id: str, enriched: bool = False) -> None:
        self.state.data["ledger"].append(
            {
                "record_id": record_id,
                "kind": event.kind,
                "account_id": account["id"],
                "amount": event.amount,
                "counterparty": event.counterparty,
                "occurred_at": event.occurred_at.isoformat(),
                "message_id": event.message_id,
                "enriched": enriched,
            }
        )

    def _cutoff(self) -> datetime | None:
        if self._import_since:
            return parse_timestamp(self._import_since)
        if self.dry_run:
            return None
        live_since = self.state.data.get("live_since")
        return parse_timestamp(live_since) if live_since else None

    def _mark(self, message_id: str, action: str) -> None:
        self.state.data["processed"][message_id] = {"at": datetime.now(timezone.utc).isoformat(), "action": action}
        self.state.save()

    def _log_action(self, event: ep.EmailEvent, action: str) -> None:
        entry = {
            "at": event.occurred_at.isoformat(),
            "kind": event.kind,
            "action": action,
            "amount": event.amount,
            "currency": event.currency,
            "counterparty": event.counterparty,
            "dryRun": self.dry_run,
        }
        self.recent_actions.appendleft(entry)
        logger.info("Gmail import: %s %s %.2f %s -> %s", event.kind, event.currency, event.amount, event.counterparty, action)

    def _notify(self, title: str, message: str) -> None:
        if self.dry_run:
            message = "[dry run] " + message
        logger.info("%s: %s", title, message)
        try:
            self._notifier.notify(title, message)
        except Exception as exc:  # noqa: BLE001 - notifications are best effort
            logger.warning("Could not send notification: %s", exc)


# ---- module helpers ---------------------------------------------------------------------


TRANSFER_CATEGORY_ID = "5c5c4e21-00c8-8000-8000-000000000000"


def find_planned_payment(
    orders: list[dict], account_id: str, event: ep.EmailEvent, keyword: str | None = None, transfer: bool = False
) -> dict | None:
    """The planned payment, on any account, due near the event that best matches it by amount and name.

    Plans paid through an envelope account (e.g. a "Meralco" cash account) are found too; ties go to
    the paying account, and to transfer plans only when the event itself is a transfer.
    """
    keyword = (keyword or _first_word(event.counterparty) or "").lower()
    best, best_score = None, None
    for order in orders:
        if order.get("type") != "expense" or not order.get("dueDate"):
            continue
        if not any(abs(due - event.occurred_at) <= PLANNED_WINDOW for due in _due_dates(order)):
            continue
        amount = float(order.get("amount") or 0)
        amount_matches = amount >= 50 and abs(amount - event.amount) <= 0.1 * amount
        name_matches = bool(keyword) and len(keyword) >= 3 and keyword in (order.get("name") or "").lower()
        if not (amount_matches or name_matches):
            continue
        is_transfer_plan = order.get("categoryId") == TRANSFER_CATEGORY_ID
        score = (amount_matches and name_matches, is_transfer_plan == transfer, amount_matches, order.get("accountId") == account_id)
        if best_score is None or score > best_score:
            best, best_score = order, score
    return best


def _due_dates(order: dict) -> list[datetime]:
    """The listed due date and the occurrence before it (the one that may be getting paid now)."""
    due = parse_timestamp(order["dueDate"])
    rule = dict(part.split("=", 1) for part in (order.get("recurrenceRule") or "").split(";") if "=" in part)
    interval = int(rule.get("INTERVAL", 1))
    freq = rule.get("FREQ")
    previous = None
    if freq == "DAILY":
        previous = due - timedelta(days=interval)
    elif freq == "WEEKLY":
        previous = due - timedelta(weeks=interval)
    elif freq == "MONTHLY":
        previous = _add_months(due, -interval)
    elif freq == "YEARLY":
        previous = due.replace(year=due.year - interval)
    return [due, previous] if previous else [due]


def _add_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year, month = value.year + month_index // 12, month_index % 12 + 1
    for day in (value.day, 30, 29, 28):
        try:
            return value.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    raise ValueError("unreachable")


def _match_rule(rules: list[dict], text: str | None) -> dict | None:
    text = (text or "").lower()
    for rule in rules:
        if rule.get("pattern") and re.search(rule["pattern"], text):
            return rule
        if str(rule.get("match", "")).lower() in text and rule.get("match"):
            return rule
    return None


def _is_grab(counterparty: str | None) -> bool:
    return bool(re.match(r"grab\b", (counterparty or "").strip().lower()))


def _total(entries) -> float:
    return round(sum(entry["amount"] for entry in entries), 2)


def _is_split_charge(group) -> bool:
    """One charge, or charges on one account made within moments of each other."""
    times = [parse_timestamp(entry["occurred_at"]) for entry in group]
    return max(times) - min(times) <= SPLIT_CHARGE_WINDOW and len({entry["account_id"] for entry in group}) == 1


def _first_word(text: str | None) -> str:
    match = re.match(r"\s*([A-Za-z0-9]+)", text or "")
    return match.group(1).lower() if match else ""


def _receipt_dict(event: ep.EmailEvent) -> dict:
    return {
        "amount": event.amount,
        "occurred_at": event.occurred_at.isoformat(),
        "counterparty": event.counterparty,
        "reference": event.reference,
        "service": event.details.get("service"),
        "message_id": event.message_id,
    }


def _grab_note(receipt: dict) -> str:
    service = {"food": "GrabFood", "mart": "GrabMart", "ride": "GrabCar"}.get(receipt.get("service"), "Grab")
    return _note(f"{service} {receipt.get('reference') or ''}".strip(), receipt.get("message_id"))


def _note(text: str | None, message_id: str | None) -> str:
    suffix = f"[gmail:{message_id}]" if message_id else ""
    text = (text or "").strip()
    if text.endswith(" None"):
        text = text[: -len(" None")]
    return f"{text} {suffix}".strip()[:255]
