import datetime as dt
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from astrbot_plugin_bgm_weekly.models import PosterItem, WeeklyData
from astrbot_plugin_bgm_weekly.pillow_helpers import fit_cover, measure_text, wrap_text
from astrbot_plugin_bgm_weekly.renderer import (
    CARD_HEIGHT,
    CARD_WIDTH,
    FONT_PATH,
    GAP,
    GRID_TOP,
    MARGIN,
    ROW_GAP,
    WIDTH,
    render_wall,
)
from test_models import NOW


class RendererTests(unittest.TestCase):
    def test_real_renderer_with_cjk_long_title_unrated_and_missing_cover(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cover = root / "cover.png"
            Image.new("RGB", (300, 100), "steelblue").save(cover)
            data = WeeklyData(
                dt.date(2026, 10, 12),
                dt.date(2026, 10, 18),
                [
                    [PosterItem(1, "魔法少女 テストアニメ & 中文长标题" * 4, 8.3, "")],
                    [],
                    [],
                    [],
                    [],
                    [],
                    [PosterItem(2, "日文テスト・暂无评分", None, "")],
                ],
                NOW.timestamp(),
                missing_details=1,
                stale=True,
            )
            output = root / "wall.png"
            self.assertEqual(render_wall(data, {1: cover}, output), output)
            with Image.open(output) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(
                    image.size, (WIDTH, GRID_TOP + CARD_HEIGHT + ROW_GAP + 168)
                )
                # All seven headers are present; missing-cover placeholder and
                # downloaded-cover regions are distinct, even in empty columns.
                for column in range(7):
                    self.assertEqual(
                        image.getpixel(
                            (MARGIN + column * (CARD_WIDTH + GAP) + 140, 250)
                        ),
                        (24, 35, 50),
                    )
                self.assertNotEqual(
                    image.getpixel((MARGIN + 10, GRID_TOP + 30)),
                    image.getpixel(
                        (MARGIN + 6 * (CARD_WIDTH + GAP) + 10, GRID_TOP + 30)
                    ),
                )
            self.assertFalse(list(root.glob("*.tmp")))

    def test_text_wraps_by_actual_width_and_truncates_at_three_lines(self):
        font = ImageFont.truetype(str(FONT_PATH), 26)
        draw = ImageDraw.Draw(Image.new("RGB", (400, 200)))
        for title in (
            "这是用于确认中文长标题换行的作品名称" * 5,
            "長い日本語のタイトル・アニメーション" * 5,
            "VeryLongEnglishAnimeTitleWithoutAnySpaces" * 5,
        ):
            lines = wrap_text(draw, title, font, 248, 3)
            self.assertEqual(len(lines), 3)
            self.assertTrue(lines[-1].endswith("..."))
            self.assertTrue(
                all(measure_text(draw, line, font)[0] <= 248 for line in lines)
            )

    def test_cover_fit_is_two_to_three_with_rounded_alpha(self):
        result = fit_cover(Image.new("RGB", (100, 100), "red"), (280, 420), 14)
        self.assertEqual(result.size, (280, 420))
        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((140, 210)), (255, 0, 0, 255))

    def test_two_rows_increase_height_without_cutting_footer(self):
        with tempfile.TemporaryDirectory() as folder:
            data = WeeklyData(
                dt.date(2026, 10, 12),
                dt.date(2026, 10, 18),
                [
                    [
                        PosterItem(1, "第一张", 7.0, ""),
                        PosterItem(2, "第二张", None, ""),
                    ],
                    [],
                    [],
                    [],
                    [],
                    [],
                    [],
                ],
                NOW.timestamp(),
            )
            output = Path(folder) / "wall.png"
            render_wall(data, {}, output)
            with Image.open(output) as image:
                self.assertEqual(
                    image.height, GRID_TOP + 2 * (CARD_HEIGHT + ROW_GAP) + 168
                )


if __name__ == "__main__":
    unittest.main()
