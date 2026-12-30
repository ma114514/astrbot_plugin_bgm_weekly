import datetime as dt
import unittest

from astrbot_plugin_bgm_weekly.models import (
    BEIJING,
    WeeklyError,
    build_weekly_data,
    calendar_days,
    normalize_subject,
    parse_date,
    week_range,
)

NOW = dt.datetime(2026, 10, 13, 12, tzinfo=BEIJING)


def calendar(groups=None):
    groups = groups or {1: [1]}
    return [
        {"weekday": {"id": day}, "items": [{"id": aid} for aid in groups.get(day, [])]}
        for day in range(1, 8)
    ]


def subject(aid=1, **changes):
    body = {
        "id": aid,
        "type": 2,
        "platform": "TV",
        "meta_tags": ["日本", "TV"],
        "date": "2026-10-01",
        "infobox": [],
        "name_cn": "测试动画",
        "name": "テストアニメ",
        "rating": {"score": 8.3, "total": 10},
        "images": {},
    }
    body.update(changes)
    return body


def snapshot(groups=None, subjects=None, stamp=None):
    return {
        "version": 1,
        "fetched_at": NOW.timestamp() if stamp is None else stamp,
        "calendar": calendar(groups),
        "subjects": subjects or {"1": subject()},
    }


class ModelsTests(unittest.TestCase):
    def test_only_japanese_tv_animation(self):
        start, end = week_range(NOW)
        self.assertIsNotNone(normalize_subject(subject(), start, end))
        for changes in (
            {"type": 1},
            {"platform": "WEB"},
            {"platform": "剧场版"},
            {"meta_tags": ["中国", "TV"]},
            {"meta_tags": []},
            {"meta_tags": None},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(normalize_subject(subject(**changes), start, end))

    def test_known_dates_exclude_finished_and_future(self):
        start, end = week_range(NOW)
        for key in ("播放结束", "放送结束"):
            with self.subTest(key=key):
                self.assertIsNone(
                    normalize_subject(
                        subject(infobox=[{"key": key, "value": "2026年10月11日"}]),
                        start,
                        end,
                    )
                )
        self.assertIsNone(normalize_subject(subject(date="2026-10-19"), start, end))
        self.assertIsNotNone(normalize_subject(subject(date="2026-10-18"), start, end))
        self.assertIsNotNone(
            normalize_subject(
                subject(infobox=[{"key": "播放结束", "value": "2026-10-12"}]),
                start,
                end,
            )
        )

    def test_missing_or_ambiguous_dates_follow_calendar(self):
        start, end = week_range(NOW)
        self.assertIsNotNone(
            normalize_subject(
                subject(date=None, infobox=[{"key": "播放结束", "value": "未定"}]),
                start,
                end,
            )
        )
        self.assertIsNone(
            normalize_subject(
                subject(
                    date=None, infobox=[{"key": "放送开始", "value": "2026/10/20"}]
                ),
                start,
                end,
            )
        )

    def test_strict_date_parsing(self):
        for value in ("2026-10-13", "2026/10/13", "2026年10月13日"):
            self.assertEqual(parse_date(value), NOW.date())
        for value in (
            "2099",
            "2026-02-30",
            "未定",
            "2026年10月",
            None,
            [{"v": "2026-10-13"}],
        ):
            self.assertIsNone(parse_date(value))

    def test_beijing_week_boundary_and_new_year(self):
        self.assertEqual(
            week_range(dt.datetime(2026, 10, 11, 16, 0, tzinfo=dt.timezone.utc)),
            (dt.date(2026, 10, 12), dt.date(2026, 10, 18)),
        )
        self.assertEqual(
            week_range(dt.datetime(2027, 1, 1, tzinfo=BEIJING)),
            (dt.date(2026, 12, 28), dt.date(2027, 1, 3)),
        )

    def test_weekday_order_dedup_sort_and_cross_day_broadcasts(self):
        raw = snapshot(
            {7: [1, 1], 1: [1, 2, 3]},
            {
                "1": subject(),
                "2": subject(2, rating={"score": 9.1, "total": 20}),
                "3": subject(3, rating={"score": 0, "total": 0}),
            },
        )
        raw["calendar"].reverse()
        data = build_weekly_data(raw, NOW)
        self.assertEqual([item.id for item in data.days[0]], [2, 1, 3])
        self.assertEqual([item.id for item in data.days[6]], [1])
        self.assertEqual(data.count, 3)
        self.assertEqual(len(data.days), 7)

    def test_title_fallback_entities_and_whitespace(self):
        start, end = week_range(NOW)
        self.assertEqual(
            normalize_subject(
                subject(name_cn="", name="テスト &amp;\nアニメ"), start, end
            ).title,
            "テスト & アニメ",
        )

    def test_invalid_or_unrated_scores(self):
        start, end = week_range(NOW)
        for rating in (
            None,
            {},
            {"score": 0},
            {"score": 8, "total": 0},
            {"score": float("nan")},
            {"score": float("inf")},
            {"score": True},
            {"score": 11},
            {"score": "bad"},
        ):
            with self.subTest(rating=rating):
                self.assertIsNone(
                    normalize_subject(subject(rating=rating), start, end).score
                )

    def test_cover_priority_and_missing(self):
        start, end = week_range(NOW)
        item = normalize_subject(
            subject(
                images={
                    "large": "https://example.test/large",
                    "common": "https://example.test/common",
                }
            ),
            start,
            end,
        )
        self.assertEqual(item.cover_url, "https://example.test/large")
        self.assertEqual(
            normalize_subject(subject(images=None), start, end).cover_url, ""
        )

    def test_invalid_calendar_is_not_an_empty_success(self):
        for raw in (
            None,
            {},
            [],
            calendar()[:6],
            [{"weekday": {"id": True}, "items": []}],
            [{"weekday": {"id": 1}, "items": [{"id": "1"}]}],
        ):
            with self.subTest(raw=raw):
                self.assertRaises(WeeklyError, calendar_days, raw)

    def test_missing_details_and_stale_notes(self):
        data = build_weekly_data(snapshot({1: [1, 2]}), NOW, stale=True)
        self.assertEqual(data.missing_details, 1)
        self.assertIn("缓存", data.note)
        self.assertIn("1 个条目", data.note)


if __name__ == "__main__":
    unittest.main()
