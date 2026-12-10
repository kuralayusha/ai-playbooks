"""Daily brief playbook: ICS parser, weather (mocked open-meteo), due/catch-up logic, degraded sections,
reminders, overnight status, optional AI, and that secrets never reach logs or messages.

The playbook runs in-process; time is simulated with DAILY_BRIEF_NOW. Messages go to a MockHTTP server through a
real ntfy channel in a sandboxed install. Calendar and weather come from a small local HTTP server.
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "helpers"))
sys.path.insert(0, HERE)

from mocks import MockHTTP  # noqa: E402
from test_core import REPO, Sandbox, read, write  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "core", "lib"))
sys.dont_write_bytecode = True

BRIEF = os.path.join(REPO, "playbooks", "daily-brief")
_spec = importlib.util.spec_from_file_location("daily_brief_run", os.path.join(BRIEF, "run.py"))
br = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(br)

BERLIN = ZoneInfo("Europe/Berlin")
TOKEN = "SECRETTOKEN9f8e7d6c5b4a"


def ts(y, m, d, hh=0, mm=0, tz=BERLIN) -> float:
    return dt.datetime(y, m, d, hh, mm, tzinfo=tz).timestamp()


def ics(*events, extra="") -> str:
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n" + extra
            + "".join(f"BEGIN:VEVENT\r\n{e.strip()}\r\nEND:VEVENT\r\n" for e in events) + "END:VCALENDAR\r\n")


def day_events(text, y, m, d, tz=BERLIN):
    evs, bad = br.parse_ics(text, tz)
    found, cx = br.events_on(evs, dt.date(y, m, d), tz)
    return found, cx, bad


def lines(text, y, m, d, tz=BERLIN):
    found, _, _ = day_events(text, y, m, d, tz)
    return [br.event_line(e, dt.date(y, m, d)) for e in found]


class IcsParser(unittest.TestCase):
    def test_folded_lines_and_escapes(self):
        t = ics("UID:1\r\nDTSTART:20261207T090000\r\nDTEND:20261207T100000\r\n"
                "SUMMARY:Planning with a very long\r\n  title, folded\\, escaped\r\nLOCATION:Room 2")
        self.assertEqual(lines(t, 2026, 12, 7), ["09:00-10:00 Planning with a very long title, folded, escaped (Room 2)"])

    def test_all_day_single_and_multi(self):
        t = ics("UID:a\r\nDTSTART;VALUE=DATE:20261207\r\nDTEND;VALUE=DATE:20261208\r\nSUMMARY:Birthday",
                "UID:b\r\nDTSTART;VALUE=DATE:20261206\r\nDTEND;VALUE=DATE:20261209\r\nSUMMARY:Trip")
        self.assertEqual(lines(t, 2026, 12, 7), ["All day: Birthday", "All day: Trip"])
        self.assertEqual(lines(t, 2026, 12, 8), ["All day: Trip"])
        self.assertEqual(lines(t, 2026, 12, 9), [])  # DTEND is exclusive

    def test_all_day_without_end_is_one_day(self):
        t = ics("UID:a\r\nDTSTART;VALUE=DATE:20261207\r\nSUMMARY:X")
        self.assertEqual(lines(t, 2026, 12, 7), ["All day: X"])
        self.assertEqual(lines(t, 2026, 12, 8), [])

    def test_time_zones_utc_tzid_floating(self):
        t = ics("UID:u\r\nDTSTART:20261207T080000Z\r\nDTEND:20261207T090000Z\r\nSUMMARY:Utc",
                "UID:n\r\nDTSTART;TZID=America/New_York:20261207T030000\r\nDURATION:PT1H30M\r\nSUMMARY:NewYork",
                "UID:f\r\nDTSTART:20261207T120000\r\nDTEND:20261207T123000\r\nSUMMARY:Floating",
                "UID:w\r\nDTSTART;TZID=W. Europe Standard Time:20261207T130000\r\nSUMMARY:Windows",
                "UID:q\r\nDTSTART;TZID=\"/mozilla.org/20070129_1/Europe/Paris\":20261207T140000\r\nSUMMARY:Quoted")
        self.assertEqual(lines(t, 2026, 12, 7),
                         ["09:00-10:30 NewYork", "09:00-10:00 Utc", "12:00-12:30 Floating", "13:00 Windows", "14:00 Quoted"])

    def test_event_crossing_midnight_and_late_utc(self):
        t = ics("UID:a\r\nDTSTART:20261207T230000\r\nDTEND:20261208T020000\r\nSUMMARY:Party")
        self.assertEqual(lines(t, 2026, 12, 7), ["from 23:00 Party"])
        self.assertEqual(lines(t, 2026, 12, 8), ["until 02:00 Party"])
        late = ics("UID:b\r\nDTSTART:20261207T233000Z\r\nDTEND:20261208T003000Z\r\nSUMMARY:Late")
        self.assertEqual(lines(late, 2026, 12, 7), [])           # 00:30 on the 8th in Berlin
        self.assertEqual(lines(late, 2026, 12, 8), ["00:30-01:30 Late"])

    def test_daily_weekly_interval_count_until_exdate(self):
        t = ics("UID:d\r\nDTSTART:20261201T060000\r\nRRULE:FREQ=DAILY;INTERVAL=2;COUNT=3\r\nSUMMARY:Daily2",
                "UID:w\r\nDTSTART:20261102T090000\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE\r\nSUMMARY:Weekly",
                "UID:wu\r\nDTSTART:20261102T100000\r\nRRULE:FREQ=WEEKLY;UNTIL=20261130T235959\r\nSUMMARY:Until",
                "UID:wx\r\nDTSTART:20261102T110000\r\nRRULE:FREQ=WEEKLY\r\nEXDATE:20261207T110000\r\nSUMMARY:Skipped")
        self.assertEqual(lines(t, 2026, 12, 1), ["06:00 Daily2"])
        self.assertEqual(lines(t, 2026, 12, 2), ["09:00 Weekly"])        # a Wednesday
        self.assertEqual(lines(t, 2026, 12, 3), ["06:00 Daily2"])
        self.assertEqual(lines(t, 2026, 12, 5), ["06:00 Daily2"])
        self.assertEqual(lines(t, 2026, 12, 7), ["09:00 Weekly"])       # Until ended, Skipped excluded
        self.assertEqual(lines(t, 2026, 12, 9), ["09:00 Weekly"])
        self.assertEqual(lines(t, 2026, 12, 8), [])
        self.assertEqual(lines(t, 2026, 11, 30), ["09:00 Weekly", "10:00 Until", "11:00 Skipped"])
        self.assertEqual(lines(t, 2026, 12, 14), ["09:00 Weekly", "11:00 Skipped"])

    def test_weekly_interval_two(self):
        t = ics("UID:w\r\nDTSTART:20261102T090000\r\nRRULE:FREQ=WEEKLY;INTERVAL=2\r\nSUMMARY:Biweekly")
        self.assertEqual(lines(t, 2026, 11, 16), ["09:00 Biweekly"])
        self.assertEqual(lines(t, 2026, 11, 23), [])
        self.assertEqual(lines(t, 2026, 12, 14), ["09:00 Biweekly"])

    def test_monthly_yearly_and_ordinals(self):
        t = ics("UID:m\r\nDTSTART:20260115T100000\r\nRRULE:FREQ=MONTHLY\r\nSUMMARY:Rent",
                "UID:o\r\nDTSTART:20260105T180000\r\nRRULE:FREQ=MONTHLY;BYDAY=1MO\r\nSUMMARY:FirstMonday",
                "UID:l\r\nDTSTART:20260130T080000\r\nRRULE:FREQ=MONTHLY;BYDAY=-1FR\r\nSUMMARY:LastFriday",
                "UID:y\r\nDTSTART;VALUE=DATE:20201207\r\nRRULE:FREQ=YEARLY\r\nSUMMARY:Anniversary")
        self.assertEqual(lines(t, 2026, 12, 15), ["10:00 Rent"])
        self.assertEqual(lines(t, 2026, 12, 7), ["All day: Anniversary", "18:00 FirstMonday"])
        self.assertEqual(lines(t, 2026, 12, 25), ["08:00 LastFriday"])
        self.assertEqual(lines(t, 2026, 12, 8), [])

    def test_complex_rule_is_flagged_not_expanded(self):
        t = ics("UID:c\r\nDTSTART:20261207T090000\r\nRRULE:FREQ=MONTHLY;BYDAY=MO,TU;BYSETPOS=-1\r\nSUMMARY:Complex")
        found, cx, _ = day_events(t, 2026, 12, 7)
        self.assertEqual((len(found), cx), (1, 1))          # first occurrence only, and we say so
        found, cx, _ = day_events(t, 2026, 12, 14)
        self.assertEqual((len(found), cx), (0, 1))

    def test_recurrence_override_and_cancelled(self):
        t = ics("UID:s\r\nDTSTART:20261102T090000\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:Standup",
                "UID:s\r\nRECURRENCE-ID:20261207T090000\r\nDTSTART:20261207T150000\r\nDTEND:20261207T154500\r\n"
                "SUMMARY:Standup (moved)",
                "UID:s\r\nRECURRENCE-ID:20261214T090000\r\nDTSTART:20261214T090000\r\nSTATUS:CANCELLED\r\nSUMMARY:Standup")
        self.assertEqual(lines(t, 2026, 12, 7), ["15:00-15:45 Standup (moved)"])
        self.assertEqual(lines(t, 2026, 12, 14), [])
        self.assertEqual(lines(t, 2026, 12, 21), ["09:00 Standup"])

    def test_dst_spring_forward_day_and_recurrence(self):
        # Berlin: clocks jump 02:00 -> 03:00 on 2026-03-29. The day is 23 hours long.
        t = ics("UID:wl\r\nDTSTART:20260323T090000\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:Local9",
                "UID:wu\r\nDTSTART:20260323T080000Z\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:Utc8",
                "UID:e\r\nDTSTART:20260329T003000\r\nSUMMARY:Early",
                "UID:l\r\nDTSTART:20260328T233000\r\nDTEND:20260329T040000\r\nSUMMARY:Overnight")
        self.assertEqual(lines(t, 2026, 3, 23), ["09:00 Local9", "09:00 Utc8"])
        self.assertEqual(lines(t, 2026, 3, 30), ["09:00 Local9", "10:00 Utc8"])   # wall time kept vs. instant kept
        self.assertEqual(lines(t, 2026, 3, 29), ["until 04:00 Overnight", "00:30 Early"])
        self.assertEqual(lines(t, 2026, 3, 28), ["from 23:30 Overnight"])
        ws = dt.datetime(2026, 3, 29, tzinfo=BERLIN).astimezone(dt.timezone.utc)
        we = dt.datetime(2026, 3, 30, tzinfo=BERLIN).astimezone(dt.timezone.utc)
        self.assertEqual(we - ws, dt.timedelta(hours=23))

    def test_dst_fall_back_day(self):
        t = ics("UID:a\r\nDTSTART:20261025T023000\r\nSUMMARY:Ambiguous", "UID:b\r\nDTSTART:20261025T220000\r\nSUMMARY:Evening")
        self.assertEqual(lines(t, 2026, 10, 25), ["02:30 Ambiguous", "22:00 Evening"])

    def test_garbage_does_not_crash(self):
        t = ics("UID:a\r\nSUMMARY:No start", "UID:b\r\nDTSTART:not-a-date\r\nSUMMARY:Bad",
                "UID:c\r\nDTSTART:20261207T090000\r\nSUMMARY:Good")
        found, cx, bad = day_events(t, 2026, 12, 7)
        self.assertEqual((len(found), bad), (1, 2))
        self.assertEqual(br.parse_ics("", BERLIN), ([], 0))

    def test_alarm_inside_event_is_ignored(self):
        t = ics("UID:a\r\nDTSTART:20261207T090000\r\nSUMMARY:Real\r\nBEGIN:VALARM\r\nTRIGGER:-PT15M\r\n"
                "SUMMARY:Alarm text\r\nEND:VALARM")
        self.assertEqual(lines(t, 2026, 12, 7), ["09:00 Real"])


class Content:
    """Local HTTP server for calendar and weather. routes: path -> (status, body str or dict)."""

    def __init__(self):
        self.routes, self.hits = {}, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                r = outer.routes.get(self.path.split("?")[0])
                if r is None:
                    code, body = 404, b"nope"
                else:
                    code = r[0]
                    body = (json.dumps(r[1]) if isinstance(r[1], (dict, list)) else r[1]).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


GEO_OK = {"results": [{"name": "Berlin", "latitude": 52.52, "longitude": 13.41, "country": "Germany"}]}
WEATHER_OK = {"current": {"temperature_2m": 6.4, "weather_code": 61},
              "daily": {"temperature_2m_max": [9.2], "temperature_2m_min": [3.1],
                        "precipitation_probability_max": [70], "weather_code": [63]},
              "hourly": {"time": [f"2026-12-07T{h:02d}:00" for h in range(24)],
                         "precipitation_probability": [10] * 14 + [70] + [20] * 9}}
TODAY_ICS = ics("UID:1\r\nDTSTART:20261207T090000\r\nDTEND:20261207T093000\r\nSUMMARY:Standup\r\nLOCATION:Room 2",
                "UID:2\r\nDTSTART;VALUE=DATE:20261207\r\nSUMMARY:Mum birthday",
                "UID:3\r\nDTSTART:20261207T140000\r\nDTEND:20261207T150000\r\nSUMMARY:Dentist visit")


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.s = Sandbox()
        self.http = MockHTTP()
        self.web = Content()
        self.s.aipb("init", "--scope", "user")
        self.s.aipb("channel", "add", "ntfy", "--answers",
                    self.s.answers(NTFY_SERVER=self.http.url, NTFY_TOPIC="brief-topic"))
        self.pdir = os.path.join(self.s.root, "playbooks", "daily-brief")
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, "".join(ln for ln in read(core_env).splitlines(True) if not ln.startswith("TIMEZONE="))
              + "TIMEZONE=Europe/Berlin\n")
        self.web.routes[f"/{TOKEN}/basic.ics"] = (200, TODAY_ICS)
        self.web.routes["/geo/v1/search"] = (200, GEO_OK)
        self.web.routes["/wx/v1/forecast"] = (200, WEATHER_OK)
        self.status_rows = []
        self.ai_prompts = []
        self.ai_result = None

    def tearDown(self):
        self.http.close()
        self.web.close()
        self.s.cleanup()

    @property
    def cal_url(self):
        return f"{self.web.url}/{TOKEN}/basic.ics"

    def install(self, calendar=True, **kv):
        answers = dict(CHANNELS="ntfy", WEATHER_CITY="Berlin")
        if calendar:
            answers["CALENDAR_URLS"] = self.cal_url
        answers.update(kv)
        self.s.aipb("install", BRIEF, "--answers", self.s.answers(**answers))

    def go(self, now, expect_rc=0, notify_result=None):
        env = dict(self.s.env, AIPB_CONFIG=os.path.join(self.pdir, "config.env"),
                   AIPB_SECRETS=os.path.join(self.s.root, "secrets", "daily-brief.env"),
                   AIPB_STATE=os.path.join(self.pdir, "state.json"),
                   AIPB_CORE_ENV=os.path.join(self.s.root, "config", "core.env"), DAILY_BRIEF_NOW=str(now),
                   DAILY_BRIEF_WEATHER_BASE=self.web.url + "/wx", DAILY_BRIEF_GEO_BASE=self.web.url + "/geo")

        def fake_ask(prompt, **kw):
            self.ai_prompts.append(prompt)
            return self.ai_result

        out = io.StringIO()
        patches = [mock.patch.dict(os.environ, env), mock.patch.object(br.manager, "status",
                                                                       return_value=self.status_rows),
                   mock.patch.object(br.ai, "ask", side_effect=fake_ask)]
        if notify_result is not None:
            patches.append(mock.patch.object(br.notify, "send", return_value=notify_result))
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(out):
            for p in patches:
                stack.enter_context(p)
            rc = br.main()
        self.assertEqual(rc, expect_rc, out.getvalue())
        self.out = out.getvalue()
        return self.out

    def sent(self):
        return [r["json"] for r in self.http.requests if r["method"] == "POST" and r["path"] == "/"]

    def state(self):
        return json.loads(read(os.path.join(self.pdir, "state.json")))

    def last(self):
        return self.sent()[-1]

    # --- the message ---------------------------------------------------------------------------

    def test_full_brief(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertEqual(len(self.sent()), 1)
        m = self.last()
        self.assertTrue(m["title"].endswith("Today: Monday 7 December"), m["title"])
        body = m["message"]
        self.assertIn("All day: Mum birthday", body)
        self.assertIn("09:00-09:30 Standup (Room 2)", body)
        self.assertLess(body.index("09:00-09:30"), body.index("14:00-15:00"))
        self.assertIn("Berlin: Rain, 3 to 9°C (now 6°C)", body)
        self.assertIn("Rain chance up to 70% around 14:00", body)
        self.assertIn("All quiet", body)
        self.assertIn("first brief", body)
        self.assertNotIn("REMINDERS", body, "no reminders file: section is skipped")

    def test_imperial_units(self):
        self.install(UNITS="imperial")
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("°F", self.last()["message"])
        self.assertIn("temperature_unit=fahrenheit", " ".join(self.web.hits))

    def test_tomorrows_first_event_when_today_is_empty(self):
        self.web.routes[f"/{TOKEN}/basic.ics"] = (200, ics("UID:1\r\nDTSTART:20261208T081500\r\nSUMMARY:Flight",
                                                           "UID:2\r\nDTSTART:20261208T120000\r\nSUMMARY:Lunch"))
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("Nothing today. Tomorrow starts with: 08:15 Flight", self.last()["message"])
        self.assertNotIn("Lunch", self.last()["message"])

    def test_empty_everywhere_still_says_something(self):
        self.web.routes[f"/{TOKEN}/basic.ics"] = (200, ics())
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("No events today.", self.last()["message"])

    def test_no_sections_configured(self):
        self.install(calendar=False, WEATHER_CITY="")
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertNotIn("CALENDAR", self.last()["message"])
        self.assertIn("All quiet", self.last()["message"])

    def test_complex_rules_are_admitted(self):
        self.web.routes[f"/{TOKEN}/basic.ics"] = (200, ics(
            "UID:c\r\nDTSTART:20261201T090000\r\nRRULE:FREQ=MONTHLY;BYSETPOS=1;BYDAY=MO,TU\r\nSUMMARY:Odd"))
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("can't read, so some occurrences may be missing", self.last()["message"])

    def test_two_calendars_one_broken(self):
        self.install(CALENDAR_URLS=f"{self.cal_url} {self.web.url}/gone/basic.ics")
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("Standup", body)
        self.assertIn("calendar 2: the address was refused (HTTP 404)", body)

    # --- due logic -------------------------------------------------------------------------------

    def test_due_after_brief_time_once_per_day(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))                       # first run: at once
        self.assertEqual(len(self.sent()), 1)
        start = ts(2026, 12, 7, 7, 40)
        for i in range(120):                                   # rest of the day, every 10 minutes
            self.go(start + i * 600)
        self.assertEqual(len(self.sent()), 1)
        self.go(ts(2026, 12, 8, 7, 20))                        # before BRIEF_TIME: not yet
        self.assertEqual(len(self.sent()), 1)
        self.go(ts(2026, 12, 8, 7, 34))
        self.assertEqual(len(self.sent()), 2)
        self.assertTrue(self.last()["title"].endswith("Today: Tuesday 8 December"))
        self.assertNotIn("first brief", self.last()["message"])

    def test_first_run_sends_immediately_even_at_night(self):
        self.install()
        self.go(ts(2026, 12, 7, 2, 0))
        self.assertEqual(len(self.sent()), 1)

    def test_custom_brief_time(self):
        self.install(BRIEF_TIME="06:00")
        self.go(ts(2026, 12, 7, 5, 0))
        self.go(ts(2026, 12, 8, 5, 50))
        self.assertEqual(len(self.sent()), 1)
        self.go(ts(2026, 12, 8, 6, 4))
        self.assertEqual(len(self.sent()), 2)

    def test_catch_up_after_downtime_but_not_in_the_evening(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.go(ts(2026, 12, 8, 14, 12))                       # server was down all morning
        self.assertEqual(len(self.sent()), 2)
        self.assertTrue(self.last()["title"].endswith("Today: Tuesday 8 December"))
        self.go(ts(2026, 12, 9, 21, 5))                        # too late for a morning brief
        self.assertEqual(len(self.sent()), 2)
        self.go(ts(2026, 12, 10, 7, 32))
        self.assertEqual(len(self.sent()), 3)

    def test_local_day_not_utc_day(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.go(ts(2026, 12, 8, 0, 20))     # 23:20 UTC on the 7th, already the 8th in Berlin; too early anyway
        self.assertEqual(len(self.sent()), 1)

    def test_dst_change_keeps_local_time(self):
        self.install()
        self.go(ts(2026, 3, 27, 7, 31))
        self.go(ts(2026, 3, 28, 7, 31))
        self.go(ts(2026, 3, 29, 7, 20))     # clocks went forward at 02:00; 07:20 local is still early
        self.assertEqual(len(self.sent()), 2)
        self.go(ts(2026, 3, 29, 7, 31))
        self.assertEqual(len(self.sent()), 3)

    def test_failed_delivery_is_retried_same_day_then_dropped(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31), expect_rc=2, notify_result={"ntfy": "connection refused"})
        self.assertTrue(self.state()["pending"])
        self.assertEqual(len(self.sent()), 0)
        self.go(ts(2026, 12, 7, 7, 41), expect_rc=2, notify_result={"ntfy": "still down"})
        self.go(ts(2026, 12, 7, 7, 51))                        # channel works again
        self.assertEqual(len(self.sent()), 1)
        self.assertIsNone(self.state()["pending"])
        self.go(ts(2026, 12, 7, 8, 1))
        self.assertEqual(len(self.sent()), 1, "not sent twice")
        # a brief that never got through is not delivered a day late
        self.go(ts(2026, 12, 8, 7, 31), expect_rc=2, notify_result={"ntfy": "down"})
        self.go(ts(2026, 12, 9, 7, 20))
        self.assertIsNone(self.state()["pending"])
        self.assertEqual(len(self.sent()), 1)

    def test_bad_config_is_rc1(self):
        self.install(BRIEF_TIME="25:99")
        out = self.go(ts(2026, 12, 7, 7, 31), expect_rc=1)
        self.assertIn("BRIEF_TIME", out)
        self.assertEqual(len(self.sent()), 0)

    def test_config_validation(self):
        for bad in ({"UNITS": "kelvin"},
                    {"CALENDAR_URLS": "ftp://nope"}):
            with self.assertRaises(br.ConfigError):
                br.load_config(bad)
        with self.assertRaises(br.ConfigError):
            br.load_config({}, "Not/AZone")
        c = br.load_config({"CALENDAR_URLS": "webcal://h/a.ics, https://h/b.ics"})
        self.assertEqual(c["urls"], ["https://h/a.ics", "https://h/b.ics"])
        self.assertEqual(c["brief_minutes"], 7 * 60 + 30)

    # --- weather ---------------------------------------------------------------------------------

    def test_geocode_is_cached_and_redone_for_a_new_city(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.go(ts(2026, 12, 8, 7, 31))
        self.assertEqual(len([h for h in self.web.hits if h.startswith("/geo/")]), 1)
        self.assertEqual(len([h for h in self.web.hits if h.startswith("/wx/")]), 2)
        self.assertIn("latitude=52.52", " ".join(h for h in self.web.hits if h.startswith("/wx/")))
        self.assertEqual(self.state()["geo"]["city"], "Berlin")
        cfg = os.path.join(self.pdir, "config.env")
        write(cfg, read(cfg).replace("WEATHER_CITY=Berlin", "WEATHER_CITY=Paris"))
        self.go(ts(2026, 12, 9, 7, 31))
        self.assertEqual(len([h for h in self.web.hits if h.startswith("/geo/")]), 2)

    def test_unknown_city_and_weather_down(self):
        self.web.routes["/geo/v1/search"] = (200, {})
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("Weather unavailable: I couldn't find a place called 'Berlin'", body)
        self.assertIn("Standup", body, "other sections survive")
        self.web.routes["/geo/v1/search"] = (200, GEO_OK)
        self.web.routes["/wx/v1/forecast"] = (503, "busy")
        self.go(ts(2026, 12, 8, 7, 31))
        self.assertIn("Weather unavailable: the service answered HTTP 503", self.last()["message"])
        self.web.routes["/wx/v1/forecast"] = (200, {"surprise": 1})
        self.go(ts(2026, 12, 9, 7, 31))
        self.assertIn("Weather unavailable: the weather service answered in a format", self.last()["message"])

    def test_weather_server_unreachable(self):
        self.install()
        self.web.close()
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("Calendar unavailable: the address didn't answer", body)
        self.assertIn("Weather unavailable: the address didn't answer", body)
        self.assertIn("All quiet", body)
        self.web = Content()  # so tearDown can close it

    # --- degraded calendar -----------------------------------------------------------------------

    def test_calendar_errors_are_named(self):
        self.web.routes[f"/{TOKEN}/basic.ics"] = (404, "gone")
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("Calendar unavailable: the address was refused (HTTP 404)", body)
        self.assertIn("Berlin:", body)
        self.web.routes[f"/{TOKEN}/basic.ics"] = (200, "<html>sign in</html>")
        self.go(ts(2026, 12, 8, 7, 31))
        self.assertIn("not with a calendar", self.last()["message"])

    # --- reminders -------------------------------------------------------------------------------

    def reminders(self, content):
        os.makedirs(os.path.join(self.s.root, "state"), exist_ok=True)
        write(os.path.join(self.s.root, "state", "reminders.json"),
              content if isinstance(content, str) else json.dumps(content))

    def test_reminders_present(self):
        self.reminders([
            {"id": "a", "text": "Call the plumber", "due": "2026-12-07T17:00:00+01:00"},
            {"id": "b", "text": "Buy milk", "due": "2026-12-07T08:15:00"},
            {"id": "c", "text": "Tomorrow thing", "due": "2026-12-08T09:00:00+01:00"},
            {"id": "d", "text": "Pay rent", "due": "2026-12-07"},
            {"id": "e", "text": "Already done", "due": "2026-12-07T09:00:00", "done": True},
            {"id": "f", "text": "UTC one", "due": "2026-12-07T10:00:00Z"},
            {"id": "g", "text": "broken", "due": "soon"}, "junk"])
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        i = body.index("REMINDERS")
        sect = body[i:body.index("OVERNIGHT")]
        self.assertIn("- Pay rent\n- 08:15 Buy milk\n- 11:00 UTC one\n- 17:00 Call the plumber", sect)
        self.assertNotIn("Tomorrow", sect)
        self.assertNotIn("Already done", sect)

    def test_reminders_wrapped_in_dict_and_empty(self):
        self.reminders({"reminders": []})
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("Nothing due today.", self.last()["message"])

    def test_reminders_absent_or_corrupt(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertNotIn("REMINDERS", self.last()["message"])
        self.reminders("{not json")
        self.go(ts(2026, 12, 8, 7, 31))
        self.assertIn("Reminders unavailable: the reminders file could not be read", self.last()["message"])
        self.reminders('"a string"')
        self.go(ts(2026, 12, 9, 7, 31))
        self.assertIn("Reminders unavailable", self.last()["message"])

    # --- overnight -------------------------------------------------------------------------------

    def test_overnight_problems_first_with_and_without_summary(self):
        self.status_rows = [
            {"id": "uptime", "last_rc": 0, "summary": {"status": "ok", "line": "all up", "stale": False}},
            {"id": "server-watch", "last_rc": 0, "summary": {"status": "warning", "line": "disk 91% full"}},
            {"id": "backup", "last_rc": 0, "summary": {"status": "critical", "line": "last backup 3 days old"}},
            {"id": "expiry-watch", "last_rc": 0, "summary": {"status": "ok", "line": "fine", "stale": True}},
            {"id": "old-style", "last_rc": 2},
            {"id": "quiet-old-style", "last_rc": 0},
            {"id": "never-ran", "last_rc": None, "last_run": None},
            {"id": "daily-brief", "last_rc": 1}]
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        sect = body[body.index("OVERNIGHT"):]
        order = [sect.index(x) for x in ("PROBLEM backup", "PROBLEM old-style", "warning server-watch",
                                         "warning expiry-watch")]
        self.assertEqual(order[:2], sorted(order[:2]))
        self.assertLess(order[1], order[2])
        self.assertIn("last backup 3 days old", sect)
        self.assertIn("the last run failed (code 2)", sect)
        self.assertIn("no recent update", sect)
        self.assertNotIn("all up", sect)
        self.assertNotIn("daily-brief", sect)
        self.assertNotIn("All quiet", sect)

    def test_overnight_all_quiet_and_status_failure(self):
        self.status_rows = [{"id": "uptime", "last_rc": 0, "summary": {"status": "ok", "line": "up"}}]
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("All quiet (1 other playbook checked).", self.last()["message"])
        with mock.patch.object(br.manager, "status", side_effect=RuntimeError("boom")):
            with mock.patch.dict(os.environ, {"AIPB_CONFIG": os.path.join(self.pdir, "config.env")}):
                with self.assertRaises(br.SectionError):
                    br.section_overnight(self.s.root, br.fresh_state(), 0, BERLIN, "daily-brief")

    def test_incidents_opened_and_resolved(self):
        inc_dir = os.path.join(self.s.root, "playbooks", "server-watch")
        os.makedirs(inc_dir)
        opened = ts(2026, 12, 7, 3, 12)
        write(os.path.join(inc_dir, "incidents.json"), json.dumps({"version": 1, "incidents": {
            "disk:/": {"announced": True, "status": "open", "title": "Disk / is 96% full", "opened_at": opened},
            "old": {"announced": True, "status": "open", "title": "Old problem", "opened_at": opened - 5 * 86400},
            "hidden": {"announced": False, "status": "open", "title": "Never announced", "opened_at": opened}}}))
        write(os.path.join(inc_dir, "junk"), "")
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        sect = self.last()["message"].split("OVERNIGHT")[1]
        self.assertIn("opened at 03:12, still open: Disk / is 96% full", sect)
        self.assertIn("still open since 02 Dec", sect)
        self.assertNotIn("Never announced", sect)
        write(os.path.join(inc_dir, "incidents.json"), json.dumps({"version": 1, "incidents": {}}))
        self.go(ts(2026, 12, 8, 7, 31))
        sect = self.last()["message"].split("OVERNIGHT")[1]
        self.assertIn("resolved since the last brief: Disk / is 96% full", sect)
        self.go(ts(2026, 12, 9, 7, 31))
        self.assertNotIn("resolved since", self.last()["message"])
        write(os.path.join(inc_dir, "incidents.json"), "{broken")   # unreadable: best effort, no failure
        self.go(ts(2026, 12, 10, 7, 31))
        self.assertIn("All quiet", self.last()["message"])

    # --- AI --------------------------------------------------------------------------------------

    def test_ai_off_never_calls(self):
        self.install()
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertEqual(self.ai_prompts, [])
        self.assertNotIn("TOP 3", self.last()["message"])

    def test_ai_on_adds_priorities_without_calendar_details(self):
        self.reminders([{"id": "a", "text": "Call the plumber", "due": "2026-12-07T17:00:00+01:00"}])
        self.ai_result = br.ai.AiResult(True, "1. Call the plumber\n2. Dentist\n3. Rain gear", "")
        self.install(BRIEF_AI="on")
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertTrue(body.startswith("TOP 3 FOR TODAY (written by AI from the facts below, unverified)"))
        self.assertIn("1. Call the plumber", body)
        self.assertEqual(len(self.ai_prompts), 1)
        p = self.ai_prompts[0]
        self.assertNotIn("Standup", p)
        self.assertNotIn("Dentist visit", p)
        self.assertNotIn("Mum birthday", p)
        self.assertIn("3 event(s) today (details withheld)", p)
        self.assertIn("Call the plumber", p)
        self.assertNotIn(TOKEN, p)

    def test_ai_with_calendar_details_when_asked(self):
        self.ai_result = br.ai.AiResult(True, "1. a\n2. b\n3. c", "")
        self.install(BRIEF_AI="on", BRIEF_AI_INCLUDE_CALENDAR="on")
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("Standup", self.ai_prompts[0])
        self.assertNotIn(TOKEN, self.ai_prompts[0])

    def test_ai_failure_still_sends_the_brief(self):
        self.ai_result = br.ai.AiResult(False, "", "daily AI budget reached")
        self.install(BRIEF_AI="on")
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("AI priorities unavailable: daily AI budget reached.", body)
        self.assertIn("Standup", body)
        self.assertNotIn("TOP 3", body)

    def test_ai_exception_is_contained(self):
        self.install(BRIEF_AI="on")
        self.ai_result = None      # fake_ask returns None -> attribute error inside ai_priorities
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("AI priorities unavailable", self.last()["message"])

    # --- secrets ---------------------------------------------------------------------------------

    def test_calendar_address_never_in_logs_messages_state(self):
        self.install()
        out = self.go(ts(2026, 12, 7, 7, 31))
        self.web.routes[f"/{TOKEN}/basic.ics"] = (404, "x")
        out += self.go(ts(2026, 12, 8, 7, 31))
        self.web.routes[f"/{TOKEN}/basic.ics"] = (200, ics(f"UID:1\r\nDTSTART:20261209T090000\r\nSUMMARY:see {self.cal_url}"))
        out += self.go(ts(2026, 12, 9, 7, 31))
        for chunk in (out, json.dumps(self.sent()), read(os.path.join(self.pdir, "state.json")),
                      read(os.path.join(self.pdir, "config.env"))):
            self.assertNotIn(TOKEN, chunk)
        self.assertIn(TOKEN, read(os.path.join(self.s.root, "secrets", "daily-brief.env")))
        mode = os.stat(os.path.join(self.s.root, "secrets", "daily-brief.env")).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_bad_secret_url_error_does_not_show_the_value(self):
        self.install(CALENDAR_URLS="ftp://host/private-" + TOKEN)
        out = self.go(ts(2026, 12, 7, 7, 31), expect_rc=1)
        self.assertNotIn(TOKEN, out)
        self.assertIn("CALENDAR_URLS entry 1", out)

    # --- flexible schedule, days and parts ---------------------------------------------------------

    def test_several_times_a_day_and_catch_up_to_the_next_time(self):
        self.install(BRIEF_TIMES="18:00, 07:00")
        self.go(ts(2026, 12, 7, 7, 31))                        # first run: at once; 07:00 counts as served
        self.assertIn("After this it arrives every day at 07:00, 18:00.", self.last()["message"])
        self.go(ts(2026, 12, 7, 12, 0))
        self.assertEqual(len(self.sent()), 1)
        self.go(ts(2026, 12, 7, 18, 4))
        self.assertEqual(len(self.sent()), 2)
        self.go(ts(2026, 12, 7, 18, 14))
        self.assertEqual(len(self.sent()), 2, "once per time")
        self.go(ts(2026, 12, 8, 6, 54))
        self.assertEqual(len(self.sent()), 2)
        self.go(ts(2026, 12, 8, 12, 4))                        # server was off at 07:00: caught up, once
        self.assertEqual(len(self.sent()), 3)
        self.go(ts(2026, 12, 8, 12, 14))
        self.assertEqual(len(self.sent()), 3)
        self.go(ts(2026, 12, 9, 7, 4))
        self.go(ts(2026, 12, 9, 18, 4))
        self.assertEqual(len(self.sent()), 5)

    def test_first_run_at_night_still_leaves_todays_times(self):
        self.install(BRIEF_TIMES="07:00,18:00")
        self.go(ts(2026, 12, 7, 2, 0))
        self.go(ts(2026, 12, 7, 7, 4))
        self.assertEqual(len(self.sent()), 2)

    def test_every_hour_inside_a_window(self):
        self.install(BRIEF_EVERY_HOURS="1", BRIEF_FROM="08:00", BRIEF_TO="10:00")
        self.go(ts(2026, 12, 7, 7, 50))                        # first run
        for hh, mm, total in ((8, 4, 2), (8, 14, 2), (9, 4, 3), (9, 54, 3), (10, 4, 4), (11, 4, 4), (15, 4, 4)):
            self.go(ts(2026, 12, 7, hh, mm))
            self.assertEqual(len(self.sent()), total, (hh, mm))
        self.go(ts(2026, 12, 8, 7, 54))
        self.assertEqual(len(self.sent()), 4)
        self.go(ts(2026, 12, 8, 8, 4))
        self.assertEqual(len(self.sent()), 5)

    def test_slot_arithmetic(self):
        base = {"CHANNELS": "x"}
        self.assertEqual(br.load_config({**base, "BRIEF_EVERY_HOURS": "2", "BRIEF_FROM": "08:00", "BRIEF_TO": "13:00"})["slots"],
                         [480, 600, 720])
        self.assertEqual(br.load_config({**base, "BRIEF_EVERY_HOURS": "3"})["slots"], [420, 600, 780, 960, 1140, 1320])
        self.assertEqual(br.load_config({**base, "BRIEF_TIMES": "06:30 06:30 18:00"})["slots"], [390, 1080])
        self.assertEqual(br.load_config({**base, "BRIEF_TIME": "06:30"})["slots"], [390])
        self.assertEqual(br.load_config({**base, "BRIEF_TIMES": "08:00"})["brief_minutes"], 480)

    def test_days_filter(self):
        self.install(BRIEF_DAYS="weekdays")
        self.go(ts(2026, 12, 11, 7, 31))                       # Friday: first run
        self.go(ts(2026, 12, 12, 7, 34))                       # Saturday
        self.go(ts(2026, 12, 13, 7, 34))                       # Sunday
        self.assertEqual(len(self.sent()), 1)
        self.go(ts(2026, 12, 14, 7, 34))                       # Monday
        self.assertEqual(len(self.sent()), 2)
        self.assertEqual(br.parse_days("weekends"), {5, 6})
        self.assertEqual(br.parse_days("Mon, wednesday,FRI"), {0, 2, 4})
        self.assertEqual(br.parse_days("daily"), set(range(7)))

    def test_only_some_sections(self):
        self.install(SECTIONS="weather, calendar")
        self.go(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("CALENDAR", body)
        self.assertIn("WEATHER", body)
        self.assertNotIn("OVERNIGHT", body)
        self.assertLess(body.index("CALENDAR"), body.index("WEATHER"))

    def test_unselected_part_is_not_even_fetched(self):
        self.install(SECTIONS="overnight")
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertEqual(self.web.hits, [])
        self.assertIn("All quiet", self.last()["message"])
        self.assertNotIn("WEATHER", self.last()["message"])

    def test_nothing_selected_still_says_something(self):
        self.install(calendar=False, WEATHER_CITY="", SECTIONS="calendar")
        self.go(ts(2026, 12, 7, 7, 31))
        self.assertIn("Nothing to show", self.last()["message"])

    def test_new_settings_are_validated(self):
        base = {"CHANNELS": "x"}
        for bad in ({"BRIEF_TIMES": "07:00", "BRIEF_EVERY_HOURS": "2"}, {"BRIEF_TIMES": "07:00, 25:00"},
                    {"BRIEF_EVERY_HOURS": "0"}, {"BRIEF_EVERY_HOURS": "13"}, {"BRIEF_EVERY_HOURS": "x"},
                    {"BRIEF_EVERY_HOURS": "1", "BRIEF_FROM": "20:00", "BRIEF_TO": "08:00"},
                    {"BRIEF_DAYS": "funday"}, {"SECTIONS": "weather,stocks"}):
            with self.assertRaises(br.ConfigError, msg=str(bad)):
                br.load_config({**base, **bad})

    def test_old_state_without_slot_does_not_send_twice(self):
        c = br.load_config({"CHANNELS": "x"})
        c["tz"] = BERLIN
        st = br.fresh_state()
        st["last_brief"] = "2026-12-07"                        # written by an earlier version: no last_slot
        self.assertFalse(br.brief_due(st, c, ts(2026, 12, 7, 9, 0)))
        self.assertTrue(br.brief_due(st, c, ts(2026, 12, 8, 7, 31)))

    # --- language -----------------------------------------------------------------------------------

    def set_language(self, code):
        core_env = os.path.join(self.s.root, "config", "core.env")
        write(core_env, "".join(ln for ln in read(core_env).splitlines(True) if not ln.startswith("LANGUAGE="))
              + f"LANGUAGE={code}\n")

    def real_run(self, now):
        self.s.aipb("run", "daily-brief", env={
            "DAILY_BRIEF_NOW": str(now), "DAILY_BRIEF_WEATHER_BASE": self.web.url + "/wx",
            "DAILY_BRIEF_GEO_BASE": self.web.url + "/geo"})

    def test_turkish_brief_through_aipb_run(self):
        self.install()
        self.set_language("tr")
        self.real_run(ts(2026, 12, 7, 7, 31))
        m = self.last()
        self.assertTrue(m["title"].endswith("Bugün: 7 Aralık Pazartesi"), m["title"])
        body = m["message"]
        for want in ("TAKVİM", "Tüm gün: Mum birthday", "09:00-09:30 Standup (Room 2)", "HAVA DURUMU",
                     "Berlin: Yağmur, 3 ile 9°C arası (şu an 6°C)", "Yağmur ihtimali en çok %70, saat 14:00 civarı.",
                     "GECE BOYUNCA", "Her şey sakin.", "Bu ilk özetiniz."):
            self.assertIn(want, body)
        self.assertNotIn("CALENDAR", body)

    def test_turkish_failures_are_turkish_too(self):
        self.web.routes[f"/{TOKEN}/basic.ics"] = (404, "gone")
        self.install()
        self.set_language("tr")
        self.real_run(ts(2026, 12, 7, 7, 31))
        self.assertIn("Takvim alınamadı: adres reddedildi (HTTP 404)", self.last()["message"])

    def test_broken_translation_falls_back_to_english_per_message(self):
        self.install()
        self.set_language("tr")
        path = os.path.join(self.pdir, "code", "messages", "tr.json")
        cat = json.loads(read(path))
        cat["brief.title"] = "Bugün: {tarih}"                  # wrong placeholder
        write(path, json.dumps(cat, ensure_ascii=False))
        self.real_run(ts(2026, 12, 7, 7, 31))
        m = self.last()
        self.assertTrue(m["title"].endswith("Today: 7 Aralık Pazartesi"), m["title"])   # English text, Turkish names
        self.assertIn("TAKVİM", m["message"])

    def test_users_own_wording_wins(self):
        self.install()
        self.set_language("tr")
        write(os.path.join(self.pdir, "messages.json"),
              json.dumps({"section.weather": "WX", "section.overnight": "Server {oops"}))
        self.real_run(ts(2026, 12, 7, 7, 31))
        body = self.last()["message"]
        self.assertIn("WX\n- Berlin", body)
        self.assertIn("GECE BOYUNCA", body)                    # a broken custom line never breaks the brief

    def test_catalogs_are_complete_and_every_key_is_defined(self):
        import re
        from aipb import i18n
        self.assertEqual(i18n.check(BRIEF), [])
        en = json.loads(read(os.path.join(BRIEF, "messages", "en.json")))
        code = read(os.path.join(BRIEF, "run.py"))
        used = set(re.findall(r"\bt\(\s*\"([a-z_.]+)\"", code)) | set(re.findall(r"\bt\(\"([a-z_]+\.)\" \+", code))
        for key in used:
            if key.endswith("."):
                self.assertTrue(any(k.startswith(key) for k in en), key)
            else:
                self.assertIn(key, en)
        for i in range(7):
            self.assertIn(f"weekday.{i}", en)
            self.assertIn(f"weekday_short.{i}", en)
        for i in range(1, 13):
            self.assertIn(f"month.{i}", en)
            self.assertIn(f"month_short.{i}", en)
        for code_ in br.WMO_CODES:
            self.assertIn(f"wmo.{code_}", en)


class InstallTests(unittest.TestCase):
    def test_install_run_uninstall_leaves_no_trace(self):
        s = Sandbox()
        try:
            s.aipb("init", "--scope", "user")
            before = s.snapshot()
            s.aipb("install", BRIEF, "--answers", s.answers(CHANNELS="ntfy"))
            self.assertIn("daily-brief", s.crontab())
            s.aipb("uninstall", "daily-brief", "--data", "delete")
            self.assertEqual(s.snapshot(), before)
        finally:
            s.cleanup()

    def test_autonomy_and_manifest(self):
        m = json.loads(read(os.path.join(BRIEF, "playbook.json")))
        self.assertEqual(m["autonomy_max"], 0)
        self.assertEqual(m["data"]["history_default"], "none")
        keys = {q["key"] for q in m["questions"]}
        self.assertTrue({"BRIEF_TIME", "CALENDAR_URLS", "WEATHER_CITY", "BRIEF_AI",
                         "BRIEF_AI_INCLUDE_CALENDAR"} <= keys)
        self.assertTrue(next(q for q in m["questions"] if q["key"] == "CALENDAR_URLS")["secret"])


# v0.4: in-process load_config()/main() ask the delivery layer for the channels (DESIGN.md §25); tests that run
# the playbook through `aipb run` set a real route instead (Sandbox.set_route / the CHANNELS install shortcut).
from route import use_route  # noqa: E402

_ROUTE = use_route("ntfy")


def setUpModule():
    _ROUTE.start()


def tearDownModule():
    _ROUTE.stop()


if __name__ == "__main__":
    unittest.main()
