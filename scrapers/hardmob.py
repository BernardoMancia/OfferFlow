from __future__ import annotations

import asyncio
import re
from typing import Dict, List, Optional

import httpx
from bs4 import BeautifulSoup

from database.logger import get_logger
from scrapers.base import BaseScraper, ScrapedOffer, parse_brl_price

logger = get_logger("scrapers.hardmob")

HARDMOB_FORUM_URLS = [
    "https://www.hardmob.com.br/forums/407-Promocoes",
    "https://www.hardmob.com.br/forums/407-Promocoes/page2",
    "https://www.hardmob.com.br/forums/407-Promocoes/page3",
]

_ML_UPPER_RE = re.compile(r"(?:^|[\[\(\s/|:-])(?:ML|MELI)(?:[\]\)\s:/|-]|$)")
_ML_TEXT_URL_RE = re.compile(
    r"https?://(?:www\.|produto\.)?(?:mercadolivre\.com\.br|mercadolivre\.com/sec|meli\.la)[^\s\"'<>]+",
    re.IGNORECASE,
)
_COUPON_RE = re.compile(
    r"(?:cupom|código|codigo)\s*[:\-]?\s*([A-Z0-9]{4,20})\b",
    re.IGNORECASE,
)
_COUPON_STOPWORDS = {
    "PARA",
    "LOJA",
    "AQUI",
    "MAIS",
    "PELO",
    "APP",
    "MELI",
    "MERCADO",
    "LIVRE",
    "DESCONTO",
    "SITE",
    "PRIME",
}


def is_hardmob_ml_title(title: str) -> bool:
    if not title:
        return False
    if _ML_UPPER_RE.search(title):
        return True
    return "mercado livre" in title.lower()


def clean_hardmob_title(raw_title: str) -> str:
    title = re.sub(r"\s+", " ", (raw_title or "")).strip()
    title = re.sub(
        r"^(?:(?:COR+E+|DING\s+DONG|URGENTE|BUG|PROMO[ÇC][ÃA]O|OFF|OFERTA)\s*[-:|]?\s*)+",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    title = re.sub(
        r"^(?:[\[\(]?\s*(?:MERCADO\s*LIVRE|ML|MELI)\s*[\]\)]?\s*[-:|]?\s*)+",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    title = re.sub(
        r"[\s\-:|]*\b(?:por\s+)?R\$\s*\d[\d.\s]*(?:,\s*\d{1,2})?.*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    title = title.strip(" -:|,")
    return title


def _extract_price_from_text(text: str) -> Optional[float]:
    if not text:
        return None
    normalized = re.sub(r"(\d)\s*,\s*(\d{1,2})", r"\1,\2", text)
    m = re.search(
        r"R\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:,\d{1,2})?)",
        normalized,
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return parse_brl_price(m.group(1))


def _is_valid_ml_outbound_link(href: str) -> bool:
    low = (href or "").strip().lower()
    if not low.startswith("http"):
        return False
    if "meli.la/" in low or "mercadolivre.com/sec/" in low:
        return True
    if "mercadolivre.com.br" in low or "mercadolibre.com" in low:
        return any(
            m in low
            for m in ("/p/mlb", "/up/mlbu", "mlb-", "mlb_", "/social/", "/ofertas")
        )
    return False


def parse_hardmob_forum_html(html_content: str) -> List[Dict[str, str]]:
    soup = BeautifulSoup(html_content, "lxml")
    threads: List[Dict[str, str]] = []
    seen_urls: set[str] = set()

    for a_el in soup.select("a.title[href]"):
        raw_title = re.sub(r"\s+", " ", a_el.get_text(" ", strip=True)).strip()
        if not is_hardmob_ml_title(raw_title):
            continue
        if re.search(r"\bcupons?\b", raw_title, re.I) and "r$" not in raw_title.lower():
            continue
        if re.search(r"^\s*\[?mercado\s*livre\]?\s*cupom\b", raw_title, re.I):
            continue

        href = str(a_el.get("href") or "").strip()
        if not href:
            continue
        full_url = (
            href
            if href.startswith("http")
            else f"https://www.hardmob.com.br/{href.lstrip('/')}"
        )
        full_url = full_url.split("?")[0].split("#")[0]
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)
        threads.append({"title": raw_title, "url": full_url})

    return threads


def parse_hardmob_thread_html(
    thread_title: str,
    html_content: str,
) -> Optional[ScrapedOffer]:
    soup = BeautifulSoup(html_content, "lxml")
    first_post = (
        soup.select_one("li.postcontainer")
        or soup.select_one("blockquote.postcontent")
        or soup.select_one("div.postbody")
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

    price = _extract_price_from_text(thread_title) or _extract_price_from_text(post_text)
    if not price or price <= 0.5:
        return None

    clean_title = clean_hardmob_title(thread_title)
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
            and "hardmob.com.br" not in low_src
            and "smilie" not in low_src
            and "avatar" not in low_src
            and "gravatar" not in low_src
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
        source="hardmob",
    )


class HardmobScraper(BaseScraper):
    def __init__(
        self,
        max_threads: int = 18,
        timeout: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        super().__init__(timeout=timeout, max_retries=max_retries)
        self.max_threads = max_threads

    async def fetch_offers(self) -> List[ScrapedOffer]:
        thread_candidates: List[Dict[str, str]] = []
        seen_threads: set[str] = set()

        async with httpx.AsyncClient(follow_redirects=True, timeout=self.timeout) as client:
            for forum_url in HARDMOB_FORUM_URLS:
                html_text = await self.fetch_text(forum_url, client=client)
                if not html_text:
                    break
                for th in parse_hardmob_forum_html(html_text):
                    if th["url"] not in seen_threads:
                        seen_threads.add(th["url"])
                        thread_candidates.append(th)
                await asyncio.sleep(0.2)

            offers: List[ScrapedOffer] = []
            seen_ml_urls: set[str] = set()
            for th in thread_candidates[: self.max_threads]:
                th_html = await self.fetch_text(th["url"], client=client)
                if not th_html:
                    continue
                offer = parse_hardmob_thread_html(th["title"], th_html)
                if offer:
                    clean_key = offer.url.split("?")[0].split("#")[0]
                    if clean_key not in seen_ml_urls:
                        seen_ml_urls.add(clean_key)
                        offers.append(offer)
                await asyncio.sleep(0.2)

        logger.info(
            f"[HardMOB] {len(offers)} ofertas Mercado Livre extraídas de {min(len(thread_candidates), self.max_threads)} tópicos."
        )
        return offers
