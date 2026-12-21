from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import requests


class WalletApiError(RuntimeError):
    pass


@dataclass
class WalletResponse:
    payload: dict
    metadata: dict


class WalletApiClient:
    def __init__(self, token: str, recent_transactions_limit: int) -> None:
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            }
        )
        self._base_url = "https://rest.budgetbakers.com/wallet/v1/api"
        self._recent_transactions_limit = recent_transactions_limit

    def fetch_accounts(self) -> WalletResponse:
        accounts = []
        offset = 0
        metadata = None

        while True:
            response = self._session.get(
                f"{self._base_url}/accounts",
                params={"limit": 200, "offset": offset, "agentHints": "true"},
                timeout=30,
            )
            response.raise_for_status()
            data = response.json()
            accounts.extend(data.get("accounts", []))
            metadata = self._metadata_from_response(response)

            next_offset = data.get("nextOffset")
            if next_offset is None:
                break

            offset = int(next_offset)

        return WalletResponse(
            payload={
                "accounts": accounts,
                "fetchedAt": _utc_now(),
                "metadata": metadata,
            },
            metadata=metadata or {},
        )

    def fetch_recent_transactions(self) -> WalletResponse:
        response = self._session.get(
            f"{self._base_url}/records",
            params={"limit": self._recent_transactions_limit, "agentHints": "true"},
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        metadata = self._metadata_from_response(response)

        return WalletResponse(
            payload={
                "records": data.get("records", []),
                "fetchedAt": _utc_now(),
                "metadata": metadata,
            },
            metadata=metadata,
        )

    def fetch_account_records(self, account_id: str, start_record_date: str | None = None) -> WalletResponse:
        records = []
        metadata = None

        for params in self._account_record_queries(account_id, start_record_date):
            offset = 0

            while True:
                response = self._session.get(
                    f"{self._base_url}/records",
                    params=params
                    + [
                        ("limit", "200"),
                        ("offset", str(offset)),
                        ("agentHints", "true"),
                    ],
                    timeout=30,
                )
                response.raise_for_status()
                data = response.json()
                records.extend(data.get("records", []))
                metadata = self._metadata_from_response(response)

                next_offset = data.get("nextOffset")
                if next_offset is None:
                    break

                offset = int(next_offset)

        return WalletResponse(
            payload={
                "records": records,
                "fetchedAt": _utc_now(),
                "metadata": metadata,
            },
            metadata=metadata or {},
        )

    def create_records(self, records: list[dict]) -> list[dict]:
        return self._write("POST", "/records", records)

    def patch_records(self, records: list[dict]) -> list[dict]:
        return self._write("PATCH", "/records", records)

    def delete_records(self, record_ids: list[str]) -> list[dict]:
        return self._write("DELETE", "/records", {"ids": record_ids})

    def fetch_categories(self) -> list[dict]:
        return self._fetch_all("/categories", "categories")

    def fetch_labels(self) -> list[dict]:
        return self._fetch_all("/labels", "labels")

    def fetch_standing_orders(self) -> list[dict]:
        return self._fetch_all("/standing-orders", "standingOrders")

    def _fetch_all(self, path: str, key: str) -> list[dict]:
        items = []
        offset = 0
        while True:
            response = self._session.get(
                f"{self._base_url}{path}", params={"limit": 200, "offset": offset}, timeout=30
            )
            response.raise_for_status()
            data = response.json()
            items.extend(data.get(key, []))
            next_offset = data.get("nextOffset")
            if next_offset is None:
                return items
            offset = int(next_offset)

    def _write(self, method: str, path: str, body) -> list[dict]:
        """Send a batch write; raise if any item failed, return the per-item results."""
        response = self._session.request(method, f"{self._base_url}{path}", json=body, timeout=30)
        if response.status_code >= 400:
            raise WalletApiError(f"{method} {path} failed with HTTP {response.status_code}: {response.text[:500]}")
        data = response.json()
        results = data.get("results", [])
        failed = [item for item in results if not item.get("success")]
        if failed:
            raise WalletApiError(f"{method} {path}: {len(failed)} item(s) failed: {failed}")
        return results

    def _account_record_queries(self, account_id: str, start_record_date: str | None) -> list[list[tuple[str, str]]]:
        base_params = [("accountId", account_id)]
        if not start_record_date:
            return [base_params]

        query_windows = []
        window_start = parse_timestamp(start_record_date).date()
        window_end = datetime.now(timezone.utc).date() + timedelta(days=1)

        while window_start < window_end:
            next_window_end = min(window_start + timedelta(days=370), window_end)
            query_windows.append(
                base_params
                + [
                    ("recordDate", f"gte.{window_start.isoformat()}"),
                    ("recordDate", f"lt.{next_window_end.isoformat()}"),
                ]
            )
            window_start = next_window_end

        return query_windows

    @staticmethod
    def _metadata_from_response(response: requests.Response) -> dict:
        return {
            "lastDataChangeAt": response.headers.get("X-Last-Data-Change-At"),
            "lastDataChangeRevision": response.headers.get("X-Last-Data-Change-Rev"),
            "syncInProgress": response.headers.get("X-Sync-In-Progress", "false").lower() == "true",
            "rateLimitRemaining": _to_int(response.headers.get("X-Ratelimit-Remaining")),
            "rateLimitLimit": _to_int(response.headers.get("X-Ratelimit-Limit")),
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO date or datetime into an aware UTC datetime (naive and date-only values are UTC)."""
    parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None
