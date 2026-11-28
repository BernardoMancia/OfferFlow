from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from affiliate.mercadolivre import is_monetized_ml_url
from config import BASE_DIR, Settings, settings
from database.db import DatabaseManager, db
from database.logger import get_logger
from whatsapp_bot.formatter import (
    format_whatsapp_offer_message,
    format_whatsapp_top5_summary,
)

logger = get_logger("whatsapp.client")
_SPAWNED_BRIDGE_PROC: Optional[subprocess.Popen[Any]] = None


class WhatsAppBridgeClient:
    def __init__(self, cfg: Settings = settings) -> None:
        self.cfg = cfg

    @property
    def base_url(self) -> str:
        return self.cfg.whatsapp_bridge_url.rstrip("/")

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.cfg.whatsapp_bridge_secret:
            headers["X-Bridge-Token"] = self.cfg.whatsapp_bridge_secret
        return headers

    async def get_health(self) -> Optional[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self.base_url}/health")
                if resp.status_code == 200:
                    return resp.json()
        except Exception:
            pass
        return None

    async def get_status(self) -> Optional[Dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(f"{self.base_url}/status", headers=self._headers())
                if resp.status_code == 200:
                    return resp.json()
        except Exception as exc:
            logger.debug(f"Falha ao consultar status do Bridge WhatsApp: {exc}")
        return None

    async def request_pairing_code(self, phone: str) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self.base_url}/pair",
                    headers=self._headers(),
                    json={"phone": phone},
                )
                return resp.json()
        except Exception as exc:
            return {"ok": False, "error": f"Bridge WhatsApp indisponível: {exc}"}

    async def trigger_auto_setup(self, force: bool = False) -> Dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=180.0) as client:
                resp = await client.post(
                    f"{self.base_url}/channels/auto-setup",
                    headers=self._headers(),
                    json={"force": bool(force)},
                )
                return resp.json()
        except Exception as exc:
            return {"ok": False, "error": f"Falha ao acionar auto-configuração WhatsApp: {exc}"}

    async def sync_channels_to_db(self, database: DatabaseManager = db) -> int:
        status = await self.get_status()
        if not status or not status.get("ok"):
            return 0
        channels_map = status.get("channels") or {}
        synced = 0
        for key, item in channels_map.items():
            if not isinstance(item, dict) or not item.get("jid"):
                continue
            ok = database.upsert_whatsapp_channel(
                category_key=str(key),
                jid=str(item["jid"]),
                invite_url=str(item.get("invite_url") or "") or None,
                photo_applied=bool(item.get("photo_applied")),
                welcomed=bool(item.get("welcomed")),
            )
            if ok:
                synced += 1
        return synced

    async def publish_offer(
        self,
        offer: Dict[str, Any],
        database: DatabaseManager = db,
    ) -> bool:
        if not self.cfg.whatsapp_enabled:
            return False

        aff_url = str(offer.get("affiliate_url") or "")
        if self.cfg.require_affiliate_link and not is_monetized_ml_url(aff_url):
            logger.warning("Publicação WhatsApp bloqueada: oferta sem link de afiliado ML.")
            return False

        hub_url = ""
        if self.cfg.whatsapp_channel_mode != "single_channel":
            hub_ch = database.get_whatsapp_channel("hub")
            hub_url = str(hub_ch.get("invite_url") or "") if hub_ch else ""
        text = format_whatsapp_offer_message(offer, hub_url=hub_url or None)
        topic_key = str(offer.get("topic_key") or "ofertas_bugs")
        image_url = str(offer.get("image_url") or "").strip()

        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                resp = await client.post(
                    f"{self.base_url}/publish",
                    headers=self._headers(),
                    json={
                        "category_key": topic_key,
                        "text": text,
                        "image_url": image_url,
                    },
                )
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("ok"):
                        srv_id = data.get("server_id") or "ok"
                        logger.info(
                            f"Oferta publicada no Canal WhatsApp [{data.get('category_key', topic_key)}] "
                            f"(foto={data.get('has_photo', False)}, server_id={srv_id}): {offer.get('title')}"
                        )
                        return True
                logger.warning(f"Falha ao publicar oferta no WhatsApp ({resp.status_code}): {resp.text[:200]}")
        except Exception as exc:
            logger.warning(f"Bridge WhatsApp inacessível ao publicar oferta: {exc}")
        return False

    async def publish_top5(self, offers: List[Dict[str, Any]]) -> bool:
        if not self.cfg.whatsapp_enabled or not offers:
            return False
        text = format_whatsapp_top5_summary(offers)
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(
                    f"{self.base_url}/publish-text",
                    headers=self._headers(),
                    json={"category_key": "hub", "text": text},
                )
                return resp.status_code == 200 and bool(resp.json().get("ok"))
        except Exception as exc:
            logger.debug(f"Falha ao publicar Top 5 no WhatsApp: {exc}")
            return False


async def ensure_local_bridge_running(cfg: Settings = settings) -> bool:
    global _SPAWNED_BRIDGE_PROC
    if not cfg.whatsapp_enabled:
        return False

    client = WhatsAppBridgeClient(cfg)
    if await client.get_health():
        return True

    if not cfg.whatsapp_auto_spawn:
        return False

    bridge_entry = Path(BASE_DIR) / "whatsapp_bridge" / "index.mjs"
    node_bin = shutil.which("node")
    if not bridge_entry.is_file() or not node_bin:
        logger.warning("Node.js ou whatsapp_bridge/index.mjs não encontrado para auto-inicialização.")
        return False

    if _SPAWNED_BRIDGE_PROC is not None and _SPAWNED_BRIDGE_PROC.poll() is None:
        return True

    try:
        _SPAWNED_BRIDGE_PROC = subprocess.Popen(
            [node_bin, str(bridge_entry)],
            cwd=str(bridge_entry.parent),
        )
        logger.info(f"Bridge WhatsApp iniciado automaticamente (pid={_SPAWNED_BRIDGE_PROC.pid}).")
        return True
    except Exception as exc:
        logger.error(f"Não foi possível iniciar Bridge WhatsApp automaticamente: {exc}")
        return False


whatsapp_client = WhatsAppBridgeClient(settings)
