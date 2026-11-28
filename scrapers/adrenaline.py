from __future__ import annotations

import asyncio
import re
from typing import Dict, List, Optional

import httpx
from bs4 import BeautifulSoup

from database.logger import get_logger
from scrapers.base import BaseScraper, ScrapedOffer, parse_brl_price
from scrapers.hardmob import (
    _COUPON_RE,
    _COUPON_STOPWORDS,
    _ML_TEXT_URL_RE,
    _extract_price_from_text,
    _is_valid_ml_outbound_link,
    clean_hardmob_title,
    is_hardmob_ml_title,
)

logger = get_logger("scrapers.adrenaline")

ADRENALINE_FORUM_URLS = [
    "https://forum.adrenaline.com.br/forums/for-sale.221/",
    "https://forum.adrenaline.com.br/forums/for-sale.221/page-2",
]


def _extract_adrenaline_price(title: str, post_text: str) -> Optional[float]:
    direct = _extract_price_from_text(title)
    if direct:
        return direct
    m_tail = re.search(
        r"[-–]\s*(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2})\s*$",
        title.strip(),
    )
    if m_tail:
        val = parse_brl_price(m_tail.group(1))
        if val:
            return val
    return _extract_price_from_text(post_text)


def _clean_adrenaline_title(raw_title: str) -> str:
    cleaned = clean_hardmob_title(raw_title)
    cleaned = re.sub(
        r"\s*[-–]\s*\d{1,3}(?:\.\d{3})*,\d{2}\s*$",
        "",
        cleaned,
    ).strip(" -:|,")
    return cleaned


def parse_adrenaline_forum_html(html_content: str) -> List[Dict[str, str]]:
    soup = BeautifulSoup(html_content, "lxml")
    threads: List[Dict[str, str]] = []
    seen_urls: set[str] = set()

    for a_el in soup.select(".structItem-title a[href*='/threads/']"):
        raw_title = re.sub(r"\s+", " ", a_el.get_text(" ", strip=True)).strip()
        if not is_hardmob_ml_title(raw_title):
            continue
        if re.search(r"\bcupons?\b", raw_title, re.I) and not re.search(r"\d,\d{2}|r\$", raw_title, re.I):
            continue

        href = str(a_el.get("href") or "").strip()
        if not href:
            continue
        full_url = (
            href
            if href.startswith("http")
            else f"https://forum.adrenaline.com.br{href}"
        )
        full_url = full_url.split("?")[0].split("#")[0]
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        threads.append({"title": raw_title, "url": full_url})

    return threads


def parse_adrenaline_thread_html(
    thread_title: str,
    html_content: str,
) -> Optional[ScrapedOffer]:
    soup = BeautifulSoup(html_content, "lxml")
    first_post = (
        soup.select_one("article.message .bbWrapper")
        or soup.select_one("article.message")
    )
    if not first_post:
        return None

    ml_url = None
    for a_el in first_post.select("a[href]"):
        href = str(a_el.get("href") or "").strip()
        if _is_valid_ml_outbound_link(href):
            ml_url = href
            break

    post_text = first_post.get_text(" ", strip=True)
    if not ml_url:
        for match in _ML_TEXT_URL_RE.finditer(post_text):
            cand = match.group(0).rstrip(".,);]")
            if _is_valid_ml_outbound_link(cand):
                ml_url = cand
                break

    if not ml_url:
        return None

    price = _extract_adrenaline_price(thread_title, post_text)
    if not price or price <= 0.5:
        return None

    clean_title = _clean_adrenaline_title(thread_title)
    if len(clean_title) < 4:
        return None

    coupon = None
    m_coupon = _COUPON_RE.search(post_text)
    if m_coupon:
        cand = m_coupon.group(1).upper()
        if cand not in _COUPON_STOPWORDS:
            coupon = cand

    image_url = None
    for img in first_post.select("img[src]"):
        src = str(img.get("src") or "").strip()
        low_src = src.lower()
        if (
            src.startswith("http")
            and "adrenaline.com.br" not in low_src
            and "avatar" not in low_src
            and "smilie" not in low_src
        ):
            image_url = src
            break

    return ScrapedOffer(
        title=clean_title,
        price=price,
        coupon=coupon,
        url=ml_url,
        image_url=image_url,
        store="Mercado Livre",
        source="adrenaline",
    )


class AdrenalineScraper(BaseScraper):
    def __init__(
        self,
        max_threads: int = 10,
        timeout: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        super().__init__(timeout=timeout, max_retries=max_retries)
        self.max_threads = max_threads

    async def fetch_offers(self) -> List[ScrapedOffer]:
        thread_candidates: List[Dict[str, str]] = []
        seen_threads: set[str] = set()

        async with httpx.AsyncClient(follow_redirects=True, timeout=self.timeout) as client:
            for forum_url in ADRENALINE_FORUM_URLS:
                html_text = await self.fetch_text(forum_url, client=client)
                if not html_text:
                    break
                for th in parse_adrenaline_forum_html(html_text):
                    if th["url"] not in seen_threads:
                        seen_threads.add(th["url"])
                        thread_candidates.append(th)
                await asyncio.sleep(0.25)

            offers: List[ScrapedOffer] = []
            seen_ml_urls: set[str] = set()
            for th in thread_candidates[: self.max_threads]:
                th_html = await self.fetch_text(th["url"], client=client)
                if not th_html:
                    continue
                offer = parse_adrenaline_thread_html(th["title"], th_html)
                if offer:
                    clean_key = offer.url.split("?")[0].split("#")[0]
                    if clean_key not in seen_ml_urls:
                        seen_ml_urls.add(clean_key)
                        offers.append(offer)
                await asyncio.sleep(0.25)

        logger.info(
            f"[Adrenaline] {len(offers)} ofertas Mercado Livre extraídas de {min(len(thread_candidates), self.max_threads)} tópicos."
        )
        return offers
