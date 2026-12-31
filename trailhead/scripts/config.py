"""Centralized configuration, quest registry, and pacing logic."""

from __future__ import annotations
import os

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
UTC = timezone.utc

START_DATE = date(2026, 12, 31)
END_DATE = date(2027, 3, 31)

DAILY_MIN_UNITS = 50
DAILY_TARGET_UNITS = 60
URGENT_BOOST_CAP = 120
URGENT_WINDOW_HOURS = 48

TARGET_EMAIL = os.getenv("TRAILHEAD_EMAIL", "").strip()
FORBIDDEN_ACCOUNTS = frozenset(x.strip().lower() for x in os.getenv("FORBIDDEN_ACCOUNTS", "rajshekharil5g").split(",") if x.strip())

DEFAULT_LLM_MODEL = "qwen2.5:3b"
DEFAULT_OLLAMA_HOST = "http:" + "//127.0.0.1:11434"
TRAILHEAD_BASE = "https:" + "//trailhead.salesforce.com"
TRAILHEAD_LOGIN_URL = TRAILHEAD_BASE + "/login"
TRAILHEAD_HOME_URL = TRAILHEAD_BASE + "/today"

TRACKER_PATH = Path("quest_tracker.json")
BEFORE_TRACKER_PATH = Path("/tmp/before_tracker.json")
TODO_HANDS_ON_PATH = Path("TODO_HANDS_ON.md")
SESSION_STATE_PATH = Path("/tmp/trailhead_session.json")
RUNNER_LOG_PATH = Path("/tmp/runner.log")
SCREENSHOTS_DIR = Path("screenshots")

VALID_MODES = frozenset({"assisted", "auto_quiz"})


@dataclass(frozen=True)
class Quest:
    slug: str
    name: str
    prize: str
    points: int
    deadline_utc: datetime
    url: str
    priority_tier: str


QUESTS: tuple[Quest, ...] = (
    Quest(
        slug="get-started-with-agentforce-vibes",
        name="Get Started with Agentforce Vibes Quest",
        prize="Free t-shirt",
        points=9700,
        deadline_utc=datetime(2027, 1, 1, 2, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/get-started-with-agentforce-vibes",
        priority_tier="URGENT",
    ),
    Quest(
        slug="agentblazer-champion-nov-26-jan-27",
        name="Become an Agentblazer Champion",
        prize="Agentblazer Hoodie (1 of 100)",
        points=0,
        deadline_utc=datetime(2027, 1, 1, 2, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/trailblazer-quest-become-an-agentblazer-champion-nov-26-jan-27/",
        priority_tier="URGENT",
    ),
    Quest(
        slug="agentblazer-legend-nov-26-jan-27",
        name="Become an Agentblazer Legend",
        prize="2026 Agentblazer Legend Vest (1 of 50)",
        points=0,
        deadline_utc=datetime(2027, 1, 1, 2, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/trailblazer-quest-become-an-agentblazer-legend-nov-26-jan-27/",
        priority_tier="URGENT",
    ),
    Quest(
        slug="get-started-as-a-datablazer",
        name="Get Started as a Datablazer Quest",
        prize="Datablazer Mug (1 of 200)",
        points=700,
        deadline_utc=datetime(2027, 2, 1, 2, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/get-started-as-a-datablazer",
        priority_tier="JANUARY",
    ),
    Quest(
        slug="ai-foundations-certifications",
        name="AI Foundations Certifications Quest",
        prize="$75 exam voucher (1 of 500)",
        points=6800,
        deadline_utc=datetime(2027, 2, 1, 2, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/ai-foundations-certifications",
        priority_tier="JANUARY",
    ),
    Quest(
        slug="super-quest-agentforce-service-agents",
        name="Super Quest: Agentforce Service Agents",
        prize="Certification voucher (1 of 50)",
        points=2600,
        deadline_utc=datetime(2027, 2, 1, 2, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/super-quest-agentforce-service-agents",
        priority_tier="JANUARY",
    ),
    Quest(
        slug="join-the-trailblazer-community-on-slack",
        name="Join the Trailblazer Community",
        prize="Trailblazer Community Cap (1 of 1,000)",
        points=500,
        deadline_utc=datetime(2027, 4, 1, 1, 0, 0, tzinfo=UTC),
        url=TRAILHEAD_BASE + "/users/teamtrailhead/trailmixes/join-the-trailblazer-community-on-slack",
        priority_tier="LATER",
    ),
)


def is_quest_expired(quest: Quest, now_utc: datetime) -> bool:
    return now_utc > quest.deadline_utc


def is_quest_complete(quest: Quest, tracker: dict) -> bool:
    q_state = (tracker.get("quests") or {}).get(quest.slug) or {}
    return int(q_state.get("percent_complete", 0)) >= 100 or q_state.get("status") == "complete"


def is_quest_urgent(quest: Quest, now_utc: datetime, window_hours: int = URGENT_WINDOW_HOURS) -> bool:
    if is_quest_expired(quest, now_utc):
        return False
    return (quest.deadline_utc - now_utc) <= timedelta(hours=window_hours)


def active_quests(now_utc: datetime) -> list[Quest]:
    remaining = [q for q in QUESTS if not is_quest_expired(q, now_utc)]
    return sorted(remaining, key=lambda q: q.deadline_utc)


def has_urgent_incomplete_quest(tracker: dict, now_utc: datetime) -> bool:
    for quest in active_quests(now_utc):
        if is_quest_urgent(quest, now_utc) and not is_quest_complete(quest, tracker):
            return True
    return False


def all_active_quests_complete(tracker: dict, now_utc: datetime) -> bool:
    quests = active_quests(now_utc)
    if not quests:
        return True
    return all(is_quest_complete(q, tracker) for q in quests)


def compute_daily_cap(
    tracker: dict,
    now_utc: datetime,
    base_target: int = DAILY_TARGET_UNITS,
    boost_cap: int = URGENT_BOOST_CAP,
) -> int:
    if has_urgent_incomplete_quest(tracker, now_utc):
        return max(base_target, boost_cap)
    return base_target


def should_skip_precheck(
    tracker: dict,
    today_ist: date,
    now_utc: datetime,
    daily_target: int = DAILY_TARGET_UNITS,
) -> bool:
    if today_ist > END_DATE:
        return True
    if all_active_quests_complete(tracker, now_utc):
        return True
    done_today = (
        tracker.get("last_run_date") == today_ist.isoformat()
        and int(tracker.get("units_completed_today", 0)) >= daily_target
    )
    if not done_today:
        return False
    return not has_urgent_incomplete_quest(tracker, now_utc)
