import logging
import os
import signal
import sys
import re
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import __version__
from src.config import configure_logging, read_config
from src.gmail_client import GmailImapClient
from src.ha_notify import HomeAssistantNotifier
from src.importer import EmailImporter
from src.mqtt_bridge import WalletMqttBridge
from src.wallet_api import WalletApiClient, parse_timestamp


logger = logging.getLogger(__name__)
_running = True


def _signal_handler(signum, frame):
    global _running
    logger.info("Received signal %s, shutting down...", signum)
    _running = False


signal.signal(signal.SIGTERM, _signal_handler)
signal.signal(signal.SIGINT, _signal_handler)


def main() -> None:
    bootstrap_config = read_config()
    configure_logging(bootstrap_config["log_level"])

    logger.info("Starting BudgetBakers Wallet app v%s...", __version__)
    logger.info(
        "Config: poll_interval_minutes=%s, topic=%s, publish=%s",
        bootstrap_config["poll_interval_minutes"],
        bootstrap_config["mqtt_topic_prefix"],
        ",".join(bootstrap_config["publish"]),
    )

    bridge = WalletMqttBridge(
        host=bootstrap_config["mqtt_host"],
        port=bootstrap_config["mqtt_port"],
        username=bootstrap_config["mqtt_username"],
        password=bootstrap_config["mqtt_password"],
        topic_prefix=bootstrap_config["mqtt_topic_prefix"],
        publish_targets=bootstrap_config["publish"],
        gmail_enabled=bootstrap_config["gmail_enabled"],
    )

    if not bridge.connect():
        logger.error("Failed to connect to MQTT broker")
        sys.exit(1)

    bridge.publish_online()
    bridge.publish_discovery()

    client = WalletApiClient(
        token=bootstrap_config["wallet_token"],
        recent_transactions_limit=bootstrap_config["recent_transactions_limit"],
    )

    gmail = None
    if bootstrap_config["gmail_enabled"]:
        gmail = GmailPoller(client, bridge, bootstrap_config)
        gmail.poll()

    last_successful_sync_at = None
    last_successful_sync_at = do_sync(
        client,
        bridge,
        bootstrap_config,
        trigger="startup",
        last_successful_sync_at=last_successful_sync_at,
    )
    next_run = datetime.now(timezone.utc) + timedelta(minutes=bootstrap_config["poll_interval_minutes"])

    try:
        while _running:
            if gmail and gmail.due():
                gmail.poll()

            if bridge.scan_requested.wait(timeout=1):
                bridge.scan_requested.clear()
                last_successful_sync_at = do_sync(
                    client,
                    bridge,
                    bootstrap_config,
                    trigger="mqtt_button",
                    last_successful_sync_at=last_successful_sync_at,
                )
                next_run = datetime.now(timezone.utc) + timedelta(minutes=bootstrap_config["poll_interval_minutes"])
                continue

            if datetime.now(timezone.utc) >= next_run:
                last_successful_sync_at = do_sync(
                    client,
                    bridge,
                    bootstrap_config,
                    trigger="poll",
                    last_successful_sync_at=last_successful_sync_at,
                )
                next_run = datetime.now(timezone.utc) + timedelta(minutes=bootstrap_config["poll_interval_minutes"])

    finally:
        bridge.disconnect()
        logger.info("Goodbye.")


class GmailPoller:
    def __init__(self, client: WalletApiClient, bridge: WalletMqttBridge, config: dict) -> None:
        self._bridge = bridge
        self._interval = timedelta(seconds=config["gmail_poll_interval_seconds"])
        self._next_run = datetime.now(timezone.utc)
        self._imap = GmailImapClient(
            address=config["gmail_address"],
            app_password=config["gmail_app_password"],
            label=config["gmail_label"],
            processed_label=config["gmail_processed_label"],
        )
        self.importer = EmailImporter(client, config, HomeAssistantNotifier(config.get("notify_service")))
        self._last_success = None
        logger.info(
            "Gmail import enabled: label=%s, every %ss, dry_run=%s",
            config["gmail_label"],
            config["gmail_poll_interval_seconds"],
            self.importer.dry_run,
        )

    def due(self) -> bool:
        return datetime.now(timezone.utc) >= self._next_run

    def poll(self) -> None:
        started = datetime.now(timezone.utc)
        self._next_run = started + self._interval
        status = {"lastPollAt": started.isoformat(), "dryRun": self.importer.dry_run}
        try:
            self.importer.begin_poll(started)
            handled = self._imap.fetch_and_process(
                lambda item: self.importer.handle(item.sender, item.subject, item.body_text, item.received_at, item.message_id)
            )
            self._last_success = started.isoformat()
            status.update({"state": "ok", "handled": handled, "lastError": None})
        except Exception as exc:  # noqa: BLE001 - keep the add-on running
            logger.error("Gmail import failed: %s", exc, exc_info=True)
            status.update({"state": "error", "handled": 0, "lastError": str(exc)})
        status["lastSuccessAt"] = self._last_success
        status["pendingReceipts"] = len(self.importer.state.data["pending_receipts"])
        status["recentActions"] = list(self.importer.recent_actions)
        self._bridge.publish_gmail_status(status)


def do_sync(client: WalletApiClient, bridge: WalletMqttBridge, config: dict, trigger: str, last_successful_sync_at):
    started_at = datetime.now(timezone.utc).isoformat()
    metadata = {}

    try:
        logger.info("Running Wallet sync triggered by %s", trigger)

        if "accounts" in config["publish"]:
            accounts_response = client.fetch_accounts()
            bridge.publish_accounts(accounts_response.payload)
            summaries, complete = _build_account_summaries(client, accounts_response.payload, config.get("balance_overrides", []))
            bridge.publish_account_entities(summaries, remove_stale=complete)
            metadata = accounts_response.metadata

        if "recent_transactions" in config["publish"]:
            transactions_response = client.fetch_recent_transactions()
            bridge.publish_transactions(transactions_response.payload)
            metadata = transactions_response.metadata

        completed_at = datetime.now(timezone.utc)

        if "status" in config["publish"]:
            bridge.publish_status_success(
                {
                    "trigger": trigger,
                    "state": "online",
                    "lastAttemptedSyncAt": started_at,
                    "lastSuccessfulSyncAt": completed_at.isoformat(),
                    "lastError": None,
                    "lastDataChangeAt": metadata.get("lastDataChangeAt"),
                    "lastDataChangeRevision": metadata.get("lastDataChangeRevision"),
                    "syncInProgress": metadata.get("syncInProgress"),
                    "rateLimitRemaining": metadata.get("rateLimitRemaining"),
                    "rateLimitLimit": metadata.get("rateLimitLimit"),
                }
            )
        return completed_at
    except Exception as exc:
        logger.error("Wallet sync failed: %s", exc, exc_info=True)
        if "status" in config["publish"]:
            bridge.publish_status_error(
                {
                    "trigger": trigger,
                    "state": "offline",
                    "lastAttemptedSyncAt": started_at,
                    "lastSuccessfulSyncAt": last_successful_sync_at.isoformat() if last_successful_sync_at else None,
                    "lastError": str(exc),
                }
            )
        return last_successful_sync_at


def _build_account_summaries(client: WalletApiClient, accounts_payload: dict, balance_overrides: list[dict]) -> tuple[list[dict], bool]:
    """Return the summaries and whether every account succeeded."""
    account_summaries = []
    complete = True

    for account in accounts_payload.get("accounts", []):
        account_id = account.get("id")
        if not account_id:
            continue

        try:
            account_summaries.append(_build_account_summary(client, account, accounts_payload, balance_overrides))
        except Exception as exc:
            logger.error("Failed to build summary for account %s: %s", account.get("name") or account_id, exc, exc_info=True)
            complete = False

    return account_summaries, complete


def _build_account_summary(client: WalletApiClient, account: dict, accounts_payload: dict, balance_overrides: list[dict]) -> dict:
    account_id = account["id"]
    balance_override = _find_balance_override(account, balance_overrides)
    wallet_balance = _dict(account.get("balance"))
    records = []
    balance = None
    balance_source = "unknown"
    balance_as_of = None

    if balance_override:
        records = client.fetch_account_records(account_id, balance_override["as_of"]).payload.get("records", [])
        balance = balance_override["starting_balance"] + sum(_record_amount(record) for record in _records_after(records, balance_override["as_of"]))
        balance_source = "override"
        balance_as_of = balance_override["as_of"]
    elif isinstance(wallet_balance.get("rawCurrentBalance"), (int, float)):
        # rawCurrentBalance is the signed ledger balance (negative = owed on a credit card).
        balance = float(wallet_balance["rawCurrentBalance"])
        balance_source = "wallet"
    else:
        history_start = _account_history_start(account)
        records = client.fetch_account_records(account_id, history_start).payload.get("records", [])
        initial_balance = _get_initial_balance_value(account)
        if initial_balance is not None or records:
            balance = (initial_balance or 0.0) + sum(_record_amount(record) for record in records)
            balance_source = "derived"

    currency_code = account.get("currencyCode") or wallet_balance.get("currencyCode") or _get_currency_code(account, records)
    record_stats = _dict(account.get("recordStats"))

    friendly_name = account.get("name") or account_id
    return {
        # Keyed on the account id only, so renaming an account in Wallet keeps the same HA entities.
        "id": account_id,
        "slug": _slugify(account_id),
        "friendlyName": friendly_name,
        "accountType": account.get("accountType"),
        "archived": bool(account.get("archived")),
        "excludeFromStats": bool(account.get("excludeFromStats")),
        "recordCount": record_stats.get("recordCount", len(records)),
        "lastRecordDate": _dict(record_stats.get("recordDate")).get("max") or _max_record_date(records),
        "balance": round(balance, 2) if balance is not None else None,
        "currencyCode": currency_code,
        "balanceSource": balance_source,
        "balanceAsOf": balance_as_of,
        "availableCredit": wallet_balance.get("availableCredit"),
        "creditLimit": wallet_balance.get("creditLimit"),
        "fetchedAt": accounts_payload.get("fetchedAt"),
    }


def _get_initial_balance_value(account: dict) -> float | None:
    for key in ("initialBalance", "initialBaseBalance"):
        value = _dict(account.get(key)).get("value")
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _account_history_start(account: dict) -> str | None:
    return _dict(_dict(account.get("recordStats")).get("recordDate")).get("min")


def _find_balance_override(account: dict, balance_overrides: list[dict]) -> dict | None:
    account_id = account.get("id")
    account_name = account.get("name")

    for item in balance_overrides:
        if item.get("account_id") and item["account_id"] == account_id:
            return item
        if item.get("account_name") and item["account_name"] == account_name:
            return item

    return None


def _get_currency_code(account: dict, records: list[dict]) -> str | None:
    for key in ("initialBalance", "initialBaseBalance"):
        value = _dict(account.get(key)).get("currencyCode")
        if value:
            return value

    for record in records:
        value = _dict(record.get("amount")).get("currencyCode")
        if value:
            return value

    return None


def _record_amount(record: dict) -> float:
    value = _dict(record.get("amount")).get("value")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _records_after(records: list[dict], as_of: str) -> list[dict]:
    cutoff = parse_timestamp(as_of)
    result = []
    for record in records:
        record_date = record.get("recordDate")
        if not record_date:
            continue
        try:
            if parse_timestamp(record_date) > cutoff:
                result.append(record)
        except ValueError:
            logger.warning("Skipping record %s with unparseable recordDate %r", record.get("id"), record_date)
    return result


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _max_record_date(records: list[dict]) -> str | None:
    values = [record.get("recordDate") for record in records if record.get("recordDate")]
    return max(values) if values else None


def _slugify(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return normalized or "account"


if __name__ == "__main__":
    main()
