import os
import sys
import unittest
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import gmail_client  # noqa: E402
from tests import fixtures as fx  # noqa: E402


def _raw_email(sender, subject, html, date):
    message = MIMEMultipart("alternative")
    message["From"] = f"Sender <{sender}>"
    message["Subject"] = subject
    message["Date"] = date
    message.attach(MIMEText("short plain version", "plain", "utf-8"))
    message.attach(MIMEText(html, "html", "utf-8"))
    return message.as_bytes()


class FakeImap:
    def __init__(self, messages, label_exists=True, processed_exists=False):
        self.messages = messages  # uid -> (gm_msgid, raw)
        self.label_exists = label_exists
        self.processed_exists = processed_exists
        self.moved, self.created, self.logged_in = [], [], None

    def login(self, user, password):
        self.logged_in = (user, password)

    def select(self, mailbox):
        return ("OK", [b"2"]) if self.label_exists else ("NO", [b"no such mailbox"])

    def list(self, directory, pattern):
        return "OK", [b'(\\HasNoChildren) "/" "wallet-imported"'] if self.processed_exists else [None]

    def create(self, mailbox):
        self.created.append(mailbox)
        return "OK", [b"created"]

    def uid(self, command, *args):
        if command == "SEARCH":
            return "OK", [b" ".join(self.messages)]
        if command == "FETCH":
            gm_id, raw = self.messages[args[0]]
            meta = f"1 (X-GM-MSGID {gm_id} INTERNALDATE \"x\" UID {args[0].decode()} BODY[] {{{len(raw)}}}".encode()
            return "OK", [(meta, raw), b")"]
        if command == "MOVE":
            self.moved.append((args[0], args[1]))
            return "OK", [b"moved"]
        raise AssertionError(command)

    def logout(self):
        pass


class GmailClientTests(unittest.TestCase):
    def test_reads_label_oldest_first_and_moves_done_mail(self):
        newer = _raw_email(fx.GRAB, "Your Grab E-Receipt", fx.GRABFOOD_RECEIPT_HTML, "Sun, 20 Dec 2026 21:30:33 +0800")
        older = _raw_email(fx.MARIBANK, "Successful Credit Card Transaction", f"<p>{fx.CREDIT_CHARGE}</p>", "Sun, 20 Dec 2026 20:36:58 +0800")
        fake = FakeImap({b"7": (1000000000000000002, newer), b"5": (1000000000000000001, older)})
        seen = []

        def handler(item):
            seen.append(item)
            return item.sender == fx.MARIBANK  # leave the receipt in place

        with mock.patch.object(gmail_client.imaplib, "IMAP4_SSL", return_value=fake):
            client = gmail_client.GmailImapClient("me@example.com", "abcd efgh ijkl mnop", "wallet-import", "wallet-imported")
            done = client.fetch_and_process(handler)

        self.assertEqual(fake.logged_in, ("me@example.com", "abcdefghijklmnop"))
        self.assertEqual(fake.created, ['"wallet-imported"'])
        self.assertEqual([item.sender for item in seen], [fx.MARIBANK, fx.GRAB])
        self.assertEqual(seen[0].message_id, "de0b6b3a7640001")
        self.assertEqual(seen[0].received_at.isoformat(), "2026-12-20T12:36:58+00:00")
        self.assertIn("Merchant: GRAB", seen[0].body_text)
        self.assertIn("Pick up location: Yabu", seen[1].body_text)
        self.assertEqual((done, fake.moved), (1, [(b"5", '"wallet-imported"')]))

    def test_missing_label_is_a_clear_error(self):
        with mock.patch.object(gmail_client.imaplib, "IMAP4_SSL", return_value=FakeImap({}, label_exists=False)):
            client = gmail_client.GmailImapClient("me@example.com", "pw", "wallet-import", "wallet-imported")
            with self.assertRaisesRegex(RuntimeError, "wallet-import' not found"):
                client.fetch_and_process(lambda item: True)


if __name__ == "__main__":
    unittest.main()
