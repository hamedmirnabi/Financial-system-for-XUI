from __future__ import annotations

from datetime import datetime, timedelta, timezone

TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

JALALI_MONTH_NAMES: dict[int, str] = {
    1: "فروردین",
    2: "اردیبهشت",
    3: "خرداد",
    4: "تیر",
    5: "مرداد",
    6: "شهریور",
    7: "مهر",
    8: "آبان",
    9: "آذر",
    10: "دی",
    11: "بهمن",
    12: "اسفند",
}

_PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def to_persian_digits(val: str | int) -> str:
    return str(val).translate(_PERSIAN_DIGITS)


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Exact Gregorian -> Jalali (Solar Hijri) conversion (zero external dependencies)."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666
        + (365 * gy)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        + gd
        + g_d_m[gm - 1]
    )
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> tuple[int, int, int]:
    """Exact Jalali (Solar Hijri) -> Gregorian conversion."""
    jy += 1595
    days = (
        -355668
        + (365 * jy)
        + ((jy // 33) * 8)
        + (((jy % 33) + 3) // 4)
        + jd
        + ((jm - 1) * 31 if jm < 7 else ((jm - 7) * 30) + 186)
    )
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        days -= 1
        gy += 100 * (days // 36524)
        days %= 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    is_leap = (gy % 4 == 0 and gy % 100 != 0) or (gy % 400 == 0)
    sal_a = [0, 31, 29 if is_leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    gm = 0
    for gm in range(1, 13):
        v = sal_a[gm]
        if gd <= v:
            break
        gd -= v
    return gy, gm, gd


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_tehran(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(TEHRAN_TZ)


def tehran_today_start_utc(now_utc: datetime | None = None) -> datetime:
    t_now = to_tehran(now_utc or datetime.now(timezone.utc))
    t_start = t_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return t_start.astimezone(timezone.utc)


def jalali_month_label(jy: int, jm: int, with_year: bool = True) -> str:
    mname = JALALI_MONTH_NAMES.get(jm, str(jm))
    return f"{mname} {to_persian_digits(jy)}" if with_year else mname


def jalali_month_bounds_utc(jy: int, jm: int) -> tuple[datetime, datetime]:
    """Return (start_utc, end_utc) for Jalali month (jy, jm) in Tehran timezone."""
    gy1, gm1, gd1 = jalali_to_gregorian(jy, jm, 1)
    next_jy, next_jm = (jy + 1, 1) if jm == 12 else (jy, jm + 1)
    gy2, gm2, gd2 = jalali_to_gregorian(next_jy, next_jm, 1)
    start_tehran = datetime(gy1, gm1, gd1, 0, 0, 0, tzinfo=TEHRAN_TZ)
    end_tehran = datetime(gy2, gm2, gd2, 0, 0, 0, tzinfo=TEHRAN_TZ)
    return start_tehran.astimezone(timezone.utc), end_tehran.astimezone(timezone.utc)


def current_jalali_month_bounds_utc(now_utc: datetime | None = None) -> tuple[datetime, datetime, int, int]:
    t_now = to_tehran(now_utc or datetime.now(timezone.utc))
    jy, jm, _jd = gregorian_to_jalali(t_now.year, t_now.month, t_now.day)
    start_u, end_u = jalali_month_bounds_utc(jy, jm)
    return start_u, end_u, jy, jm


def prev_jalali_month_bounds_utc(now_utc: datetime | None = None) -> tuple[datetime, datetime, int, int]:
    t_now = to_tehran(now_utc or datetime.now(timezone.utc))
    jy, jm, _jd = gregorian_to_jalali(t_now.year, t_now.month, t_now.day)
    p_jy, p_jm = (jy - 1, 12) if jm == 1 else (jy, jm - 1)
    start_u, end_u = jalali_month_bounds_utc(p_jy, p_jm)
    return start_u, end_u, p_jy, p_jm


def last_n_jalali_months(now_utc: datetime | None = None, n: int = 6) -> list[dict]:
    """Return chronological list of the last N Jalali months ending with the current month."""
    t_now = to_tehran(now_utc or datetime.now(timezone.utc))
    jy, jm, _jd = gregorian_to_jalali(t_now.year, t_now.month, t_now.day)
    items: list[dict] = []
    cy, cm = jy, jm
    for _ in range(n):
        start_u, end_u = jalali_month_bounds_utc(cy, cm)
        items.append(
            {
                "key": f"{cy:04d}-{cm:02d}",
                "label": jalali_month_label(cy, cm, with_year=True),
                "jy": cy,
                "jm": cm,
                "start_utc": start_u,
                "end_utc": end_u,
            }
        )
        cy, cm = (cy - 1, 12) if cm == 1 else (cy, cm - 1)
    items.reverse()
    return items


def to_jalali_month_key(dt_utc: datetime) -> str:
    t = to_tehran(dt_utc)
    jy, jm, _jd = gregorian_to_jalali(t.year, t.month, t.day)
    return f"{jy:04d}-{jm:02d}"


def to_jalali_short_day_label(dt_utc: datetime) -> str:
    t = to_tehran(dt_utc)
    _jy, jm, jd = gregorian_to_jalali(t.year, t.month, t.day)
    return f"{to_persian_digits(jd)} {JALALI_MONTH_NAMES.get(jm, str(jm))}"


def iran_week_start_tehran(dt_utc: datetime) -> datetime:
    """Iranian week starts on Saturday (Python weekday() == 5)."""
    t = to_tehran(dt_utc).replace(hour=0, minute=0, second=0, microsecond=0)
    days_since_sat = (t.weekday() - 5) % 7
    return t - timedelta(days=days_since_sat)
