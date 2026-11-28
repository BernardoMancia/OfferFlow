from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import settings


def get_app_timezone(tz_name: Optional[str] = None) -> tzinfo:
    name = (tz_name or settings.app_timezone or "America/Sao_Paulo").strip()
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name in ("America/Sao_Paulo", "America/Brasilia", "BRT"):
            return timezone(timedelta(hours=-3), name="BRT")
        return timezone.utc


def get_now_in_app_tz(tz_name: Optional[str] = None) -> datetime:
    return datetime.now(get_app_timezone(tz_name))


def get_black_friday_date(year: int) -> date:
    nov_first = date(year, 11, 1)
    days_to_thursday = (3 - nov_first.weekday()) % 7
    fourth_thursday = date(year, 11, 1 + days_to_thursday + 21)
    return fourth_thursday + timedelta(days=1)


def get_black_friday_mode(database: Any = None) -> str:
    raw = ""
    if database is not None:
        raw = str(database.get_config("black_friday_mode", "") or "").strip().lower()
    if not raw:
        raw = str(settings.black_friday_mode or "auto").strip().lower()
    if raw in ("on", "true", "1", "ativo", "sim"):
        return "on"
    if raw in ("off", "false", "0", "inativo", "nao", "não"):
        return "off"
    return "auto"


def is_black_friday_active(
    now: Optional[datetime] = None,
    database: Any = None,
) -> bool:
    mode = get_black_friday_mode(database=database)
    if mode == "on":
        return True
    if mode == "off":
        return False

    current = now or get_now_in_app_tz()
    today = current.date()
    if today == get_black_friday_date(today.year):
        return True

    extra_raw = (settings.black_friday_extra_dates or "").strip()
    if extra_raw:
        today_iso = today.isoformat()
        for token in extra_raw.split(","):
            if token.strip() == today_iso:
                return True
    return False


def get_active_publish_interval_minutes(
    now: Optional[datetime] = None,
    database: Any = None,
) -> int:
    if is_black_friday_active(now=now, database=database):
        val = int(settings.black_friday_publish_interval_min or 5)
    else:
        val = int(settings.publish_interval_min or 15)
    return max(1, min(60, val))


def should_publish_at_clock(
    now: Optional[datetime] = None,
    database: Any = None,
) -> bool:
    current = now or get_now_in_app_tz()
    interval = get_active_publish_interval_minutes(now=current, database=database)
    return (current.minute % interval) == 0


def get_next_publish_slot(
    now: Optional[datetime] = None,
    database: Any = None,
) -> datetime:
    current = (now or get_now_in_app_tz()).replace(second=0, microsecond=0)
    candidate = current + timedelta(minutes=1)
    for _ in range(1445):
        if should_publish_at_clock(candidate, database=database):
            return candidate
        candidate += timedelta(minutes=1)
    return current + timedelta(minutes=15)


def format_publish_cadence_status(
    now: Optional[datetime] = None,
    database: Any = None,
) -> str:
    current = now or get_now_in_app_tz()
    bf_active = is_black_friday_active(now=current, database=database)
    mode = get_black_friday_mode(database=database)
    interval = get_active_publish_interval_minutes(now=current, database=database)
    next_slot = get_next_publish_slot(now=current, database=database)
    next_hhmm = next_slot.strftime("%H:%M")
    if bf_active:
        tag = "Manual" if mode == "on" else "Automático"
        return f"🖤 Black Friday ({tag}): {interval} em {interval} min (próximo: {next_hhmm})"
    return f"⏰ Normal: {interval} em {interval} min em horas fechadas (próximo: {next_hhmm})"
