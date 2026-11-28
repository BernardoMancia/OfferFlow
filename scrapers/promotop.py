from __future__ import annotations

import asyncio
import re
from typing import List, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup, Tag

from database.logger import get_logger
from scrapers.base import BaseScraper, ScrapedOffer, parse_brl_price

logger = get_logger("scrapers.promotop")

PROMOTOP_URLS = [
    "https://promotop.net/loja/mercado-livre/",
    "https://promotop.net/loja/mercado-livre?page=2",
]

_COUPON_STOPWORDS = {
    "MENOR",
    "PRECO",
    "OFERTA",
    "PEGAR",
    "MERCADO",
    "LIVRE",
    "PARCELADO",
    "AVISTA",
    "GRATIS",
    "FRETE",
    "CUPOM",
    "DESCONTO",
    "MELHOR",
    "HOJE",
    "LOJA",
}


def _normalize_promotop_image(raw_src: str) -> Optional[str]:
    src = (raw_src or "").strip()
    if not src or "logo-mercado-livre" in src.lower() or "/stores/" in src.lower():
        return None
    if "/api/img" in src:
        qs = parse_qs(urlparse(src).query)
        inner = (qs.get("src") or [""])[0]
        if inner:
            decoded = unquote(inner).strip()
            if decoded.startswith("http"):
                return decoded
            if decoded.startswith("/"):
                return f"https://promotop.net{decoded}"
    if src.startswith("http"):
        return src
    if src.startswith("/"):
        return f"https://promotop.net{src}"
    return None


def _extract_promotop_title(card: Tag) -> str:
    for sel in ("h2", "h3", "h4"):
        el = card.select_one(sel)
        if el:
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if len(txt) >= 5:
                return txt

    best = ""
    for a_el in card.select("a[href]"):
        href = str(a_el.get("href") or "")
        if "/loja/" in href or "/ir/" in href or "#comentarios" in href:
            continue
        txt = re.sub(r"\s+", " ", a_el.get_text(" ", strip=True)).strip()
        if len(txt) > len(best) and not txt.isdigit():
            best = txt
    return best


def _extract_promotop_coupon(card: Tag, title: str) -> Optional[str]:
    for sel in ("[class*='coupon']", "[class*='cupom']", "code", "[data-coupon]"):
        el = card.select_one(sel)
        if el:
            cand = str(el.get("data-coupon") or el.get_text(" ", strip=True)).strip()
            cand = re.sub(r"^cupom\s*[:\-]?\s*", "", cand, flags=re.I).strip()
            if re.fullmatch(r"[A-Z0-9_-]{4,20}", cand) and cand not in _COUPON_STOPWORDS:
                return cand

    title_upper = title.upper()
    for token_el in card.select("span, button, strong, div"):
        if token_el.find(["a", "img", "h2", "h3"]):
            continue
        txt = token_el.get_text(" ", strip=True).strip()
        if (
            re.fullmatch(r"[A-Z0-9]{5,18}", txt)
            and any(ch.isalpha() for ch in txt)
            and txt not in _COUPON_STOPWORDS
            and txt not in title_upper
        ):
            return txt
    return None


def parse_promotop_html(html_content: str) -> List[ScrapedOffer]:
    soup = BeautifulSoup(html_content, "lxml")
    offers: List[ScrapedOffer] = []
    seen_urls: set[str] = set()

    cards = soup.select("article")
    if not cards:
        seen_cards: set[int] = set()
        for ir_a in soup.select("a[href*='/ir/']"):
            parent = ir_a.find_parent(["article", "li", "div"])
            if parent and id(parent) not in seen_cards:
                seen_cards.add(id(parent))
                cards.append(parent)

    for card in cards:
        ir_link = card.select_one("a[href*='/ir/']")
        if not ir_link or not ir_link.get("href"):
            continue

        href = str(ir_link.get("href")).strip()
        if href.startswith("/"):
            href = f"https://promotop.net{href}"
        elif href.startswith("https://www.promotop.net"):
            href = href.replace("https://www.promotop.net", "https://promotop.net", 1)
        if not href.startswith("http") or href in seen_urls:
            continue

        title = _extract_promotop_title(card)
        if not title or len(title) < 5:
            continue
        if re.search(r"^\s*cupom\s+mercado\s+livre\b", title, re.I):
            continue

        card_text = card.get_text(" ", strip=True)
        prices_found = re.findall(
            r"R\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)",
            card_text,
        )
        if not prices_found:
            continue

        parsed_prices = [p for p in (parse_brl_price(raw) for raw in prices_found) if p and p > 0.5]
        if not parsed_prices:
            continue

        price = parsed_prices[0]
        original_price = None
        if len(parsed_prices) >= 2:
            low_p = min(parsed_prices[0], parsed_prices[1])
            high_p = max(parsed_prices[0], parsed_prices[1])
            if high_p > low_p * 1.03:
                price = low_p
                original_price = high_p

        coupon = _extract_promotop_coupon(card, title)

        image_url = None
        for img in card.select("img"):
            raw_src = str(img.get("src") or img.get("data-src") or "").strip()
            norm_img = _normalize_promotop_image(raw_src)
            if norm_img:
                image_url = norm_img
                break

        seen_urls.add(href)
        offers.append(
            ScrapedOffer(
                title=title,
                price=price,
                original_price=original_price,
                coupon=coupon,
                url=href,
                image_url=image_url,
                store="Mercado Livre",
                source="promotop",
            )
        )

    return offers


class PromotopScraper(BaseScraper):
    def __init__(self, timeout: float = 15.0, max_retries: int = 2) -> None:
        super().__init__(timeout=timeout, max_retries=max_retries)

    async def fetch_offers(self) -> List[ScrapedOffer]:
        all_offers: List[ScrapedOffer] = []
        seen_urls: set[str] = set()

        async with httpx.AsyncClient(follow_redirects=True, timeout=self.timeout) as client:
            for url in PROMOTOP_URLS:
                html_text = await self.fetch_text(url, client=client)
                if not html_text:
                    break
                for item in parse_promotop_html(html_text):
                    if item.url not in seen_urls:
                        seen_urls.add(item.url)
                        all_offers.append(item)
                await asyncio.sleep(0.25)

        logger.info(f"[Promotop] {len(all_offers)} ofertas Mercado Livre coletadas.")
        return all_offers
