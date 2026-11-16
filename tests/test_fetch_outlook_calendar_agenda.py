"""Synthetic-only tests; never read a configured feed or legacy calendar files."""

import importlib.util
import os
import subprocess
import sys
import unicodedata
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from icalendar import Calendar

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts/fetch_outlook_calendar_agenda.py"
)
SPEC = importlib.util.spec_from_file_location("outlook_agenda", SCRIPT)
agenda = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agenda)
TZ = agenda.SHANGHAI
START = datetime(2026, 11, 1, tzinfo=TZ)
END = datetime(2026, 11, 15, tzinfo=TZ)


def event(uid, properties):
    return f"BEGIN:VEVENT\nUID:{uid}\n{properties}\nEND:VEVENT\n"


def calendar(*events, extra=""):
    return Calendar.from_ical(
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Synthetic tests//EN\n"
        + extra
        + "".join(events)
        + "END:VCALENDAR\n"
    )


def titles(occurrences):
    return [str(row[3].get("SUMMARY", row[3]["UID"])) for row in occurrences]


@contextmanager
def synthetic_server(feeds):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = feeds.get(self.path, b"SYNTHETIC PRIVATE FAILURE")
            self.send_response(200 if self.path in feeds else 503)
            self.send_header("Content-Type", "text/calendar")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class NormalizationTests(unittest.TestCase):
    def test_multiple_rrules_are_normalized_only_on_the_copy(self):
        source = calendar(
            event(
                "multiple-rules",
                "DTSTART;VALUE=DATE:20261103\n"
                "RRULE:FREQ=DAILY;UNTIL=20261103T160000Z\n"
                "RRULE:FREQ=YEARLY;UNTIL=20261102T160000Z",
            )
        )
        before = source.to_ical()
        normalized = agenda.normalize_calendar(source)
        self.assertEqual(source.to_ical(), before)
        self.assertEqual(
            [rule["UNTIL"] for rule in normalized.walk("VEVENT")[0].rrules],
            [[date(2026, 11, 4)], [date(2026, 11, 3)]],
        )

    def test_scoped_until_recovers_cutoff_without_inventing_next_year(self):
        source = calendar(
            event(
                "yearly",
                "DTSTART;VALUE=DATE:20261103\n"
                "RRULE:FREQ=YEARLY;UNTIL=20261102T160000Z;BYMONTH=11;BYMONTHDAY=3",
            )
        )
        before = source.to_ical()
        normalized = agenda.normalize_calendar(source)
        self.assertEqual(source.to_ical(), before)
        self.assertEqual(
            normalized.walk("VEVENT")[0]["RRULE"]["UNTIL"], [date(2026, 11, 3)]
        )
        self.assertEqual(normalized.walk("VEVENT")[0]["RRULE"]["BYMONTHDAY"], [3])
        self.assertEqual(agenda.select_occurrences(source, START, END), [])
        self.assertEqual(
            titles(agenda.select_occurrences(normalized, START, END)), ["yearly"]
        )
        self.assertEqual(
            agenda.select_occurrences(
                normalized, START.replace(year=2027), END.replace(year=2027)
            ),
            [],
        )

        source = calendar(
            event(
                "date-series",
                "DTSTART;VALUE=DATE:20261103\n"
                "RRULE:FREQ=YEARLY;UNTIL=20261102T160000Z\n"
                "RDATE;VALUE=DATE:20261104\nEXDATE;VALUE=DATE:20261103",
            )
        )
        rows = agenda.select_occurrences(agenda.normalize_calendar(source), START, END)
        self.assertEqual([row[0].date() for row in rows], [date(2026, 11, 4)])

    def test_other_cutoffs_and_timed_starts_are_unchanged(self):
        for start, until in (
            ("DTSTART;VALUE=DATE:20261103", "20261103"),
            ("DTSTART;VALUE=DATE:20261103", "20261102T150000Z"),
            ("DTSTART;VALUE=DATE:20261103", "20261103T000000Z"),
            ("DTSTART;VALUE=DATE:20261103", "20261102T160000"),
            ("DTSTART:20261103T090000Z", "20261102T160000Z"),
        ):
            with self.subTest(start=start, until=until):
                source = calendar(
                    event("unchanged", f"{start}\nRRULE:FREQ=YEARLY;UNTIL={until}")
                )
                self.assertEqual(
                    agenda.normalize_calendar(source).to_ical(), source.to_ical()
                )
        source = calendar(
            event("offset", "DTSTART;VALUE=DATE:20261103\nRRULE:FREQ=YEARLY")
        )
        source.walk("VEVENT")[0]["RRULE"]["UNTIL"] = [
            datetime(2026, 11, 3, tzinfo=TZ),
            datetime(2026, 11, 2, 16, tzinfo=UTC),
        ]
        self.assertEqual(agenda.normalize_calendar(source).to_ical(), source.to_ical())
        source.walk("VEVENT")[0]["RRULE"]["UNTIL"] = [datetime(2026, 11, 3, tzinfo=TZ)]
        self.assertEqual(agenda.normalize_calendar(source).to_ical(), source.to_ical())


class SelectionTests(unittest.TestCase):
    def select(self, *events, extra=""):
        return agenda.select_occurrences(calendar(*events, extra=extra), START, END)

    def test_complete_series_context_overrides_and_cancellations(self):
        rows = self.select(
            event(
                "series",
                "DTSTART:20261101T090000\nDTEND:20261101T100000\n"
                "RRULE:FREQ=DAILY;COUNT=4\nRDATE:20261106T090000\n"
                "EXDATE:20261102T090000\nSUMMARY:master",
            ),
            event(
                "series",
                "RECURRENCE-ID:20261103T090000\n"
                "DTSTART:20261105T140000\nDTEND:20261105T150000\nSUMMARY:moved",
            ),
            event(
                "series",
                "RECURRENCE-ID:20261104T090000\nDTSTART:20261104T090000\n"
                "DTEND:20261104T100000\nSTATUS:CANCELLED\nSUMMARY:cancelled",
            ),
            event("cancelled", "DTSTART:20261107T090000\nSTATUS:CANCELLED"),
            event(
                "outside",
                "DTSTART:20261001T090000\nRRULE:FREQ=DAILY;COUNT=1\nSUMMARY:outside",
            ),
            event(
                "outside",
                "RECURRENCE-ID:20261001T090000\n"
                "DTSTART:20261104T140000\nSUMMARY:inside",
            ),
            event(
                "cancelled-master",
                "DTSTART:20261101T090000\nRRULE:FREQ=DAILY;COUNT=3\nSTATUS:CANCELLED",
            ),
        )
        self.assertCountEqual(titles(rows), ["master", "moved", "master", "inside"])
        self.assertEqual(sorted(row[0].day for row in rows), [1, 4, 5, 6])

    def test_positive_and_zero_duration_half_open_overlap(self):
        rows = self.select(
            event("ongoing", "DTSTART:20261030T090000\nDTEND:20261102T090000"),
            event(
                "recurring-overlap",
                "DTSTART:20261001T090000\nDURATION:P40D\nRRULE:FREQ=YEARLY;COUNT=1",
            ),
            event("end-at-start", "DTSTART:20261031T090000\nDTEND:20261101T000000"),
            event("start-at-end", "DTSTART:20261115T000000\nDURATION:PT1H"),
            event("zero-start", "DTSTART:20261101T000000"),
            event("zero-inside", "DTSTART:20261114T235959\nDURATION:PT0S"),
            event("zero-end", "DTSTART:20261115T000000"),
            event("zero-before", "DTSTART:20261031T235959"),
            event("one-day", "DTSTART;VALUE=DATE:20261102"),
            event(
                "all-day-ends-at-start",
                "DTSTART;VALUE=DATE:20261030\nDTEND;VALUE=DATE:20261101",
            ),
            event("all-day-starts-at-end", "DTSTART;VALUE=DATE:20261115"),
        )
        self.assertCountEqual(
            titles(rows),
            ["ongoing", "recurring-overlap", "zero-start", "zero-inside", "one-day"],
        )
        one_day = next(row for row in rows if row[3]["UID"] == "one-day")
        self.assertEqual(one_day[1] - one_day[0], timedelta(days=1))
        self.assertTrue(one_day[2])

    def test_floating_shanghai_explicit_tz_and_complete_vtimezone(self):
        timezone_component = (
            "X-WR-TIMEZONE:America/New_York\n"
            "BEGIN:VTIMEZONE\nTZID:Synthetic/PlusThree\n"
            "BEGIN:STANDARD\nDTSTART:19700101T000000\n"
            "TZOFFSETFROM:+0300\nTZOFFSETTO:+0300\nTZNAME:TEST\n"
            "END:STANDARD\nEND:VTIMEZONE\n"
        )
        rows = self.select(
            event("floating", "DTSTART:20261101T003000\nRRULE:FREQ=DAILY;COUNT=2"),
            event("utc", "DTSTART:20261031T163000Z"),
            event("custom", "DTSTART;TZID=Synthetic/PlusThree:20261031T193000"),
            event("tokyo", "DTSTART;TZID=Asia/Tokyo:20261101T013000"),
            event("floating-excluded", "DTSTART:20261031T235959"),
            extra=timezone_component,
        )
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row[0].hour == 0 and row[0].minute == 30 for row in rows))
        self.assertEqual(sorted(row[0].day for row in rows), [1, 1, 1, 1, 2])


class RenderingTests(unittest.TestCase):
    def test_chronological_groups_multi_day_once_and_safe_bounded_text(self):
        source = calendar(
            event(
                "long",
                "DTSTART;VALUE=DATE:20261030\nDTEND;VALUE=DATE:20261104\nSUMMARY:Retreat",
            ),
            event(
                "timed",
                "DTSTART:20261031T230000\nDTEND:20261102T010000\nSUMMARY:Overnight",
            ),
            event("late", "DTSTART:20261102T200000\nSUMMARY:Late"),
            event("early", "DTSTART:20261102T090000\nSUMMARY:Early"),
        )
        long_event = source.walk("VEVENT")[0]
        long_event["SUMMARY"] = (
            "\x1b[31mRetreat\x1b[0m\x1b]0;hidden title\x07\n\t\u202e" + "A" * 150
        )
        long_event["LOCATION"] = (
            "\x1b]8;;https://example.invalid\x1b\\Room\x1b]8;;\x1b\\" + "B" * 100
        )
        long_event["DESCRIPTION"] = "DO NOT DISPLAY"
        long_event["ATTENDEE"] = "DO NOT DISPLAY"
        text = agenda.render_agenda(
            agenda.select_occurrences(source, START, END), START, END
        )
        self.assertIn("all-day (2026-10-30–2026-11-03) (ongoing)", text)
        self.assertIn("2026-10-31 23:00–2026-11-02 01:00 (ongoing)", text)
        self.assertEqual(text.count("Retreat"), 1)
        self.assertEqual(text.count("2026-11-01 (Sun)"), 1)
        self.assertNotIn("2026-11-03 (Tue)", text)
        self.assertLess(text.index("Early"), text.index("Late"))
        self.assertNotIn("DO NOT DISPLAY", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\u202e", text)
        self.assertNotIn("hidden title", text)
        self.assertNotIn("https://", text)
        rendered_row = next(line for line in text.splitlines() if "Retreat" in line)
        title, location = rendered_row.split("  ")[-1].split(" @ ")
        self.assertLessEqual(len(title), 100)
        self.assertLessEqual(len(location), 60)
        self.assertTrue(title.endswith("…"))
        self.assertTrue(location.endswith("…"))
        for unsafe in (
            "",
            "\x9b31m\x00A\r\nB\tC",
            "\x1b]unfinished",
            "\ud800\u200b",
        ):
            with self.subTest(summary=repr(unsafe)):
                source = calendar(event("untitled", "DTSTART:20261101T090000"))
                source.walk("VEVENT")[0]["SUMMARY"] = unsafe
                rendered = agenda.render_agenda(
                    agenda.select_occurrences(source, START, END), START, END
                )
                self.assertTrue(
                    all(
                        not unicodedata.category(char).startswith("C")
                        for char in rendered
                        if char != "\n"
                    )
                )
                self.assertEqual(len(rendered.splitlines()), 4)
                if unsafe in ("", "\x1b]unfinished", "\ud800\u200b"):
                    self.assertIn("(untitled)", rendered)


class FetchAndMainTests(unittest.TestCase):
    def run_main(self, argv=(), env=None):
        out, err = StringIO(), StringIO()
        with (
            patch.dict(os.environ, env or {}, clear=True),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            result = agenda.main(list(argv))
        return result, out.getvalue(), err.getvalue()

    def test_configuration_and_argument_errors_are_safe(self):
        for env in (
            {},
            {"OUTLOOK_AGENDA_FEED_URL": " \t "},
            {"OUTLOOK_AGENDA_FEED_URL": "file:///PRIVATE"},
        ):
            with self.subTest(env=env):
                result, out, err = self.run_main(env=env)
                self.assertEqual(result, 1)
                self.assertEqual(out, "")
                self.assertIn("configuration", err)
                self.assertNotIn("PRIVATE", err)
        for argv in (
            ["https://example.invalid/PRIVATE"],
            ["--raw=https://example.invalid/PRIVATE"],
        ):
            result, out, err = self.run_main(argv)
            self.assertEqual(result, 2)
            self.assertEqual(out, "")
            self.assertNotIn("PRIVATE", err)

    def test_main_shanghai_window_and_raw_compatibility(self):
        class DateTimeType(type):
            def __instancecheck__(cls, value):
                return isinstance(value, datetime)

        class FixedDateTime(datetime, metaclass=DateTimeType):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 2, 16, 30, tzinfo=UTC).astimezone(tz)

        source = calendar(
            event("before", "DTSTART;VALUE=DATE:20261031\nSUMMARY:Excluded before"),
            event("lower", "DTSTART;VALUE=DATE:20261101\nSUMMARY:Included lower"),
            event("last", "DTSTART;VALUE=DATE:20261114\nSUMMARY:Included last"),
            event("upper", "DTSTART;VALUE=DATE:20261115\nSUMMARY:Excluded upper"),
            event(
                "cutoff",
                "DTSTART;VALUE=DATE:20261103\n"
                "RRULE:FREQ=YEARLY;UNTIL=20261102T160000Z\nSUMMARY:Recovered cutoff",
            ),
        )
        with synthetic_server({"/feed": source.to_ical()}) as base_url:
            for argv in ([], ["--raw"]):
                with (
                    self.subTest(argv=argv),
                    patch.object(agenda, "datetime", FixedDateTime),
                ):
                    result, out, err = self.run_main(
                        argv, {"OUTLOOK_AGENDA_FEED_URL": base_url + "/feed"}
                    )
                self.assertEqual((result, err), (0, ""))
                self.assertIn("2026-11-01–2026-11-14", out)
                self.assertIn("Included lower", out)
                self.assertIn("Included last", out)
                self.assertNotIn("Excluded", out)
                self.assertEqual("Recovered cutoff" in out, not argv)

    def test_stage_failures_are_nonzero_safe_and_atomic(self):
        source = calendar(event("ok", "DTSTART:20261101T090000\nSUMMARY:PRIVATE"))
        with synthetic_server({"/PRIVATE": source.to_ical()}) as base_url:
            for function, message in (
                ("normalize_calendar", "calendar normalization failed."),
                ("select_occurrences", "calendar expansion failed."),
                ("render_agenda", "agenda rendering failed."),
            ):
                with (
                    self.subTest(stage=function),
                    patch.object(agenda, function, side_effect=RuntimeError("PRIVATE")),
                ):
                    result, out, err = self.run_main(
                        env={"OUTLOOK_AGENDA_FEED_URL": base_url + "/PRIVATE"}
                    )
                self.assertEqual((result, out), (1, ""))
                self.assertEqual(err, f"outlook-agenda: {message}\n")

    def test_repository_cli_arguments_environment_and_missing_configuration(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "OUTLOOK_AGENDA_FEED_URL"
        }
        result = subprocess.run(
            [sys.executable, str(SCRIPT)],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("OUTLOOK_AGENDA_FEED_URL is required", result.stderr)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--raw", result.stdout)
        self.assertEqual(result.stderr, "")
        day = datetime.now(TZ).strftime("%Y%m%d")
        source = calendar(
            event("cli", f"DTSTART;VALUE=DATE:{day}\nSUMMARY:Synthetic CLI success")
        )
        with synthetic_server({"/feed": source.to_ical()}) as base_url:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--raw"],
                check=False,
                capture_output=True,
                text=True,
                env=dict(env, OUTLOOK_AGENDA_FEED_URL=base_url + "/feed"),
                timeout=30,
            )
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertIn("Synthetic CLI success", result.stdout)

    def test_mixed_floating_and_aware_endpoints_fail_safely(self):
        today = datetime.now(TZ).date()
        day = today.strftime("%Y%m%d")
        next_day = (today + timedelta(days=1)).strftime("%Y%m%d")
        cases = (
            (f"DTSTART:{day}T090000\nDTEND:{day}T020000Z", False),
            (f"DTSTART:{day}T010000Z\nDTEND:{day}T100000", False),
            (f"DTSTART;TZID=Asia/Tokyo:{day}T100000\nDTEND:{day}T020000Z", True),
            (f"DTSTART:{day}T090000\nDTEND:{day}T100000", True),
            (f"DTSTART;VALUE=DATE:{day}\nDTEND;VALUE=DATE:{next_day}", True),
        )
        feeds = {
            f"/{index}": calendar(
                event("PRIVATE", properties + "\nSUMMARY:PRIVATE")
            ).to_ical()
            for index, (properties, _) in enumerate(cases)
        }
        with synthetic_server(feeds) as base_url:
            for index, (_, valid) in enumerate(cases):
                with self.subTest(case=index):
                    result, out, err = self.run_main(
                        env={"OUTLOOK_AGENDA_FEED_URL": base_url + f"/{index}"}
                    )
                    if not valid:
                        self.assertEqual((result, out), (1, ""))
                        self.assertEqual(
                            err, "outlook-agenda: calendar parsing failed.\n"
                        )
                    else:
                        self.assertEqual((result, err), (0, ""))
                        self.assertIn("PRIVATE", out)
                        self.assertIn("all-day" if index == 4 else "09:00–10:00", out)

    def test_synthetic_fetch_parse_and_expansion_results(self):
        day = datetime.now(TZ).strftime("%Y%m%d")
        valid = event("ok", f"DTSTART;VALUE=DATE:{day}\nSUMMARY:Synthetic success")
        feeds = {
            "/ok": calendar(valid).to_ical(),
            "/empty": calendar().to_ical(),
            "/html": b"<html>PRIVATE</html>",
            "/truncated": b"BEGIN:VCALENDAR\nVERSION:2.0\n",
            "/multiple": b"BEGIN:VCALENDAR\nEND:VCALENDAR\n" * 2,
            "/missing-start": calendar(event("bad", "SUMMARY:PRIVATE")).to_ical(),
            "/missing-uid": (
                f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:{day}T090000\n"
                "END:VEVENT\nEND:VCALENDAR"
            ).encode(),
            "/invalid-date": (
                b"BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:PRIVATE\n"
                b"DTSTART:not-a-date\nEND:VEVENT\nEND:VCALENDAR"
            ),
            "/negative-duration": calendar(
                event("bad", f"DTSTART:{day}T090000\nDURATION:-PT1H")
            ).to_ical(),
            "/reversed-end": calendar(
                event("bad", f"DTSTART:{day}T100000\nDTEND:{day}T090000")
            ).to_ical(),
            "/end-and-duration": calendar(
                event(
                    "bad",
                    f"DTSTART:{day}T090000\nDTEND:{day}T100000\nDURATION:PT1H",
                )
            ).to_ical(),
            "/mismatched-dates": calendar(
                event("bad", f"DTSTART;VALUE=DATE:{day}\nDTEND:{day}T090000")
            ).to_ical(),
            "/unknown-timezone": calendar(
                event("bad", f"DTSTART;TZID=Synthetic/Unknown:{day}T090000")
            ).to_ical(),
            "/unknown-rdate-timezone": calendar(
                event(
                    "bad",
                    f"DTSTART:{day}T090000\nRDATE;TZID=Synthetic/Unknown:{day}T090000",
                )
            ).to_ical(),
            "/unknown-exdate-timezone": calendar(
                event(
                    "bad",
                    f"DTSTART:{day}T090000\nEXDATE;TZID=Synthetic/Unknown:{day}T090000",
                )
            ).to_ical(),
            "/invalid-interval": calendar(
                event("bad", f"DTSTART:{day}T090000\nRRULE:FREQ=DAILY;INTERVAL=0")
            ).to_ical(),
            "/invalid-count": calendar(
                event("bad", f"DTSTART:{day}T090000\nRRULE:FREQ=DAILY;COUNT=0")
            ).to_ical(),
            "/broken-series": calendar(
                valid,
                event("bad", f"DTSTART:{day}T090000\nRRULE:FREQ=DAILY;BYSETPOS=0"),
            ).to_ical(),
        }
        with synthetic_server(feeds) as base_url:
            cases = [
                ("/ok", 0, "Synthetic success"),
                ("/empty", 0, "No events in this window."),
                ("/failed", 1, "fetch failed."),
                ("/broken-series", 1, "calendar expansion failed."),
                *(
                    (path, 1, "calendar parsing failed.")
                    for path in feeds
                    if path not in ("/ok", "/empty", "/broken-series")
                ),
            ]
            for path, expected_code, message in cases:
                with self.subTest(path=path):
                    result, out, err = self.run_main(
                        env={"OUTLOOK_AGENDA_FEED_URL": base_url + path}
                    )
                    self.assertEqual(result, expected_code)
                    if expected_code:
                        self.assertEqual(out, "")
                        self.assertEqual(err, f"outlook-agenda: {message}\n")
                    else:
                        self.assertIn(message, out)
                        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
