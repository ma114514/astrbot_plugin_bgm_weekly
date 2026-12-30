"""Pure Bangumi classification and calendar normalization."""

# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import datetime as dt
import html
import math
import re
from dataclasses import dataclass

BEIJING = dt.timezone(dt.timedelta(hours=8))
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


class WeeklyError(RuntimeError):
    """An error suitable for showing to the querying user."""


@dataclass(frozen=True)
class PosterItem:
    id: int
    title: str
    score: float | None
    cover_url: str


@dataclass
class WeeklyData:
    start: dt.date
    end: dt.date
    days: list[list[PosterItem]]
    fetched_at: float
    missing_details: int = 0
    stale: bool = False

    @property
    def count(self) -> int:
        return len({item.id for day in self.days for item in day})

    @property
    def note(self) -> str:
        notes = []
        if self.stale:
            stamp = dt.datetime.fromtimestamp(self.fetched_at, BEIJING).strftime(
                "%m-%d %H:%M"
            )
            notes.append(f"BGM 更新失败，使用 {stamp} 的缓存（北京时间）。")
        if self.missing_details:
            notes.append(
                f"{self.missing_details} 个条目详情暂缺，已跳过；数据可能不完整。"
            )
        return " ".join(notes)


def week_range(now: dt.datetime) -> tuple[dt.date, dt.date]:
    day = now.astimezone(BEIJING).date()
    start = day - dt.timedelta(days=day.weekday())
    return start, start + dt.timedelta(days=6)


def valid_id(value: object) -> bool:
    return type(value) is int and value > 0


def calendar_days(raw: object) -> dict[int, list[int]]:
    """Validate usable calendar structure; deduplicate within each weekday."""
    if not isinstance(raw, list) or not raw:
        raise WeeklyError("BGM 放送日历格式无效，请稍后重试。")
    days = {day: [] for day in range(1, 8)}
    seen_days = set()
    for group in raw:
        if not isinstance(group, dict):
            raise WeeklyError("BGM 放送日历格式无效，请稍后重试。")
        weekday = group.get("weekday")
        day = weekday.get("id") if isinstance(weekday, dict) else None
        items = group.get("items")
        if type(day) is not int or day not in days or not isinstance(items, list):
            raise WeeklyError("BGM 放送日历格式无效，请稍后重试。")
        seen_days.add(day)
        for item in items:
            if not isinstance(item, dict) or not valid_id(item.get("id")):
                raise WeeklyError("BGM 放送日历条目格式无效，请稍后重试。")
            if item["id"] not in days[day]:
                days[day].append(item["id"])
    if seen_days != set(days):
        raise WeeklyError("BGM 放送日历缺少星期数据，请稍后重试。")
    return days


def parse_date(value: object) -> dt.date | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?\s*", value)
    if match is None:
        return None
    try:
        return dt.date(*map(int, match.groups()))
    except ValueError:
        return None


def infobox_date(subject: dict, keys: set[str]) -> dt.date | None:
    entries = subject.get("infobox")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("key") in keys:
                parsed = parse_date(entry.get("value"))
                if parsed is not None:
                    return parsed
    return None


def normalize_subject(subject: dict, start: dt.date, end: dt.date) -> PosterItem | None:
    tags = subject.get("meta_tags")
    if (
        subject.get("type") != 2
        or str(subject.get("platform", "")).upper() != "TV"
        or not isinstance(tags, list)
        or "日本" not in tags
    ):
        return None
    first = parse_date(subject.get("date")) or infobox_date(
        subject, {"放送开始", "播放开始"}
    )
    last = infobox_date(subject, {"播放结束", "放送结束"})
    if (first is not None and first > end) or (last is not None and last < start):
        return None
    name = subject.get("name_cn") or subject.get("name") or "未知条目"
    title = " ".join(html.unescape(str(name)).split()) or "未知条目"
    rating = subject.get("rating")
    score = None
    if isinstance(rating, dict):
        value = rating.get("score")
        total = rating.get("total")
        if (
            type(value) in (int, float)
            and math.isfinite(value)
            and 0 < value <= 10
            and total != 0
        ):
            score = float(value)
    images = subject.get("images")
    cover = ""
    if isinstance(images, dict):
        for key in ("large", "common", "medium", "small"):
            value = images.get(key)
            if isinstance(value, str) and value.startswith(("https://", "http://")):
                cover = value
                break
    return PosterItem(subject["id"], title, score, cover)


def build_weekly_data(
    snapshot: dict, now: dt.datetime, stale: bool = False
) -> WeeklyData:
    start, end = week_range(now)
    ids_by_day = calendar_days(snapshot["calendar"])
    subjects = snapshot["subjects"]
    unique_ids = {aid for ids in ids_by_day.values() for aid in ids}
    missing = sum(str(aid) not in subjects for aid in unique_ids)
    selected = {}
    for aid in unique_ids:
        subject = subjects.get(str(aid))
        if subject is not None:
            item = normalize_subject(subject, start, end)
            if item is not None:
                selected[aid] = item
    days = []
    for ids in ids_by_day.values():
        items = [selected[aid] for aid in ids if aid in selected]
        items.sort(
            key=lambda item: (-(item.score if item.score is not None else -1), item.id)
        )
        days.append(items)
    return WeeklyData(start, end, days, snapshot["fetched_at"], missing, stale)
