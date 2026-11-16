# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "icalendar>=7.3,<8",
#     "recurring-ical-events>=3.8.2,<4",
# ]
# ///

"""Fetch a published Outlook calendar and print a Shanghai-local agenda."""

# Third-party exception diagnostics may contain private URLs or calendar text.
# ruff: noqa: BLE001

import argparse
import os
import re
import sys
import unicodedata
from copy import deepcopy
from datetime import date, datetime, time, timedelta
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event
from recurring_ical_events import CalendarQuery

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_FEED_BYTES = 10 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 30


class AgendaError(Exception):
    """A safe, stage-specific diagnostic."""


def fetch_calendar(url: str) -> Calendar:
    try:
        request = Request(url, headers={"Accept": "text/calendar"})
        with urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
            payload = response.read(MAX_FEED_BYTES + 1)
        if len(payload) > MAX_FEED_BYTES:
            raise ValueError
    except Exception:
        raise AgendaError("fetch failed.") from None

    try:
        calendar = Calendar.from_ical(payload)
        if calendar.name != "VCALENDAR":
            raise ValueError
        if any(component.errors for component in calendar.walk()):
            raise ValueError
        for event in calendar.walk("VEVENT"):
            if not event.get("UID") or "DTSTART" not in event:
                raise ValueError
            start = event.decoded("DTSTART")
            if "DTEND" in event:
                if "DURATION" in event:
                    raise ValueError
                end = event.decoded("DTEND")
                if isinstance(start, datetime) != isinstance(end, datetime):
                    raise ValueError
                if isinstance(start, datetime) and (start.tzinfo is None) != (
                    end.tzinfo is None
                ):
                    raise ValueError
                if _local_datetime(end) < _local_datetime(start):
                    raise ValueError
            elif "DURATION" in event and event.decoded("DURATION") < timedelta(0):
                raise ValueError
            for rule in event.rrules:
                if any(
                    value <= 0
                    for name in ("INTERVAL", "COUNT")
                    for value in rule.get(name, [])
                ):
                    raise ValueError
            for name in ("DTSTART", "DTEND", "RECURRENCE-ID", "RDATE", "EXDATE"):
                properties = event.get(name, [])
                if not isinstance(properties, list):
                    properties = [properties]
                for prop in properties:
                    values = prop.dts if hasattr(prop, "dts") else [prop]
                    for value in values:
                        if (
                            prop.params.get("TZID")
                            and isinstance(value.dt, datetime)
                            and value.dt.tzinfo is None
                        ):
                            raise ValueError
        return calendar
    except Exception:
        raise AgendaError("calendar parsing failed.") from None


def normalize_calendar(calendar: Calendar) -> Calendar:
    normalized = deepcopy(calendar)
    for event in normalized.walk("VEVENT"):
        start = event.decoded("DTSTART")
        if not isinstance(start, date) or isinstance(start, datetime):
            continue
        for rule in event.rrules:
            untils = rule.get("UNTIL", [])
            if len(untils) != 1:
                continue
            until = untils[0]
            if not isinstance(until, datetime) or until.tzinfo is None:
                continue
            if until.utcoffset() != timedelta(0):
                continue
            local = until.astimezone(SHANGHAI)
            if local.time() == time.min and local.date() != until.date():
                rule["UNTIL"] = [local.date()]
    return normalized


def _local_datetime(value: date | datetime) -> datetime:
    if not isinstance(value, datetime):
        return datetime.combine(value, time.min, SHANGHAI)
    if value.tzinfo is None:
        return value.replace(tzinfo=SHANGHAI)
    return value.astimezone(SHANGHAI)


def select_occurrences(
    calendar: Calendar, window_start: datetime, window_end: datetime
) -> list[tuple[datetime, datetime, bool, Event]]:
    # Bypass of()'s X-WR-TIMEZONE conversion: floating times always mean Shanghai.
    candidates = CalendarQuery(calendar, skip_bad_series=False).between(
        window_start, window_end
    )
    occurrences = []
    for event in candidates:
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        raw_start = event.decoded("DTSTART")
        raw_end = event.decoded("DTEND")
        start, end = _local_datetime(raw_start), _local_datetime(raw_end)
        if end < start:
            raise ValueError("Invalid interval")
        if (start < window_end and end > window_start) or (
            start == end and window_start <= start < window_end
        ):
            all_day = not isinstance(raw_start, datetime)
            occurrences.append((start, end, all_day, event))
    return occurrences


def _safe_text(value: object, limit: int) -> str:
    text = str(value)
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)", "", text)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = "".join(
        " " if unicodedata.category(char).startswith("C") else char for char in text
    )
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_agenda(
    occurrences: list[tuple[datetime, datetime, bool, Event]],
    window_start: datetime,
    window_end: datetime,
) -> str:
    rows = []
    for start, end, all_day, event in occurrences:
        visible_day = max(start, window_start).date()
        if all_day:
            last_day = (end - timedelta(days=1)).date() if end > start else start.date()
            label = "all-day"
            if last_day != start.date():
                label += f" ({start:%Y-%m-%d}–{last_day:%Y-%m-%d})"
        elif start.date() == end.date():
            label = f"{start:%H:%M}–{end:%H:%M}"
        else:
            label = f"{start:%Y-%m-%d %H:%M}–{end:%Y-%m-%d %H:%M}"
        if start < window_start:
            label += " (ongoing)"
        title = _safe_text(event.get("SUMMARY", ""), 100) or "(untitled)"
        location = _safe_text(event.get("LOCATION", ""), 60)
        detail = f"  {label}  {title}"
        if location:
            detail += f" @ {location}"
        rows.append((visible_day, start, not all_day, title, detail))
    rows.sort()
    lines = [
        (
            f"Outlook agenda · Asia/Shanghai · {window_start:%Y-%m-%d}–"
            f"{window_end - timedelta(days=1):%Y-%m-%d}"
        )
    ]
    previous_day = None
    for day, _, _, _, detail in rows:
        if day != previous_day:
            lines.extend(("", f"{day:%Y-%m-%d (%a)}"))
            previous_day = day
        lines.append(detail)
    if not rows:
        lines.append("No events in this window.")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, exit_on_error=False)
    parser.add_argument(
        "--raw", action="store_true", help="bypass all-day UTC UNTIL compatibility"
    )
    try:
        args, unknown = parser.parse_known_args(argv)
        if unknown:
            raise ValueError
    except (argparse.ArgumentError, ValueError):
        print("outlook-agenda: invalid arguments; use --help.", file=sys.stderr)
        return 2

    try:
        url = os.environ.get("OUTLOOK_AGENDA_FEED_URL", "").strip()
        if not url:
            raise AgendaError("configuration: OUTLOOK_AGENDA_FEED_URL is required.")
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme not in ("https", "http")
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or any(char.isspace() or ord(char) < 32 for char in url)
            ):
                raise ValueError
            _ = parsed.port
        except ValueError:
            raise AgendaError("configuration: invalid feed URL.") from None
        today = datetime.now(SHANGHAI).date()
        window_start = datetime.combine(today - timedelta(days=2), time.min, SHANGHAI)
        window_end = datetime.combine(today + timedelta(days=12), time.min, SHANGHAI)
        calendar = fetch_calendar(url)
        try:
            if not args.raw:
                calendar = normalize_calendar(calendar)
        except Exception:
            raise AgendaError("calendar normalization failed.") from None
        try:
            occurrences = select_occurrences(calendar, window_start, window_end)
        except Exception:
            raise AgendaError("calendar expansion failed.") from None
        try:
            output = render_agenda(occurrences, window_start, window_end)
        except Exception:
            raise AgendaError("agenda rendering failed.") from None
    except AgendaError as error:
        print(f"outlook-agenda: {error}", file=sys.stderr)
        return 1
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
