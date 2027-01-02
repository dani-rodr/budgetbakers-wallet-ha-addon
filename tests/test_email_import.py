import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import email_parsers as ep  # noqa: E402
from src.config import _validate_rule  # noqa: E402
from src.importer import EmailImporter, find_planned_payment  # noqa: E402
from src.wallet_api import WalletResponse  # noqa: E402
from tests import fixtures as fx  # noqa: E402

T0 = datetime(2026, 12, 20, 12, 36, 58, tzinfo=timezone.utc)

CREDIT = {"id": "acc-credit", "name": "Credit Card", "currencyCode": "PHP"}
DEBIT = {"id": "acc-debit", "name": "Maribank", "currencyCode": "PHP", "bankAccountNumber": "****1111"}
BPI = {"id": "acc-bpi", "name": "BPI", "currencyCode": "PHP", "bankAccountNumber": "****5555"}
CATEGORIES = [
    {"id": "cat-food", "name": "Restaurants & fast food"},
    {"id": "cat-health", "name": "Health care & doctor"},
    {"id": "cat-groceries", "name": "Groceries"},
    {"id": "cat-taxi", "name": "Taxi"},
    {"id": "cat-transport", "name": "Transportation"},
    {"id": "cat-energy", "name": "Energy & utilities"},
    {"id": "cat-shopping", "name": "Shopping"},
    {"id": "cat-income", "name": "Income"},
    {"id": "cat-unknown-income", "name": "Unknown income"},
]
LABELS = [
    {"id": "lab-grabfood", "name": "Grabfood"},
    {"id": "lab-grabcar", "name": "Grabcar"},
    {"id": "lab-shopee", "name": "Shopee"},
    {"id": "lab-instapay", "name": "Instapay"},
]


class FakeWallet:
    def __init__(self, standing_orders=None):
        self.created, self.patched, self.deleted = [], [], []
        self.standing_orders = standing_orders or []

    def fetch_accounts(self):
        return WalletResponse(payload={"accounts": [CREDIT, DEBIT, BPI]}, metadata={})

    def fetch_categories(self):
        return CATEGORIES

    def fetch_labels(self):
        return LABELS

    def fetch_standing_orders(self):
        return self.standing_orders

    def create_records(self, records):
        self.created.extend(records)
        return [{"id": f"rec-{len(self.created)}", "success": True}]

    def patch_records(self, records):
        self.patched.extend(records)
        return [{"success": True}]

    def fetch_account_records(self, account_id, start_record_date=None):
        records = []
        for index, body in enumerate(self.created, start=1):
            body = {**body, **{k: v for p in self.patched if p["id"] == f"rec-{index}" for k, v in p.items()}}
            if body["accountId"] == account_id and f"rec-{index}" not in self.deleted:
                category = body.get("categoryId", "5c5c32c9-0082-8000-8000-000000000000")
                records.append({"id": f"rec-{index}", "category": {"id": category}, "labels": [{"id": i} for i in body.get("labelIds", [])]})
        return WalletResponse(payload={"records": records}, metadata={})

    def delete_records(self, ids):
        self.deleted.extend(ids)
        return [{"success": True}]


class FakeNotifier:
    def __init__(self):
        self.messages = []

    def notify(self, title, message):
        self.messages.append((title, message))


class ParserTests(unittest.TestCase):
    def parse(self, sender, subject, body):
        return ep.parse_email(sender, subject, body, T0, "msg")

    def test_card_charges(self):
        credit = self.parse(fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE)
        self.assertEqual((credit.kind, credit.card, credit.amount, credit.counterparty), (ep.CARD_CHARGE, "credit", 645.0, "GRAB"))
        debit = self.parse(fx.MARIBANK, "Successful Debit Card Transaction", fx.DEBIT_CHARGE)
        self.assertEqual((debit.card, debit.amount), ("debit", 1097.08))
        foreign = self.parse(fx.MARIBANK, "Successful Debit Card Transaction", fx.DEBIT_FOREIGN)
        self.assertEqual((foreign.currency, foreign.amount), ("EUR", 16.0))

    def test_maribank_other_alerts(self):
        self.assertEqual(self.parse(fx.MARIBANK, "Successful Shopee Payment", fx.SHOPEE).amount, 200.0)
        bill = self.parse(fx.MARIBANK, "Successful Bill Payment to MERALCO", fx.BILL)
        self.assertEqual((bill.kind, bill.counterparty, bill.reference), (ep.BILL_PAYMENT, "MERALCO", "710000"))
        out = self.parse(fx.MARIBANK, "Successful MariBank Transfer", fx.TRANSFER_OUT)
        self.assertEqual((out.kind, out.amount, out.counterparty), (ep.TRANSFER_OUT, 50000.0, "MariBank - 2222"))
        refund = self.parse(fx.MARIBANK, "Refunded InstaPay Transfer", fx.TRANSFER_REFUND)
        self.assertEqual((refund.kind, refund.amount), (ep.TRANSFER_REFUND, 363.49))
        incoming = self.parse(fx.MARIBANK, "MariBank Transfer Notification", fx.TRANSFER_IN_WISE)
        self.assertEqual((incoming.kind, incoming.counterparty), (ep.TRANSFER_IN, "Wise Pilipinas, Inc. - 3333"))
        repay = self.parse(fx.MARIBANK, "MariCard Credit Bill Full Repayment", fx.REPAYMENT)
        self.assertEqual((repay.kind, repay.amount), (ep.CREDIT_REPAYMENT, 39689.94))

    def test_non_transactions_are_ignored(self):
        self.assertIsNone(self.parse(fx.MARIBANK, "MariCard Credit: Credit Limit Increase request expired", "Dear JUAN"))
        self.assertIsNone(self.parse(fx.GRAB, "You're on the free trial", "Enjoy great savings"))
        self.assertIsNone(self.parse("someone@example.com", "Successful Debit Card Transaction", fx.DEBIT_CHARGE))

    def test_grab_receipts(self):
        food = self.parse(fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT)
        self.assertEqual(
            (food.amount, food.details["service"], food.counterparty, food.reference, food.details["card_last4"]),
            (645.0, "food", "Yabu: House of Katsu - Sample Mall", "A-TESTFOOD0001AV", "1234"),
        )
        mart = self.parse(fx.GRAB, "Your Grab E-Receipt", fx.GRABMART_PHARMACY_RECEIPT)
        self.assertEqual((mart.details["service"], mart.counterparty), ("mart", "Southstar Drug - Sample Branch"))
        ride = self.parse(fx.GRAB, "Your Grab E-Receipt", fx.GRAB_RIDE_RECEIPT)
        self.assertEqual((ride.details["service"], ride.amount, ride.details["card_last4"]), ("ride", 1099.0, "1234"))
        cancelled = self.parse(fx.GRAB, "Sorry your order was cancelled", fx.GRAB_CANCELLED)
        self.assertEqual((cancelled.kind, cancelled.amount, cancelled.details["charged"]), (ep.GRAB_CANCELLED, 852.0, False))

    def test_html_body(self):
        text = ep.html_to_text(fx.GRABFOOD_RECEIPT_HTML)
        food = self.parse(fx.GRAB, "Your Grab E-Receipt", text)
        self.assertEqual((food.amount, food.counterparty), (645.0, "Yabu: House of Katsu - Sample Mall"))
        self.assertNotIn("color", text)


class ImporterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wallet = FakeWallet()
        self.notifier = FakeNotifier()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **overrides):
        config = {
            "gmail_dry_run": False,
            "maribank_credit_account": "Credit Card",
            "maribank_debit_account": "Maribank",
            "gmail_import_since": "2026-01-01T00:00:00Z",
            **overrides,
        }
        importer = EmailImporter(self.wallet, config, self.notifier, state_dir=self.tmp.name)
        importer.begin_poll(T0)
        return importer

    def feed(self, importer, sender, subject, body, at, msg_id):
        return importer.handle(sender, subject, body, at, msg_id)

    def test_grab_charge_then_receipt_enriches_record(self):
        importer = self.make()
        self.assertTrue(self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0, "m1"))
        created = self.wallet.created[0]
        self.assertEqual((created["accountId"], created["amount"], created["categoryId"]), ("acc-credit", -645.0, "cat-food"))
        self.assertIn("[gmail:m1]", created["note"])

        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(minutes=50), "m2")
        patch = self.wallet.patched[0]
        self.assertEqual(patch["id"], "rec-1")
        self.assertEqual((patch["categoryId"], patch["labelIds"]), ("cat-food", ["lab-grabfood"]))
        self.assertEqual(patch["counterParty"], "Yabu: House of Katsu - Sample Mall")
        self.assertIn("GrabFood A-TESTFOOD0001AV", patch["note"])

    def test_receipt_before_alert_is_applied_on_create(self):
        importer = self.make()
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRAB_RIDE_RECEIPT.replace("1,099.00", "645.00"), T0 - timedelta(minutes=5), "m1")
        self.assertEqual(self.wallet.created, [])
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0, "m2")
        created = self.wallet.created[0]
        self.assertEqual((created["categoryId"], created["labelIds"]), ("cat-transport", ["lab-grabcar"]))
        self.assertEqual(importer.state.data["pending_receipts"], [])

    def test_pharmacy_grabmart_is_health(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE.replace("645.00", "671.00"), T0, "m1")
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABMART_PHARMACY_RECEIPT, T0 + timedelta(minutes=30), "m2")
        self.assertEqual(self.wallet.patched[0]["categoryId"], "cat-health")

    def test_cancelled_grab_order_deletes_record(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE.replace("645.00", "852.00"), T0, "m1")
        self.feed(importer, fx.GRAB, "Sorry your order was cancelled", fx.GRAB_CANCELLED, T0 + timedelta(minutes=20), "m2")
        self.assertEqual(self.wallet.deleted, ["rec-1"])
        self.assertEqual(importer.state.data["processed"]["m2"]["action"], "deleted_cancelled_order")

    def charge(self, importer, amount, at, msg_id):
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE.replace("645.00", amount), at, msg_id)

    def ride_receipt(self, importer, amount, at, msg_id):
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRAB_RIDE_RECEIPT.replace("1,099.00", amount), at, msg_id)

    def test_split_ride_charges_are_merged_by_receipt(self):
        importer = self.make()
        self.charge(importer, "558.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.ride_receipt(importer, "567.00", T0 + timedelta(hours=1), "m3")
        patch = self.wallet.patched[0]
        self.assertEqual((patch["id"], patch["amount"]), ("rec-1", -567.0))
        self.assertEqual((patch["categoryId"], patch["labelIds"]), ("cat-transport", ["lab-grabcar"]))
        self.assertIn("GrabCar A-TESTRIDE0001AV", patch["note"])
        self.assertEqual(self.wallet.deleted, ["rec-2"])
        self.assertEqual([(e["amount"], e["enriched"]) for e in importer.state.data["ledger"]], [(567.0, True)])

    def test_split_charges_after_receipt_are_merged(self):
        importer = self.make()
        self.ride_receipt(importer, "567.00", T0 - timedelta(minutes=5), "m1")
        self.charge(importer, "558.00", T0, "m2")
        self.assertEqual(self.wallet.patched, [])
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m3")
        self.assertEqual((self.wallet.patched[0]["amount"], self.wallet.deleted), (-567.0, ["rec-2"]))
        self.assertEqual(importer.state.data["pending_receipts"], [])

    def test_exact_charge_wins_over_split(self):
        importer = self.make()
        self.charge(importer, "558.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.charge(importer, "567.00", T0 + timedelta(minutes=1), "m3")
        self.ride_receipt(importer, "567.00", T0 + timedelta(hours=1), "m4")
        self.assertEqual((self.wallet.patched[0]["id"], self.wallet.deleted), ("rec-3", []))
        self.assertNotIn("amount", self.wallet.patched[0])

    def test_charges_far_apart_are_not_merged(self):
        importer = self.make()
        self.charge(importer, "558.00", T0, "m1")
        self.charge(importer, "87.00", T0 + timedelta(minutes=10), "m2")
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(hours=5), "m3")
        self.assertEqual((self.wallet.patched, self.wallet.deleted), ([], []))

    def test_lower_final_fare_uses_receipt_amount(self):
        importer = self.make()
        self.charge(importer, "468.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.ride_receipt(importer, "450.00", T0 + timedelta(hours=1), "m3")
        patch = self.wallet.patched[0]
        self.assertEqual((patch["id"], patch["amount"], patch["categoryId"]), ("rec-1", -450.0, "cat-transport"))
        self.assertEqual(self.wallet.deleted, ["rec-2"])

    def test_unused_top_up_for_bigger_car_is_removed(self):
        for fare in ("491.00", "480.00"):
            with self.subTest(fare=fare):
                self.tearDown()
                self.setUp()
                importer = self.make()
                self.charge(importer, "491.00", T0, "m1")
                self.charge(importer, "257.00", T0 + timedelta(seconds=7), "m2")
                self.ride_receipt(importer, fare, T0 + timedelta(minutes=82), "m3")
                self.assertEqual((self.wallet.patched[0]["id"], self.wallet.patched[0]["amount"]), ("rec-1", -float(fare)))
                self.assertEqual(self.wallet.deleted, ["rec-2"])

    def test_separate_order_soon_after_ride_booking_is_kept(self):
        importer = self.make()
        self.charge(importer, "491.00", T0, "m1")
        self.charge(importer, "257.00", T0 + timedelta(seconds=60), "m2")
        self.ride_receipt(importer, "491.00", T0 + timedelta(minutes=82), "m3")
        self.assertEqual(self.wallet.deleted, [])

    def test_food_receipt_never_removes_a_nearby_charge(self):
        importer = self.make()
        self.charge(importer, "645.00", T0, "m1")
        self.charge(importer, "257.00", T0 + timedelta(seconds=7), "m2")
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(hours=1), "m3")
        self.assertEqual(self.wallet.deleted, [])

    def test_higher_fare_with_top_up_before_receipt(self):
        importer = self.make()
        self.charge(importer, "468.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.charge(importer, "60.00", T0 + timedelta(minutes=55), "m3")
        self.ride_receipt(importer, "537.00", T0 + timedelta(hours=1), "m4")
        self.assertEqual((self.wallet.patched[0]["id"], self.wallet.patched[0]["amount"]), ("rec-1", -537.0))
        self.assertEqual(sorted(self.wallet.deleted), ["rec-2", "rec-3"])

    def test_higher_fare_with_top_up_after_receipt_is_not_counted_twice(self):
        importer = self.make()
        self.charge(importer, "468.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.ride_receipt(importer, "537.00", T0 + timedelta(hours=1), "m3")
        self.assertEqual(self.wallet.patched[0]["amount"], -537.0)
        self.charge(importer, "60.00", T0 + timedelta(minutes=61), "m4")
        self.assertEqual(len(self.wallet.created), 2)
        self.assertEqual(importer.state.data["processed"]["m4"]["action"], "covered_by_ride_receipt")
        self.charge(importer, "60.00", T0 + timedelta(minutes=70), "m5")
        self.assertEqual(len(self.wallet.created), 3)

    def test_two_possible_bookings_notify_instead_of_guessing(self):
        importer = self.make()
        self.charge(importer, "477.00", T0, "m1")
        self.charge(importer, "470.00", T0 + timedelta(minutes=30), "m2")
        self.ride_receipt(importer, "450.00", T0 + timedelta(hours=1), "m3")
        self.assertEqual((self.wallet.patched, self.wallet.deleted), ([], []))
        self.assertIn("PHP 477.00 or PHP 470.00", self.notifier.messages[0][1])

    def test_very_different_or_old_charge_is_not_used_for_ride(self):
        importer = self.make()
        self.charge(importer, "480.00", T0 - timedelta(hours=5), "m1")
        self.charge(importer, "900.00", T0, "m2")
        self.ride_receipt(importer, "450.00", T0 + timedelta(hours=1), "m3")
        self.assertEqual((self.wallet.patched, self.wallet.deleted), ([], []))

    def test_food_order_charged_an_hour_apart_is_merged(self):
        importer = self.make()
        self.charge(importer, "415.00", T0, "m1")
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(minutes=73), "m2")
        self.assertEqual(importer.state.data["processed"]["m2"]["action"], "waiting_for_bank_alert")
        self.charge(importer, "230.00", T0 + timedelta(minutes=74), "m3")
        self.assertEqual((self.wallet.patched[0]["id"], self.wallet.patched[0]["amount"]), ("rec-1", -645.0))
        self.assertEqual(self.wallet.deleted, ["rec-2"])

    def adjusted_receipt(self, importer, at, msg_id):
        body = fx.GRABFOOD_RECEIPT + "*The total has been adjusted by your driver."
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", body, at, msg_id)

    def test_adjusted_order_updates_the_original_charge(self):
        importer = self.make()
        self.charge(importer, "1788.75", T0, "m1")
        self.charge(importer, "329.00", T0 + timedelta(minutes=11), "m2")
        self.adjusted_receipt(importer, T0 + timedelta(minutes=31), "m3")
        self.charge(importer, "1196.80", T0 + timedelta(minutes=40), "m4")
        self.assertEqual([(p["id"], p["amount"]) for p in self.wallet.patched], [("rec-1", -645.0)])
        self.assertEqual(self.wallet.deleted, [])

    def test_adjusted_order_with_two_possible_charges_notifies(self):
        importer = self.make()
        self.charge(importer, "1788.75", T0, "m1")
        self.charge(importer, "900.00", T0 + timedelta(minutes=11), "m2")
        self.adjusted_receipt(importer, T0 + timedelta(minutes=31), "m3")
        self.assertEqual(self.wallet.patched, [])
        self.assertIn("PHP 1,788.75 or PHP 900.00", self.notifier.messages[0][1])

    def test_food_receipt_must_match_exactly(self):
        importer = self.make()
        self.charge(importer, "650.00", T0, "m1")
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(hours=1), "m2")
        self.assertEqual(self.wallet.patched, [])

    def test_two_split_rides_match_their_own_receipts(self):
        importer = self.make()
        later = T0 + timedelta(hours=2, minutes=43)
        self.charge(importer, "558.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.charge(importer, "468.00", later, "m3")
        self.charge(importer, "9.00", later + timedelta(seconds=7), "m4")
        self.ride_receipt(importer, "477.00", later + timedelta(hours=1), "m5")
        self.ride_receipt(importer, "567.00", later + timedelta(hours=1), "m6")
        self.assertEqual([p["id"] for p in self.wallet.patched], ["rec-3", "rec-1"])
        self.assertEqual(self.wallet.deleted, ["rec-4", "rec-2"])

    def test_failed_merge_is_retried(self):
        importer = self.make()
        self.charge(importer, "558.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        delete = self.wallet.delete_records
        self.wallet.delete_records = lambda ids: (_ for _ in ()).throw(RuntimeError("API down"))
        self.ride_receipt(importer, "567.00", T0 + timedelta(hours=1), "m3")
        self.wallet.delete_records = delete
        self.ride_receipt(importer, "567.00", T0 + timedelta(hours=1), "m3")
        self.assertEqual((self.wallet.patched[-1]["amount"], self.wallet.deleted), (-567.0, ["rec-2"]))

    def test_failed_merge_never_records_the_charge_twice(self):
        importer = self.make()
        self.ride_receipt(importer, "567.00", T0 - timedelta(minutes=5), "m1")
        self.charge(importer, "558.00", T0, "m2")
        self.wallet.delete_records = lambda ids: (_ for _ in ()).throw(RuntimeError("API down"))
        for _ in range(2):
            self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m3")
        self.assertEqual(len(self.wallet.created), 2)

    def test_cancelled_split_order_deletes_every_part(self):
        importer = self.make()
        self.charge(importer, "843.00", T0, "m1")
        self.charge(importer, "9.00", T0 + timedelta(seconds=7), "m2")
        self.feed(importer, fx.GRAB, "Sorry your order was cancelled", fx.GRAB_CANCELLED, T0 + timedelta(minutes=20), "m3")
        self.assertEqual((self.wallet.deleted, importer.state.data["ledger"]), (["rec-1", "rec-2"], []))

    def test_cancelled_without_charge_does_nothing(self):
        importer = self.make()
        self.feed(importer, fx.GRAB, "Sorry your order was cancelled", fx.GRAB_CANCELLED, T0, "m1")
        self.assertEqual((self.wallet.created, self.wallet.deleted), ([], []))
        self.assertEqual(importer.state.data["processed"]["m1"]["action"], "cancelled_not_charged")

    def test_debit_charge_goes_to_debit_account(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Debit Card Transaction", fx.DEBIT_CHARGE, T0, "m1")
        self.assertEqual((self.wallet.created[0]["accountId"], self.wallet.created[0]["amount"]), ("acc-debit", -1097.08))

    def test_foreign_charge_is_skipped_with_notification(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Debit Card Transaction", fx.DEBIT_FOREIGN, T0, "m1")
        self.assertEqual(self.wallet.created, [])
        self.assertIn("EUR 16.00", self.notifier.messages[0][1])

    def test_bill_payments_are_never_recorded_but_notify(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Bill Payment to MERALCO", fx.BILL, T0, "m1")
        pldt = fx.BILL.replace("363.49", "2099.00").replace("MERALCO", "PLDT (INTERNET)")
        self.feed(importer, fx.MARIBANK, "Successful BiIl Payment to PLDT (INTERNET)", pldt, T0, "m2")
        self.assertEqual(self.wallet.created, [])
        self.assertEqual([importer.state.data["processed"][m]["action"] for m in ("m1", "m2")], ["bill_notified"] * 2)
        self.assertIn("MERALCO PHP 363.49", self.notifier.messages[0][1])
        self.assertIn("PLDT (INTERNET) PHP 2,099.00", self.notifier.messages[1][1])

    def test_bill_notification_can_be_turned_off(self):
        importer = self.make(bill_payment_notify=False)
        self.feed(importer, fx.MARIBANK, "Successful Bill Payment to MERALCO", fx.BILL, T0, "m1")
        self.assertEqual((self.wallet.created, self.notifier.messages), ([], []))

    def test_placeholder_planned_amount_does_not_match(self):
        orders = [{"name": "Credit Card Statement", "accountId": "acc-debit", "amount": 1, "type": "expense",
                   "dueDate": "2027-01-16T04:00:00.000Z", "recurrenceRule": "FREQ=MONTHLY"}]
        event = ep.parse_email(fx.MARIBANK, "Successful MariBank Transfer", fx.TRANSFER_OUT.replace("50,000.00", "1.00"),
                               datetime(2026, 12, 15, tzinfo=timezone.utc), "m")
        self.assertIsNone(find_planned_payment(orders, "acc-debit", event))
        repay = ep.parse_email(fx.MARIBANK, "MariCard Credit Bill Full Repayment", fx.REPAYMENT,
                               datetime(2026, 12, 15, tzinfo=timezone.utc), "m")
        self.assertIsNotNone(find_planned_payment(orders, "acc-debit", repay, keyword="credit card"))

    def test_ignored_incoming_sender_and_unknown_income(self):
        importer = self.make(ignore_incoming_from=["Wise"])
        self.feed(importer, fx.MARIBANK, "MariBank Transfer Notification", fx.TRANSFER_IN_WISE, T0, "m1")
        self.feed(importer, fx.BPI, fx.BPI_IN_SUBJECT, fx.BPI_IN_WISE, T0, "m2")
        self.assertEqual(self.wallet.created, [])
        self.feed(importer, fx.MARIBANK, "MariBank Transfer Notification", fx.TRANSFER_IN_FRIEND, T0, "m3")
        self.assertEqual((self.wallet.created[0]["amount"], self.wallet.created[0]["categoryId"]), (1500.0, "cat-unknown-income"))

    WISE_RULE = {"match": "Wise", "category": "Income"}

    def test_wise_transfers_are_income_on_the_receiving_account(self):
        importer = self.make(incoming_rules=[self.WISE_RULE])
        self.feed(importer, fx.MARIBANK, "MariBank Transfer Notification", fx.TRANSFER_IN_WISE, T0, "m1")
        self.feed(importer, fx.BPI, fx.BPI_IN_SUBJECT, fx.BPI_IN_WISE, T0, "m2")
        # A second transfer of the same amount seconds later is a separate one.
        self.feed(importer, fx.BPI, fx.BPI_IN_SUBJECT, fx.BPI_IN_WISE, T0 + timedelta(seconds=27), "m3")
        self.assertEqual(
            [(r["accountId"], r["amount"], r["categoryId"], r["counterParty"]) for r in self.wallet.created],
            [(account, 50000.0, "cat-income", "Wise Pilipinas, Inc. - 3333") for account in ("acc-debit", "acc-bpi", "acc-bpi")],
        )
        self.assertIn("20270101TESTREF0001", self.wallet.created[1]["note"])

    def test_bpi_alert_for_transfer_from_own_maribank_is_not_recorded_twice(self):
        importer = self.make(incoming_rules=[self.WISE_RULE])
        self.feed(importer, fx.BPI, fx.BPI_IN_SUBJECT, fx.BPI_IN_MARIBANK, T0, "m1")
        self.assertEqual(self.wallet.created, [])

    def test_bpi_alert_for_unknown_account_notifies(self):
        importer = self.make(incoming_rules=[self.WISE_RULE])
        self.feed(importer, fx.BPI, fx.BPI_IN_SUBJECT, fx.BPI_IN_WISE.replace("XXXXXX5555", "XXXXXX9876"), T0, "m1")
        self.assertEqual(self.wallet.created, [])
        self.assertIn("9876", self.notifier.messages[0][1])

    def test_credit_repayment_creates_paired_transfer(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "MariCard Credit Bill Full Repayment", fx.REPAYMENT, T0, "m1")
        body = self.wallet.created[0]
        self.assertEqual((body["accountId"], body["amount"]), ("acc-debit", -39689.94))
        self.assertEqual(body["transfer"], {"pairingMode": "new", "accountId": "acc-credit"})
        self.assertNotIn("categoryId", body)

    def test_shopee_payment_and_card_alert_are_not_double_counted(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Shopee Payment", fx.SHOPEE, T0, "m1")
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction",
                  fx.CREDIT_CHARGE.replace("645.00", "200.00").replace("GRAB", "SHOPEE"), T0 + timedelta(minutes=1), "m2")
        self.assertEqual(len(self.wallet.created), 1)
        self.assertEqual(importer.state.data["processed"]["m2"]["action"], "duplicate_of_shopee_payment")

    def test_refunded_transfer_deletes_record(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful InstaPay Transfer", fx.INSTAPAY_OUT, T0, "m1")
        self.assertEqual(self.wallet.created[0]["labelIds"], ["lab-instapay"])
        self.feed(importer, fx.MARIBANK, "Refunded InstaPay Transfer", fx.TRANSFER_REFUND, T0 + timedelta(hours=2), "m2")
        self.assertEqual(self.wallet.deleted, ["rec-1"])

    def test_refund_without_record_notifies(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Refunded InstaPay Transfer", fx.TRANSFER_REFUND, T0, "m1")
        self.assertEqual(self.wallet.deleted, [])
        self.assertEqual(len(self.notifier.messages), 1)

    def test_dry_run_never_writes(self):
        importer = self.make(gmail_dry_run=True)
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0, "m1")
        self.feed(importer, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(minutes=50), "m2")
        self.feed(importer, fx.GRAB, "Sorry your order was cancelled", fx.GRAB_CANCELLED, T0, "m3")
        self.assertEqual((self.wallet.created, self.wallet.patched, self.wallet.deleted), ([], [], []))
        self.assertEqual([a["action"] for a in importer.recent_actions], ["cancelled_not_charged", "enriched", "created"])
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "gmail_state_dry_run.json")))

    def test_live_mode_skips_mail_from_before_going_live(self):
        importer = self.make(gmail_import_since=None)
        self.assertEqual(importer.state.data["live_since"], T0.isoformat())
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0 - timedelta(days=1), "m1")
        self.assertEqual(self.wallet.created, [])
        self.assertEqual(importer.state.data["processed"]["m1"]["action"], "skipped_before_start")

    def test_same_email_is_processed_once_and_state_survives_restart(self):
        importer = self.make()
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0, "m1")
        restarted = self.make()
        self.assertTrue(self.feed(restarted, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0, "m1"))
        self.assertEqual(len(self.wallet.created), 1)
        self.feed(restarted, fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT, T0 + timedelta(minutes=50), "m2")
        self.assertEqual(self.wallet.patched[0]["id"], "rec-1")

    def test_bill_subject_typo_still_parsed(self):
        pldt = fx.BILL.replace("363.49", "2099.00").replace("MERALCO", "PLDT (INTERNET)")
        event = ep.parse_email(fx.MARIBANK, "Successful BiIl Payment to PLDT (INTERNET)", pldt, T0, "m")
        self.assertEqual((event.kind, event.amount, event.counterparty), (ep.BILL_PAYMENT, 2099.0, "PLDT (INTERNET)"))

    def test_incoming_from_own_account_is_paired_transfer(self):
        importer = self.make()
        body = fx.TRANSFER_IN_FRIEND.replace("PEDRO SANTOS - 4444", "BPI / VYBE by BPI - 5555")
        self.feed(importer, fx.MARIBANK, "MariBank Transfer Notification", body, T0, "m1")
        created = self.wallet.created[0]
        self.assertEqual((created["accountId"], created["amount"]), ("acc-debit", 1500.0))
        self.assertEqual(created["transfer"], {"pairingMode": "new", "accountId": "acc-bpi"})
        self.assertNotIn("categoryId", created)

    def test_outgoing_to_own_account_is_paired_transfer(self):
        importer = self.make()
        body = fx.TRANSFER_OUT.replace("MariBank - 2222", "BPI - 5555")
        self.feed(importer, fx.MARIBANK, "Successful MariBank Transfer", body, T0, "m1")
        created = self.wallet.created[0]
        self.assertEqual((created["amount"], created["transfer"]["accountId"]), (-50000.0, "acc-bpi"))

    def test_planned_payment_prefers_envelope_plan_matching_amount_and_name(self):
        plans = [
            {"name": "Water + Remaining Meralco", "accountId": "acc-debit", "amount": 1000, "type": "expense",
             "dueDate": "2026-12-18T04:00:00.000Z", "recurrenceRule": "FREQ=MONTHLY", "categoryId": "cat-energy"},
            {"name": "Meralco Advance Transfer", "accountId": "acc-debit", "amount": 9000, "type": "expense",
             "dueDate": "2026-12-04T04:00:00.000Z", "recurrenceRule": "FREQ=MONTHLY",
             "categoryId": "5c5c4e21-00c8-8000-8000-000000000000"},
            {"name": "Meralco Payment", "accountId": "acc-meralco", "amount": 9000, "type": "expense",
             "dueDate": "2026-12-18T04:00:00.000Z", "recurrenceRule": "FREQ=MONTHLY", "categoryId": "cat-energy"},
        ]
        nov26 = datetime(2026, 11, 26, 4, 5, tzinfo=timezone.utc)
        big = ep.parse_email(fx.MARIBANK, "Successful Bill Payment to MERALCO", fx.BILL.replace("363.49", "9000.00"), nov26, "m")
        self.assertEqual(find_planned_payment(plans, "acc-debit", big)["name"], "Meralco Payment")
        small = ep.parse_email(fx.MARIBANK, "Successful Bill Payment to MERALCO", fx.BILL, datetime(2026, 12, 17, tzinfo=timezone.utc), "m")
        self.assertEqual(find_planned_payment(plans, "acc-debit", small)["name"], "Water + Remaining Meralco")

    def test_user_merchant_rules_keep_defaults(self):
        importer = self.make(merchant_rules=[{"match": "NOWSERVING", "category": "Health care & doctor", "labels": []}])
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE.replace("GRAB", "XDT*NOWSERVING DOCTORS"), T0, "m1")
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE.replace("645.00", "100.00"), T0, "m2")
        self.assertEqual([r["categoryId"] for r in self.wallet.created], ["cat-health", "cat-food"])

    def merchant_categories(self, importer, names):
        for index, name in enumerate(names):
            self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE.replace("GRAB", name), T0, f"mc{index}")
        return [record.get("categoryId") for record in self.wallet.created]

    def test_pattern_rule(self):
        importer = self.make(
            merchant_rules=[{"pattern": r"\b(LRT|MRT)(\b|\d)", "category": "Transportation"}],
            default_card_category="Restaurants & fast food",
        )
        trains = ["LRT2", "LRT-1", "LRT 1", "MRT3", "MRT-3", "DOTR MRT3", "mrt"]
        others = ["SM HYPERMRT", "SMRT CAFE", "ALRTON"]
        expected = ["cat-transport"] * len(trains) + ["cat-food"] * len(others)
        self.assertEqual(self.merchant_categories(importer, trains + others), expected)

    def test_unknown_merchants_use_default_category(self):
        importer = self.make(default_card_category="Restaurants & fast food")
        self.assertEqual(self.merchant_categories(importer, ["HOSSEINS", "BRUNOS GATEWAY"]), ["cat-food"] * 2)

    TRAIN_RULE = {"match": "LRT", "category": "Transportation", "labels": ["Grabcar"]}

    def test_restart_retags_todays_charges_with_new_rules(self):
        for default in ("Restaurants & fast food", ""):
            with self.subTest(default=default):
                self.tearDown()
                self.setUp()
                self.merchant_categories(self.make(default_card_category=default), ["LRT2", "HOSSEINS"])
                self.make(default_card_category=default, merchant_rules=[self.TRAIN_RULE])
                self.assertEqual(self.wallet.patched, [{"id": "rec-1", "categoryId": "cat-transport", "labelIds": ["lab-grabcar"]}])
                self.make(default_card_category=default, merchant_rules=[self.TRAIN_RULE])
                self.assertEqual(len(self.wallet.patched), 1)

    def test_restart_keeps_records_edited_in_wallet(self):
        self.merchant_categories(self.make(default_card_category="Restaurants & fast food"), ["LRT2"])
        self.wallet.patch_records([{"id": "rec-1", "categoryId": "cat-shopping"}])
        self.make(merchant_rules=[self.TRAIN_RULE])
        self.assertEqual(len(self.wallet.patched), 1)

    def test_restart_keeps_older_and_receipt_matched_records(self):
        importer = self.make(default_card_category="Restaurants & fast food")
        body = fx.CREDIT_CHARGE.replace("GRAB", "LRT2")
        self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", body, T0 - timedelta(days=1), "m1")
        self.charge(importer, "567.00", T0, "m2")
        self.ride_receipt(importer, "567.00", T0 + timedelta(hours=1), "m3")
        self.make(merchant_rules=[self.TRAIN_RULE, {"match": "GRAB", "category": "Shopping", "labels": []}])
        self.assertEqual([p["id"] for p in self.wallet.patched], ["rec-2"])
        self.assertEqual(self.wallet.patched[0]["categoryId"], "cat-transport")

    def test_failed_retag_is_retried_on_next_poll(self):
        self.merchant_categories(self.make(default_card_category="Restaurants & fast food"), ["LRT2"])
        patch, self.wallet.patch_records = self.wallet.patch_records, lambda records: (_ for _ in ()).throw(RuntimeError("API down"))
        importer = self.make(merchant_rules=[self.TRAIN_RULE])
        self.wallet.patch_records = patch
        importer.begin_poll(T0)
        self.assertEqual([p["categoryId"] for p in self.wallet.patched], ["cat-transport"])

    def test_merchant_rule_validation(self):
        rule = {"pattern": r"\bMRT", "labels": "Train, Commute"}
        _validate_rule(rule, "merchant_rules[1]")
        self.assertEqual(rule["labels"], ["Train", "Commute"])
        for bad in ({"category": "Transportation"}, {"pattern": "(MRT"}):
            with self.assertRaises(RuntimeError):
                _validate_rule(bad, "merchant_rules[1]")

    def test_default_category_can_be_turned_off(self):
        self.assertEqual(self.merchant_categories(self.make(default_card_category=""), ["HOSSEINS"]), [None])

    def test_failing_write_is_retried_then_given_up(self):
        importer = self.make()

        def boom(records):
            raise RuntimeError("API down")

        self.wallet.create_records = boom
        for _ in range(3):
            self.assertFalse(self.feed(importer, fx.MARIBANK, "Successful Credit Card Transaction", fx.CREDIT_CHARGE, T0, "m1"))
        self.assertEqual(importer.state.data["processed"]["m1"]["action"], "failed")
        self.assertIn("failed", self.notifier.messages[-1][0])


if __name__ == "__main__":
    unittest.main()
