"""Long polling, когда бот подключён к сайту обращений."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from maxbot.max_api import MaxClient
from maxbot.notify_text import deliver_outbox
from maxbot.site_client import SiteClient
from maxbot.site_dialog import SiteDialog
from maxbot.dialog_store import DialogStore
from maxbot.webhook import UPDATE_TYPES, MaxMessenger

logger = logging.getLogger("maxbot")


def run_site_bot(settings) -> None:
    Path("data").mkdir(exist_ok=True)
    client = MaxClient(settings.max_bot_token, settings.max_api_base)
    site = SiteClient(settings.appeals_root)
    dialog = SiteDialog(site, DialogStore("data/site_dialog.db"), MaxMessenger(client))
    logger.info("site bridge on, long polling")
    marker = None
    try:
        while True:
            try:
                page = client.get_updates(marker=marker, timeout=30, types=UPDATE_TYPES)
            except Exception:
                logger.exception("updates failed")
                time.sleep(2)
                continue
            marker = page.get("marker", marker)
            for update in page.get("updates") or []:
                try:
                    dialog.handle(update)
                except Exception:
                    logger.exception("update failed")
            try:
                deliver_outbox(site, dialog.messenger)
            except Exception:
                logger.exception("outbox failed")
    finally:
        site.close()
