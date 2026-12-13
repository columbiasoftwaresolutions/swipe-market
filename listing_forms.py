"""Shared create/edit validation for the existing string-based listing schema."""

import re
from datetime import datetime, timedelta

import pytz

NEW_YORK = pytz.timezone("America/New_York")
DINING_HALLS = (
    "Any", "John Jay", "JJ's", "Ferris", "Faculty House", "Chef Mike's",
    "Chef Don's", "Grace Dodge", "Fac Shack", "Johnny's", "Hewitt", "Diana",
)
PAYMENT_METHODS = ("Any", "Venmo", "Zelle", "Cash", "PayPal", "Cash App", "Other")


def _ny_time(now):
    if now.tzinfo is None:
        return NEW_YORK.localize(now)
    return now.astimezone(NEW_YORK)


def _localize(value):
    # A wall-clock string alone cannot distinguish the two 1 AMs in November.
    try:
        return NEW_YORK.localize(value, is_dst=None)
    except OverflowError as exc:
        raise ValueError("Choose a date in range.") from exc
    except (pytz.NonExistentTimeError, pytz.AmbiguousTimeError) as exc:
        raise ValueError("Choose a time outside the daylight saving change in New York.") from exc


def local_datetime(date_text, time_text):
    """Return a timezone-aware NY datetime for an unambiguous local minute."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date_text or ""):
        raise ValueError("Choose a valid date.")
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", time_text or ""):
        raise ValueError("Choose a valid start and end time.")
    try:
        value = datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise ValueError("Check the date and time.") from exc
    return _localize(value)


def validate_window(date_text, start, end, now):
    """An active listing may have started earlier today, but cannot be over."""
    start_at = local_datetime(date_text, start)
    end_at = local_datetime(date_text, end)
    if start_at >= end_at:
        raise ValueError("Choose an end time after the start time on the same day.")
    if end_at <= _ny_time(now):
        raise ValueError("Choose a date and end time in the future.")


def listing_defaults(now=None):
    """Suggest the next quarter hour without rolling over at UTC midnight."""
    now = _ny_time(now) if now is not None else datetime.now(NEW_YORK)
    minute = now.replace(tzinfo=None, second=0, microsecond=0)
    start = minute + timedelta(minutes=(-minute.minute) % 15)
    if start.date() != minute.date() and minute.minute < 59:
        start = minute  # Keep the remaining minutes before 11:59 PM available.

    def skip_clock_change(value):
        try:
            _localize(value)
        except ValueError:
            # In New York the skipped or repeated hour ends on the next hour.
            return value.replace(minute=0) + timedelta(hours=1)
        return value

    start = skip_clock_change(start)
    end = min(skip_clock_change(start + timedelta(hours=1)), start.replace(hour=23, minute=59))
    return {
        "today": now.date().isoformat(),
        "date": start.date().isoformat(),
        "start_time": start.strftime("%H:%M"),
        "end_time": end.strftime("%H:%M"),
    }


def _selections(form, key, choices, label):
    selected = list(dict.fromkeys(form.getlist(key)))
    if not selected or any(item not in choices for item in selected):
        raise ValueError(f"Choose at least one {label} from the list.")
    if "Any" in selected and len(selected) > 1:
        raise ValueError(f"Choose either Any or specific {label} options.")
    return ", ".join(selected)


def parse_listing(form, now, listing_type):
    """Validate all fields before mutating a listing or adding any rows."""
    if listing_type not in ("buyer", "seller"):
        raise ValueError("Choose whether you need a swipe or have one to offer.")
    if form.getlist("listing_type") not in ([], [listing_type]):
        raise ValueError("Choose one listing type.")
    for key in ("date", "start_time", "end_time", "price"):
        if len(form.getlist(key)) != 1:
            raise ValueError("Enter one date, start time, end time and price.")
    date_text = form["date"]
    start, end = form["start_time"], form["end_time"]
    validate_window(date_text, start, end, now)
    halls = _selections(form, "dining_hall[]", DINING_HALLS, "dining hall")

    # Bound precision before converting to the existing Float columns.
    amount = form["price"].strip()
    if not re.fullmatch(r"(?:[0-9]{1,12}(?:\.[0-9]{0,2})?|\.[0-9]{1,2})", amount):
        raise ValueError("Enter a nonnegative dollar amount with up to two decimal places.")
    price = float(amount)
    if price == 0:
        methods = "None"
    else:
        methods = _selections(form, "payment_methods[]", PAYMENT_METHODS, "payment method")
    return {
        "dining_hall": halls, "date": date_text, "start_time": start, "end_time": end,
        "price": price, "payment_methods": methods,
    }
