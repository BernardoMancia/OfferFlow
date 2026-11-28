from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Sequence

import httpx
from bs4 import BeautifulSoup

from database.logger import get_logger
from scrapers.base import BaseScraper, ScrapedOffer, parse_brl_price

logger = get_logger("scrapers.pechinchou")

PECHINCHOU_API_URL = (
    "https://admin2.pechinchou.com.br/api/v2/produto/"
    "listar_produtos_por_opcao_cliente_v3/store/mercado-livre/"
    "?hide_closed=true&page={page}"
)
PECHINCHOU_STORE_HTML_URL = "https://pechinchou.com.br/lojas/mercado-livre"

_CLOSED_STATUSES = {"CLOSED", "EXPIRED", "INACTIVE", "REMOVED", "DELETED"}


def _is_ml_pechinchou_item(item: Dict[str, Any], target_url: str) -> bool:
    store = item.get("store")
    if isinstance(store, dict):
        slug = str(store.get("slug") or "").lower()
        name = str(store.get("name") or "").lower()
        slug_url = str(store.get("slug_url") or "").lower()
        if (
            slug == "mercado-livre"
            or "mercado livre" in name
            or "mercadolivre" in slug_url
        ):
            return True
        if slug or name:
            return False
    low_url = target_url.lower()
    return (
        "mercadolivre.com" in low_url
        or "mercadolibre.com" in low_url
        or "meli.la/" in low_url
    )


def parse_pechinchou_items(items: Sequence[Dict[str, Any]]) -> List[ScrapedOffer]:
    offers: List[ScrapedOffer] = []
    seen_urls: set[str] = set()

    for item in items:
        if not isinstance(item, dict):
            continue

        status = str(item.get("status") or "").strip().upper()
        if status in _CLOSED_STATUSES or item.get("closed") is True or item.get("is_closed") is True:
            continue

        raw_url = str(item.get("long_url") or item.get("short_url") or item.get("url") or "").strip()
        if not raw_url.startswith("http") or raw_url in seen_urls:
            continue

        if not _is_ml_pechinchou_item(item, raw_url):
            continue

        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
        if len(title) < 4:
            continue

        price = parse_brl_price(item.get("price"))
        if not price or price <= 0.5:
            continue

        old_price = parse_brl_price(item.get("old_price"))
        if old_price and old_price <= price:
            old_price = None

        coupon = None
        coupons_raw = item.get("coupons")
        if isinstance(coupons_raw, list):
            for c_item in coupons_raw:
                c_str = (
                    str(c_item.get("code") or c_item.get("name") or "").strip()
                    if isinstance(c_item, dict)
                    else str(c_item or "").strip()
                )
                if c_str and len(c_str) >= 3:
                    coupon = c_str
                    break
        if not coupon:
            dc = str(item.get("discount_coupon") or "").strip()
            if dc and len(dc) >= 3:
                coupon = dc

        image_url = None
        raw_img = str(item.get("image") or "").strip()
        if raw_img.startswith("http"):
            image_url = raw_img

        freight_text = str(item.get("freight") or "").lower()
        is_full = "full" in freight_text

        seen_urls.add(raw_url)
        offers.append(
            ScrapedOffer(
                title=title,
                price=price,
                original_price=old_price,
                coupon=coupon,
                url=raw_url,
                image_url=image_url,
                store="Mercado Livre",
                is_full=is_full,
                source="pechinchou",
            )
        )

    return offers


def parse_pechinchou_html(html_content: str) -> List[ScrapedOffer]:
    soup = BeautifulSoup(html_content, "lxml")
    next_script = soup.find("script", id="__NEXT_DATA__")
    if not next_script or not next_script.string:
        return []
    try:
        data = json.loads(next_script.string)
    except Exception:
        return []

    page_props = data.get("props", {}).get("pageProps", {})
    if not isinstance(page_props, dict):
        return []

    raw_items: List[Dict[str, Any]] = []
    for key in ("products", "promos"):
        node = page_props.get(key)
        if isinstance(node, dict) and isinstance(node.get("results"), list):
            raw_items.extend(node["results"])
        elif isinstance(node, list):
            raw_items.extend(node)

    return parse_pechinchou_items(raw_items)


class PechinchouScraper(BaseScraper):
    def __init__(self, pages: int = 3, timeout: float = 15.0, max_retries: int = 2) -> None:
        super().__init__(timeout=timeout, max_retries=max_retries)
        self.pages = max(1, pages)

    async def fetch_offers(self) -> List[ScrapedOffer]:
        all_offers: List[ScrapedOffer] = []
        seen_urls: set[str] = set()

        async with httpx.AsyncClient(follow_redirects=True, timeout=self.timeout) as client:
            api_ok = False
            for page in range(1, self.pages + 1):
                url = PECHINCHOU_API_URL.format(page=page)
                try:
                    resp = await client.get(
                        url,
                        headers={
                            "User-Agent": self.build_headers()["User-Agent"],
                            "Accept": "application/json, text/plain, */*",
                            "Accept-Language": "pt-BR,pt;q=0.9",
                        },
                    )
                    if resp.status_code != 200:
                        if resp.status_code in (403, 429):
                            break
                        continue
                    payload = resp.json()
                    results = payload.get("results") if isinstance(payload, dict) else None
                    if not isinstance(results, list) or not results:
                        break
                    api_ok = True
                    for item in parse_pechinchou_items(results):
                        if item.url not in seen_urls:
                            seen_urls.add(item.url)
                            all_offers.append(item)
                    if not payload.get("next"):
                        break
                except Exception as exc:
                    logger.debug(f"[Pechinchou] Falha na página {page} da API: {exc}")
                    break
                await asyncio.sleep(0.2)

            if not api_ok:
                html_text = await self.fetch_text(PECHINCHOU_STORE_HTML_URL, client=client)
                if html_text:
                    for item in parse_pechinchou_html(html_text):
                        if item.url not in seen_urls:
                            seen_urls.add(item.url)
                            all_offers.append(item)

        logger.info(f"[Pechinchou] {len(all_offers)} ofertas Mercado Livre coletadas.")
        return all_offers
