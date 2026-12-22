"""Notification authority: temporary database, fake delivery. Nothing is shown on the machine running the tests."""
import json
import subprocess
from datetime import datetime

import pytest

import database
import notifications as nt
import whatsapp_agent
from test_control_center import TOKEN, act, web  # noqa: F401
from test_whatsapp_reliability import _isolated, payload, sql, tr  # noqa: F401

SCOPE = "user:oracle-owner"
NOON = datetime(2026, 3, 4, 12, 0).timestamp()      # a Wednesday, local time


class Mac:
    def __init__(self, *results):
        self.shown, self.results = [], list(results)

    def __call__(self, title, body):
        self.shown.append((title, body))
        result = self.results.pop(0) if self.results else "sent"
        if result == "boom":
            raise RuntimeError("x")
        return result


def enable(**over):
    database.init_database()
    nt.set_preferences({"enabled": True, "daily_briefing": "", **over}, owner_authorized=True)


def promise(text="send the file", due="2026-03-04"):
    return database.add_promise("someone", text, due)


def rows():
    return sql("SELECT * FROM oracle_notifications ORDER BY id")


def tick(mac, at=NOON):
    return nt.tick(at, scope=SCOPE, deliver=mac)


def test_nothing_is_delivered_until_the_owner_enables_it():
    database.init_database()
    promise()
    mac = Mac()
    assert tick(mac) == {"sent": 0, "failed": 0, "uncertain": 0} and mac.shown == []
    assert [(r["kind"], r["status"]) for r in rows()] == [("promise_due", "pending"), ("daily", "pending")]


def test_one_subject_is_announced_once_and_without_private_text():
    enable()
    promise("secret words")
    mac = Mac()
    assert tick(mac)["sent"] == 1 and tick(mac, NOON + 60)["sent"] == 0
    assert mac.shown == [("A commitment is due today", "")] and "secret" not in json.dumps(rows())


def test_details_appear_only_when_the_owner_asks():
    enable(show_details=True, language="ar")
    promise("ابعت الملف")
    mac = Mac()
    tick(mac)
    assert mac.shown == [("التزام ميعاده النهارده", "ابعت الملف")]


def test_quiet_hours_defer_and_do_not_drop():
    enable(quiet_hours="11:00-13:00")
    promise()
    mac = Mac()
    assert tick(mac)["sent"] == 0 and rows()[0]["status"] == "pending"
    assert tick(mac, NOON + 2 * 3600)["sent"] == 1


def test_daily_cap_counts_a_rolling_day():
    enable(daily_cap=2, quiet_hours="")
    for i in range(3):
        promise(f"p{i}", "2026-03-04")
    mac = Mac()
    assert tick(mac)["sent"] == 2 and tick(mac, NOON + 3600)["sent"] == 0
    assert [r["status"] for r in rows()] == ["sent", "sent", "pending"]


def test_failures_are_retried_a_bounded_number_of_times():
    enable(quiet_hours="")
    promise()
    mac = Mac("failed", "failed", "failed", "sent")
    for i in range(5):
        tick(mac, NOON + i * (nt.RETRY_SECONDS + 1))
    assert len(mac.shown) == nt.MAX_ATTEMPTS and rows()[0]["status"] == "failed"
    assert tick(mac, NOON + 1)["sent"] == 0


@pytest.mark.parametrize("result", ["uncertain", "boom", "nonsense"])
def test_an_uncertain_outcome_is_recorded_and_never_repeated(result):
    enable()
    promise()
    mac = Mac(result)
    assert tick(mac)["uncertain"] == 1
    tick(mac, NOON + 3600)
    assert len(mac.shown) == 1 and rows()[0]["status"] == "uncertain"


def test_a_crash_while_sending_becomes_uncertain_not_a_second_notification():
    enable()
    promise()
    nt.collect(NOON, scope=SCOPE)
    assert nt._claim(NOON, nt.preferences())                        # claimed, then the process "dies"
    mac = Mac()
    assert tick(mac, NOON + nt.STALE_SENDING_SECONDS + 1)["sent"] == 0
    assert mac.shown == [] and rows()[0]["status"] == "uncertain"


def test_two_processes_cannot_both_send_one_notification():
    enable()
    promise()
    second = Mac()

    def first(title, body):
        nt.tick(NOON, scope=SCOPE, deliver=second)                  # another process runs while we are delivering
        return "sent"

    assert nt.tick(NOON, scope=SCOPE, deliver=first)["sent"] == 1 and second.shown == []


def test_a_resolved_subject_cancels_its_waiting_reminder():
    enable(quiet_hours="11:00-13:00")
    pid = promise()
    tick(Mac())
    database.set_promise_status(pid, "done")
    mac = Mac()
    assert tick(mac, NOON + 2 * 3600)["sent"] == 0 and rows()[0]["status"] == "cancelled"


def test_snooze_waits_then_repeats_and_dismiss_is_final():
    enable(quiet_hours="")
    promise()
    mac = Mac()
    tick(mac)
    nid = rows()[0]["id"]
    nt.act(nid, "snooze_hour", owner_authorized=True, now=NOON)
    assert tick(mac, NOON + 1800)["sent"] == 0 and tick(mac, NOON + 3601)["sent"] == 1
    nt.act(nid, "dismiss", owner_authorized=True, now=NOON)
    assert tick(mac, NOON + 7200)["sent"] == 0
    with pytest.raises(ValueError):
        nt.act(nid, "snooze_hour", owner_authorized=True, now=NOON)
    with pytest.raises(ValueError):
        nt.act(nid, "dismiss", now=NOON)


def test_tomorrow_means_nine_in_the_morning():
    assert datetime.fromtimestamp(nt.snooze_until("tomorrow", NOON)) == datetime(2026, 3, 5, 9, 0)


def test_daily_and_weekly_briefings_once_each_after_their_time():
    enable(daily_briefing="09:00", weekly_briefing_day=2, quiet_hours="")
    mac = Mac()
    assert tick(mac, datetime(2026, 3, 4, 8, 0).timestamp())["sent"] == 0
    assert tick(mac)["sent"] == 2 and tick(mac, NOON + 3600)["sent"] == 0
    assert [t for t, _ in mac.shown] == ["Daily briefing", "Weekly briefing"] and "0 approvals" in mac.shown[0][1]
    assert tick(mac, NOON + 86400)["sent"] == 1                     # next day: daily only


def test_message_to_reply_draft_reminder(tr):
    enable(quiet_hours="")
    whatsapp_agent.handle_incoming(payload("wamid.n1", text="private question"))
    mac = Mac()
    tick(mac, datetime.now().timestamp())
    assert ("A reply draft is waiting for approval", "") in mac.shown and "private question" not in str(mac.shown)


@pytest.mark.parametrize("bad", [{"enabled": "yes"}, {"quiet_hours": "25:00-01:00"}, {"daily_cap": 0},
                                 {"weekly_briefing_day": 7}, {"language": "fr"}, {"other": 1}])
def test_preferences_are_validated_and_owner_only(bad):
    database.init_database()
    with pytest.raises(ValueError):
        nt.set_preferences(bad, owner_authorized=True)
    with pytest.raises(ValueError):
        nt.set_preferences({"enabled": True})
    assert nt.preferences() == nt.DEFAULTS


def test_macos_delivery_passes_text_as_arguments_and_reports_outcomes(monkeypatch):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(nt.sys, "platform", "darwin")
    monkeypatch.setattr(nt.subprocess, "run", run)
    hostile = '" & (do shell script "x") & "'
    assert nt.deliver_macos("T", hostile) == "sent"
    assert seen["argv"][-1] == hostile and not any(hostile in a for a in seen["argv"][:-1]) and "shell" not in seen["kwargs"]
    monkeypatch.setattr(nt.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("x", 1)))
    assert nt.deliver_macos("T", "") == "uncertain"


def test_control_center_reminders_and_preferences(web):
    database.init_database()
    promise(due=datetime.now().date().isoformat())
    body = {**nt.DEFAULTS, "enabled": True, "quiet_hours": ""}
    assert web.post("/api/preferences", json=body).json()["enabled"] is True
    assert web.post("/api/preferences", json={**body, "daily_cap": 500}).status_code == 409
    assert web.post("/api/preferences", json=body, headers={"Authorization": ""}).status_code == 401
    web.post("/api/scan", json={})
    reminder = next(r for r in web.get("/api/notifications").json()["reminders"] if r["title"] == "A commitment is due today")
    assert act(web, "notification", reminder["id"], "snooze_tomorrow").json()["ok"]
    assert act(web, "notification", reminder["id"], "dismiss").json()["ok"]
    assert act(web, "notification", reminder["id"], "dismiss").status_code == 409
