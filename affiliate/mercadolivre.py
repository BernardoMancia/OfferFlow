from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

import httpx

from affiliate.converter import convert_to_affiliate_url
from affiliate.url_cleaner import clean_store_url, is_mercadolivre_url
from config import Settings, settings
from database.db import db
from database.logger import get_logger

logger = get_logger("affiliate.mercadolivre")

ML_LINKBUILDER_API = (
    "https://www.mercadolivre.com.br/affiliate-program/api/v2/affiliates/linkbuilder/createLink"
)


class LinkbuilderItemRejectedError(Exception):
    pass


def parse_linkbuilder_response(
    status_code: int,
    payload: Any,
) -> Tuple[Optional[str], str]:
    if status_code in (401, 403):
        return None, "auth_expired"
    if status_code in (200, 201):
        if not isinstance(payload, dict):
            return None, "auth_expired"
        root_short = payload.get("short_url")
        if root_short and ("/sec/" in str(root_short) or "meli.la" in str(root_short)):
            return str(root_short), "ok"
        urls_list = payload.get("urls") or payload.get("links") or []
        if isinstance(urls_list, list) and urls_list:
            first = urls_list[0]
            if isinstance(first, dict):
                short = (
                    first.get("short_url")
                    or first.get("shortUrl")
                    or first.get("url")
                )
                if short and ("/sec/" in str(short) or "meli.la" in str(short)):
                    return str(short), "ok"
                if first.get("error_code") is not None or first.get("message"):
                    return None, "item_rejected"
        return None, "transient_error"
    return None, "transient_error"


def _resolve_setting(
    explicit_val: Optional[str], cfg_val: str, db_key: str, is_default_cfg: bool
) -> str:
    if explicit_val is not None:
        return explicit_val.strip()
    if is_default_cfg:
        db_override = db.get_config(db_key)
        if db_override and db_override.strip():
            return db_override.strip()
    return (cfg_val or "").strip()


def _extract_csrf_from_cookie(cookie_str: str) -> str:
    match = re.search(
        r"(?:_csrf|csrf[_-]?token)=([^;\s]+)", cookie_str, flags=re.IGNORECASE
    )
    return match.group(1) if match else ""


def is_monetized_ml_url(url: str) -> bool:
    if not url or not is_mercadolivre_url(url):
        return False
    low = url.strip().lower()
    if "/sec/" in low or "meli.la/" in low:
        return True
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    tool_vals = qs.get("matt_tool") or []
    if tool_vals:
        val = tool_vals[0].strip()
        if val and val.upper() != "SEU_MATT_TOOL":
            return True
    return False


def has_active_ml_affiliate(cfg: Settings = settings) -> bool:
    is_default = cfg is settings
    tool = _resolve_setting(None, cfg.ml_matt_tool, "ml_matt_tool", is_default)
    if tool and tool != "SEU_MATT_TOOL":
        return True
    cookie_val = _resolve_setting(None, cfg.ml_affiliate_cookie, "ml_affiliate_cookie", is_default)
    tag_val = _resolve_setting(None, cfg.ml_affiliate_tag, "ml_affiliate_tag", is_default)
    if cookie_val and tag_val and tag_val != "SUA_TAG_DE_AFILIADO":
        return True
    return False


def _parse_matt_params(url: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not url:
        return result
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if qs.get("matt_tool"):
        tool = qs["matt_tool"][0].strip()
        if tool and tool.upper() != "SEU_MATT_TOOL":
            result["ml_matt_tool"] = tool
    if qs.get("matt_word"):
        word = qs["matt_word"][0].strip()
        if word and word.upper() != "SEU_MATT_WORD":
            result["ml_matt_word"] = word
    return result


async def extract_affiliate_params_from_url(
    raw_url: str,
    client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, str]:
    direct = _parse_matt_params(raw_url)
    if direct.get("ml_matt_tool"):
        return direct

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        follow_redirects=True,
        timeout=15.0,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "pt-BR,pt;q=0.9",
        },
    )
    try:
        resp = await http_client.get(raw_url)
        final_url = str(resp.url)
        found = _parse_matt_params(final_url)
        if found.get("ml_matt_tool"):
            return found

        for hist in resp.history:
            loc = hist.headers.get("location", "")
            found = _parse_matt_params(loc)
            if found.get("ml_matt_tool"):
                return found

        text = resp.text or ""
        m_tool = re.search(r"matt_tool[=:\"'\s\\u003d]+(\d{5,15})", text, flags=re.I)
        if m_tool:
            found["ml_matt_tool"] = m_tool.group(1)
        m_word = re.search(r"matt_word[=:\"'\s\\u003d]+([A-Za-z0-9_.-]{2,40})", text, flags=re.I)
        if m_word:
            found["ml_matt_word"] = m_word.group(1)
        return found
    except Exception as exc:
        logger.warning(f"Erro ao extrair parâmetros de afiliado ML de {raw_url}: {exc}")
        return {}
    finally:
        if owns_client:
            await http_client.aclose()


def build_fallback_affiliate_url(
    clean_url: str,
    matt_tool: Optional[str] = None,
    matt_word: Optional[str] = None,
) -> str:
    normalized = clean_store_url(clean_url)
    if not normalized:
        return clean_url

    tool = _resolve_setting(matt_tool, settings.ml_matt_tool, "ml_matt_tool", matt_tool is None)
    word = _resolve_setting(matt_word, settings.ml_matt_word, "ml_matt_word", matt_word is None)

    if not tool or tool == "SEU_MATT_TOOL":
        return normalized

    params = {"matt_tool": tool}
    if word and word != "SEU_MATT_WORD":
        params["matt_word"] = word

    parsed = urlparse(normalized)
    query_str = urlencode(params)
    return urlunparse(
        (parsed.scheme or "https", parsed.netloc, parsed.path, "", query_str, "")
    )


async def generate_short_link_via_cookie(
    clean_url: str,
    cfg: Settings = settings,
    client: Optional[httpx.AsyncClient] = None,
    raise_on_item_rejected: bool = False,
) -> Optional[str]:
    is_default = cfg is settings
    cookie_val = _resolve_setting(None, cfg.ml_affiliate_cookie, "ml_affiliate_cookie", is_default)
    tag_val = _resolve_setting(None, cfg.ml_affiliate_tag, "ml_affiliate_tag", is_default)
    csrf_val = _resolve_setting(None, cfg.ml_csrf_token, "ml_csrf_token", is_default)

    if not cookie_val or not tag_val or tag_val == "SUA_TAG_DE_AFILIADO":
        return None

    csrf_token = csrf_val or _extract_csrf_from_cookie(cookie_val)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://www.mercadolivre.com.br",
        "Referer": "https://www.mercadolivre.com.br/afiliados/linkbuilder",
        "Cookie": cookie_val,
    }
    if csrf_token:
        headers["x-csrf-token"] = csrf_token

    payload = {
        "urls": [clean_url],
        "tag": tag_val,
    }

    owns_client = client is None
    http_client = client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await http_client.post(ML_LINKBUILDER_API, json=payload, headers=headers)
        parsed_body: Any = None
        if resp.status_code in (200, 201):
            try:
                parsed_body = resp.json()
            except Exception:
                parsed_body = None

        short_url, status_kind = parse_linkbuilder_response(resp.status_code, parsed_body)
        if status_kind == "ok" and short_url:
            db.set_config("ml_cookie_expired_pending", "0")
            return short_url

        if status_kind == "item_rejected":
            db.set_config("ml_cookie_expired_pending", "0")
            first_item = (
                parsed_body.get("urls", [{}])[0]
                if isinstance(parsed_body, dict) and isinstance(parsed_body.get("urls"), list) and parsed_body.get("urls")
                else {}
            )
            err_code = first_item.get("error_code", "")
            err_msg = first_item.get("message", "")
            logger.info(
                f"Linkbuilder ML recusou item inelegível/indisponível (code={err_code}, msg='{err_msg}'): {clean_url}"
            )
            if raise_on_item_rejected:
                raise LinkbuilderItemRejectedError(f"code={err_code}: {err_msg}")
            return None

        if status_kind == "auth_expired":
            logger.warning(
                f"Linkbuilder API retornou autenticação expirada (HTTP {resp.status_code}). Ativando fallback matt_tool/matt_word."
            )
            db.set_config("ml_cookie_expired_pending", "1")
            return None

        logger.warning(
            f"Linkbuilder API indisponível temporariamente (HTTP {resp.status_code}). Usando fallback matt_tool/matt_word sem invalidar cookie."
        )
        return None
    except LinkbuilderItemRejectedError:
        raise
    except Exception as exc:
        logger.warning(
            f"Falha temporária de rede no Linkbuilder: {exc}. Usando fallback matt_tool/matt_word sem invalidar cookie."
        )
        return None
    finally:
        if owns_client:
            await http_client.aclose()


def consume_ml_cookie_expired_alert() -> bool:
    if db.get_config("ml_cookie_expired_pending", "0") == "1":
        db.set_config("ml_cookie_expired_pending", "0")
        return True
    return False


__all__ = [
    "LinkbuilderItemRejectedError",
    "ML_LINKBUILDER_API",
    "build_fallback_affiliate_url",
    "consume_ml_cookie_expired_alert",
    "convert_to_affiliate_url",
    "extract_affiliate_params_from_url",
    "generate_short_link_via_cookie",
    "has_active_ml_affiliate",
    "is_monetized_ml_url",
    "parse_linkbuilder_response",
]
