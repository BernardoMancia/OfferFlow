from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

import httpx
from bs4 import BeautifulSoup

from config import settings
from database.logger import get_logger
from scrapers.base import BaseScraper, ScrapedOffer, parse_brl_price

logger = get_logger("scrapers.promobit")

PROMOBIT_URLS = [
    "https://www.promobit.com.br/promocoes/recentes/",
    "https://www.promobit.com.br/promocoes/smartphones-tablets-e-telefones/",
    "https://www.promobit.com.br/promocoes/informatica/",
    "https://www.promobit.com.br/promocoes/eletronicos-audio-e-video/",
    "https://www.promobit.com.br/promocoes/games/",
    "https://www.promobit.com.br/promocoes/brinquedos-e-hobbies/",
    "https://www.promobit.com.br/promocoes/livros-ebooks-e-ereaders/",
    "https://www.promobit.com.br/promocoes/eletrodomesticos/",
    "https://www.promobit.com.br/promocoes/eletroportateis/",
    "https://www.promobit.com.br/promocoes/casa-e-construcao/",
    "https://www.promobit.com.br/promocoes/ferramentas-e-jardim/",
    "https://www.promobit.com.br/promocoes/moda-e-calcados-masculinos/",
    "https://www.promobit.com.br/promocoes/moda-e-calcados-femininos/",
    "https://www.promobit.com.br/promocoes/relogios-e-joias/",
    "https://www.promobit.com.br/promocoes/perfumes-e-beleza/",
    "https://www.promobit.com.br/promocoes/esporte-e-lazer/",
    "https://www.promobit.com.br/promocoes/petshop/",
    "https://www.promobit.com.br/promocoes/bebes-e-criancas/",
]

_PROMOBIT_CURSOR = 0


def _is_promobit_ml_item(item: Dict[str, Any]) -> bool:
    store_domain = str(
        item.get("storeDomain") or item.get("store_domain") or ""
    ).strip().lower()
    store_name = str(
        item.get("storeName")
        or item.get("store_name")
        or item.get("store")
        or ""
    ).strip().lower()
    if "mercadolivre" in store_domain or "mercadolibre" in store_domain:
        return True
    if "mercado livre" in store_name or "mercadolivre" in store_name:
        return True
    if not store_domain and not store_name:
        return True
    return False


def _extract_promobit_offers_from_json(
    node: Any, collected: List[Dict[str, Any]]
) -> None:
    if isinstance(node, dict):
        title = (
            node.get("offerTitle")
            or node.get("offer_title")
            or node.get("title")
        )
        price = (
            node.get("offerPrice")
            or node.get("offer_price")
            or node.get("price")
        )
        if title and price is not None and isinstance(title, str) and len(title) > 5:
            collected.append(node)
        for v in node.values():
            _extract_promobit_offers_from_json(v, collected)
    elif isinstance(node, list):
        for item in node:
            _extract_promobit_offers_from_json(item, collected)


def parse_promobit_html(
    html_content: str,
    ml_only: Optional[bool] = None,
) -> List[ScrapedOffer]:
    enforce_ml = settings.ml_only_mode if ml_only is None else ml_only
    soup = BeautifulSoup(html_content, "lxml")
    offers: List[ScrapedOffer] = []
    seen: set[str] = set()

    next_script = soup.find("script", id="__NEXT_DATA__")
    if next_script and next_script.string:
        try:
            data = json.loads(next_script.string)
            raw_items: List[Dict[str, Any]] = []
            _extract_promobit_offers_from_json(data, raw_items)

            for item in raw_items:
                if item.get("offerPriceType") == "STARTING_AT":
                    continue
                status_name = str(item.get("offerStatusName") or "").upper()
                if "EXPIRED" in status_name or "INACTIVE" in status_name:
                    continue
                if enforce_ml and not _is_promobit_ml_item(item):
                    continue

                title = str(
                    item.get("offerTitle")
                    or item.get("offer_title")
                    or item.get("title")
                    or ""
                ).strip()
                price = parse_brl_price(
                    item.get("offerPrice")
                    or item.get("offer_price")
                    or item.get("price")
                )
                if not title or not price or price <= 0.5:
                    continue

                raw_old = (
                    item.get("offerOldPrice")
                    or item.get("offer_old_price")
                    or item.get("oldPrice")
                    or item.get("original_price")
                )
                old_price = parse_brl_price(raw_old)
                if old_price and old_price <= price:
                    old_price = None

                disc_pct = int(float(item.get("offerDiscontPercentage") or 0))

                offer_id = item.get("offerId") or item.get("offer_id")
                slug = item.get("offerSlug") or item.get("offer_slug") or item.get("slug")

                if offer_id:
                    out_url = f"https://www.promobit.com.br/Redirect/to/{offer_id}/"
                else:
                    out_url = (
                        item.get("offer_url")
                        or item.get("store_url")
                        or item.get("url")
                        or (
                            f"https://www.promobit.com.br/oferta/{slug}"
                            if slug
                            else None
                        )
                    )
                if not out_url:
                    continue

                out_url = str(out_url).strip()
                if out_url.startswith("/"):
                    out_url = f"https://www.promobit.com.br{out_url}"
                if out_url in seen:
                    continue

                coupon = (
                    item.get("offerCoupon")
                    or item.get("offer_coupon")
                    or item.get("coupon")
                    or item.get("coupon_code")
                )
                img = (
                    item.get("offerPhoto")
                    or item.get("offer_photo")
                    or item.get("photo")
                    or item.get("image")
                )
                if isinstance(img, str):
                    if img.startswith("//"):
                        img = f"https:{img}"
                    elif img.startswith("/"):
                        img = f"https://i.promobit.com.br/268{img}"

                store = str(
                    item.get("storeName")
                    or item.get("store_name")
                    or item.get("store")
                    or "Mercado Livre"
                )

                seen.add(out_url)
                offers.append(
                    ScrapedOffer(
                        title=title,
                        price=price,
                        original_price=old_price,
                        discount_pct=disc_pct,
                        coupon=str(coupon).strip() if coupon else None,
                        url=out_url,
                        image_url=str(img) if img else None,
                        store=store,
                        source="promobit",
                    )
                )
        except Exception as exc:
            logger.debug(f"Falha ao ler __NEXT_DATA__ do Promobit: {exc}")

    return offers


class PromobitScraper(BaseScraper):
    def __init__(
        self,
        urls_per_cycle: int = 6,
        timeout: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        super().__init__(timeout=timeout, max_retries=max_retries)
        self.urls_per_cycle = max(1, urls_per_cycle)

    def _next_urls_batch(self) -> List[str]:
        global _PROMOBIT_CURSOR
        total = len(PROMOBIT_URLS)
        if total <= self.urls_per_cycle:
            return list(PROMOBIT_URLS)
        batch = [
            PROMOBIT_URLS[(_PROMOBIT_CURSOR + i) % total]
            for i in range(self.urls_per_cycle)
        ]
        _PROMOBIT_CURSOR = (_PROMOBIT_CURSOR + self.urls_per_cycle) % total
        return batch

    async def fetch_offers(self) -> List[ScrapedOffer]:
        all_offers: List[ScrapedOffer] = []
        seen_urls: set[str] = set()
        batch = self._next_urls_batch()
        async with httpx.AsyncClient(follow_redirects=True, timeout=self.timeout) as client:
            for url in batch:
                html_text = await self.fetch_text(url, client=client)
                if not html_text:
                    continue
                offers = parse_promobit_html(html_text, ml_only=settings.ml_only_mode)
                for item in offers:
                    if item.url not in seen_urls:
                        seen_urls.add(item.url)
                        all_offers.append(item)
                await asyncio.sleep(0.25)
        if all_offers:
            logger.info(
                f"[Promobit] {len(all_offers)} ofertas Mercado Livre únicas coletadas ({len(batch)} rotas)."
            )
        else:
            logger.info("[Promobit] Nenhuma oferta Mercado Livre coletada neste ciclo.")
        return all_offers
