import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.mqtt_bridge import WalletMqttBridge  # noqa: E402

PREFIX = "wallet_budgetbakers"


class FakeClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published.append((topic, payload, retain))


def account(slug):
    return {"id": slug, "slug": slug, "friendlyName": slug.title(), "currencyCode": "PHP"}


class StaleTopicTests(unittest.TestCase):
    def setUp(self):
        self.bridge = WalletMqttBridge("localhost", 1883, None, None, PREFIX, ["accounts"])
        self.client = FakeClient()
        self.bridge._client = self.client

    def receive(self, topic, payload=b'{"x":1}'):
        self.bridge._on_message(None, None, SimpleNamespace(topic=topic, payload=payload))

    def cleared(self):
        return sorted(topic for topic, payload, retain in self.client.published if payload == b"" and retain)

    def test_removes_old_slug_and_deleted_account_topics_only(self):
        old = f"homeassistant/sensor/{PREFIX}_account_maribank_0a1b2c3d_balance/config"
        gone = f"homeassistant/binary_sensor/{PREFIX}_account_maya_4e5f6a7b_archived/config"
        old_state = f"{PREFIX}/accounts/maribank_0a1b2c3d/summary"
        current = f"homeassistant/sensor/{PREFIX}_account_acc1_balance/config"
        unrelated = "homeassistant/sensor/zigbee_kitchen_temperature/config"
        own_status = f"homeassistant/sensor/{PREFIX}_last_sync/config"
        for topic in (old, gone, old_state, current, unrelated, own_status, f"{PREFIX}/accounts/summary"):
            self.receive(topic)

        self.bridge.publish_account_entities([account("acc1")])

        self.assertEqual(self.cleared(), sorted([old, gone, old_state]))

    def test_partial_sync_removes_nothing(self):
        self.receive(f"homeassistant/sensor/{PREFIX}_account_acc2_balance/config")
        self.bridge.publish_account_entities([account("acc1")], remove_stale=False)
        self.assertEqual(self.cleared(), [])

    def test_empty_retained_message_forgets_topic(self):
        topic = f"homeassistant/sensor/{PREFIX}_account_old_balance/config"
        self.receive(topic)
        self.receive(topic, b"")
        self.bridge.publish_account_entities([account("acc1")])
        self.assertEqual(self.cleared(), [])

    def test_sync_command_still_works(self):
        self.receive(f"{PREFIX}/command/sync", b"now")
        self.assertTrue(self.bridge.scan_requested.is_set())


if __name__ == "__main__":
    unittest.main()
