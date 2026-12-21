"""Send Home Assistant notifications through the Supervisor's Core API proxy."""

from __future__ import annotations

import logging
import os

import requests

logger = logging.getLogger(__name__)


class HomeAssistantNotifier:
    def __init__(self, notify_service: str | None = None) -> None:
        self._token = os.environ.get("SUPERVISOR_TOKEN")
        self._notify_service = (notify_service or "").strip() or None
        if not self._token:
            logger.info("No SUPERVISOR_TOKEN; Home Assistant notifications will only be logged")

    def notify(self, title: str, message: str) -> None:
        if not self._token:
            return
        self._call("persistent_notification", "create", {"title": title, "message": message})
        if self._notify_service:
            domain, _, service = self._notify_service.partition(".")
            if domain and service:
                self._call(domain, service, {"title": title, "message": message})

    def _call(self, domain: str, service: str, data: dict) -> None:
        response = requests.post(
            f"http://supervisor/core/api/services/{domain}/{service}",
            headers={"Authorization": f"Bearer {self._token}"},
            json=data,
            timeout=10,
        )
        response.raise_for_status()
