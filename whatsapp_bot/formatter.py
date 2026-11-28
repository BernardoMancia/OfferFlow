from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from classifier.catalogs import (
    BOT_BRAND_NAME,
    CHANNEL_CATALOG,
    OFFICIAL_TOPICS,
    TOPIC_EMOJIS,
)
from telegram_bot.formatter import format_brl


def _extract_unit_hint_wa(title: str, price: float) -> Optional[str]:
    if price <= 0 or not title:
        return None
    kit_match = re.search(
        r"\b(?:kit|pack|caixa\s+com|c/)\s*(\d{2,3}|\d)\s*(?:un|unis|unidades|pecas|peças|pares|pacotes)?\b",
        title,
        flags=re.IGNORECASE,
    )
    if kit_match:
        qty = int(kit_match.group(1))
        if 2 <= qty <= 200:
            return f"💡 _Sai a {format_brl(price / qty)} por unidade_"
    return None


def format_whatsapp_offer_message(
    offer: Dict[str, Any],
    is_historical_low: bool = False,
    hub_url: Optional[str] = None,
) -> str:
    topic_key = str(offer.get("topic_key") or "ofertas_bugs")
    cat_spec = CHANNEL_CATALOG.get(topic_key) or {}
    cat_label = str(
        cat_spec.get("short_name") or OFFICIAL_TOPICS.get(topic_key, "Oferta Mercado Livre")
    ).upper()
    emoji = TOPIC_EMOJIS.get(topic_key, "🔥")

    raw_title = str(offer.get("title") or "Oferta em Destaque").strip()
    price = float(offer.get("price") or 0.0)
    original_price = offer.get("original_price")
    original_price_val = float(original_price) if original_price else 0.0

    discount_pct = int(offer.get("discount_pct") or 0)
    if discount_pct <= 0 and original_price_val > price > 0:
        discount_pct = round(((original_price_val - price) / original_price_val) * 100)

    if topic_key == "ofertas_bugs" or discount_pct >= 50:
        header = f"🚨 *{cat_label}*  •  SUPER DESCONTO"
    else:
        header = f"✨ *{cat_label}*  •  OFERTA VERIFICADA"

    lines = [
        header,
        "",
        f"{emoji} *{raw_title}*",
        "",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    if original_price_val > price > 0:
        lines.append(f"❌ De: ~{format_brl(original_price_val)}~")

    discount_suffix = f"  *(-{discount_pct}% OFF)*" if discount_pct > 0 else ""
    lines.append(f"🔥 *Por: {format_brl(price)}*{discount_suffix}")

    installments = offer.get("installments")
    if installments and str(installments).strip():
        lines.append(f"💳 _{str(installments).strip()}_")

    unit_hint = _extract_unit_hint_wa(raw_title, price)
    if unit_hint:
        lines.append(unit_hint)

    if is_historical_low or bool(offer.get("is_historical_low")):
        savings_vs_low = float(offer.get("savings_vs_low") or 0.0)
        if savings_vs_low >= 1.0:
            lines.append(
                f"📉 *Menor preço histórico!* _({format_brl(savings_vs_low)} abaixo do recorde)_"
            )
        else:
            lines.append("📉 *Menor preço histórico registrado!*")

    lines.append("━━━━━━━━━━━━━━━━━━━━")

    trust_badges: List[str] = []
    seller_rep = str(offer.get("seller_reputation") or "").strip().lower()
    if seller_rep == "green":
        trust_badges.append("🏅 *Vendedor Verde*")
    elif seller_rep == "yellow":
        trust_badges.append("🟡 *Vendedor Amarelo*")
    else:
        trust_badges.append("🏪 *Mercado Livre*")

    if bool(offer.get("is_full")):
        trust_badges.append("⚡ *Envio FULL*")

    cond = str(offer.get("condition") or "new").strip().lower()
    trust_badges.append("♻️ *Recondicionado*" if cond == "refurbished" else "📦 *Novo*")
    lines.append("")
    lines.append("  •  ".join(trust_badges))

    rating = offer.get("rating")
    if rating and float(rating) > 0:
        rat_val = float(rating)
        rev_cnt = int(offer.get("reviews_count") or 0)
        rev_str = f" _({rev_cnt:,} avaliações)_".replace(",", ".") if rev_cnt > 0 else ""
        lines.append(f"⭐ *{rat_val:.1f}/5.0*{rev_str}")

    coupon = offer.get("coupon")
    if coupon and str(coupon).strip():
        raw_coupon = str(coupon).strip()
        if "com cupom" in raw_coupon.lower() or "% off" in raw_coupon.lower():
            lines.append(f"🎟️ *Cupom na página:* _{raw_coupon} (ative no anúncio)_")
        else:
            lines.append(f"🎟️ *Cupom:* ```{raw_coupon}```")

    aff_url = str(offer.get("affiliate_url") or offer.get("original_url") or "").strip()
    if aff_url:
        lines.append("")
        lines.append(f"🛒 *Garantir no Mercado Livre:*\n👉 {aff_url}")

    if hub_url and str(hub_url).startswith("http"):
        lines.append("")
        lines.append(f"⚡ *Comunidade {BOT_BRAND_NAME}:* {hub_url}")

    lines.append("")
    lines.append(f"⚡ _Curadoria {BOT_BRAND_NAME} • Preço e estoque sujeitos a alteração._")
    return "\n".join(lines)


def format_whatsapp_top5_summary(offers: List[Dict[str, Any]]) -> str:
    lines = [
        f"🏆 *TOP 5 OFERTAS DO DIA • {BOT_BRAND_NAME.upper()}*",
        "━━━━━━━━━━━━━━━━━━━━",
        "",
    ]
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
    for idx, offer in enumerate(offers[:5]):
        medal = medals[idx] if idx < len(medals) else f"{idx + 1}."
        title = str(offer.get("title") or "Oferta")
        price_str = format_brl(float(offer.get("price") or 0.0))
        url = str(offer.get("affiliate_url") or "")
        lines.append(f"{medal} *{title}*")
        lines.append(f"   🔥 *{price_str}*")
        if url:
            lines.append(f"   👉 {url}")
        lines.append("")
    lines.append("🔔 _Ative as notificações do canal para receber as próximas ofertas em tempo real!_")
    return "\n".join(lines).strip()
