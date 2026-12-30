"""Local, self-contained seven-column poster renderer."""

# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import datetime as dt
import os
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from .models import BEIJING, WEEKDAYS, WeeklyData
from .pillow_helpers import draw_text_block, fit_cover

PNG_THRESHOLD = 8 * 1024 * 1024
WIDTH = 2240
MARGIN = 68
GAP = 24
CARD_WIDTH = 280
COVER_HEIGHT = 420
CARD_HEIGHT = 594
ROW_GAP = 20
GRID_TOP = 278
FONT_PATH = Path(__file__).parent / "fonts" / "NotoSansCJKsc-Regular.otf"
BG = "#101722"
PANEL = "#182332"
WHITE = "#edf2f7"
MUTED = "#96a8bc"
ACCENTS = ("#69c2b1", "#82b6ef", "#ad9be7", "#e6af77", "#ea99ad", "#8ec796", "#dcc277")


def render_wall(data: WeeklyData, covers: dict[int, Path], output: Path) -> Path:
    rows = max(1, max(len(day) for day in data.days))
    height = GRID_TOP + rows * (CARD_HEIGHT + ROW_GAP) + 168
    canvas = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(canvas)
    # Load only bundled fonts: no OS font fallback or runtime download.
    fonts = {
        size: ImageFont.truetype(str(FONT_PATH), size)
        for size in (22, 24, 26, 28, 32, 48, 62)
    }
    draw.rounded_rectangle((MARGIN, 62, MARGIN + 8, 123), radius=4, fill=ACCENTS[0])
    draw.text((MARGIN + 28, 45), "本周日本 TV 动画", font=fonts[62], fill=WHITE)
    draw.text(
        (MARGIN + 29, 132),
        f"{data.start:%Y.%m.%d} — {data.end:%Y.%m.%d}   /   {data.count} 部",
        font=fonts[28],
        fill=MUTED,
    )
    for column, items in enumerate(data.days):
        x = MARGIN + column * (CARD_WIDTH + GAP)
        date = data.start + dt.timedelta(days=column)
        draw.rounded_rectangle((x, 202, x + CARD_WIDTH, 260), radius=12, fill=PANEL)
        draw.text((x + 15, 206), WEEKDAYS[column], font=fonts[32], fill=ACCENTS[column])
        draw.text(
            (x + 147, 215), f"{date:%m/%d} · {len(items)}", font=fonts[22], fill=MUTED
        )
        if not items:
            draw.text((x + 70, GRID_TOP + 60), "暂无条目", font=fonts[28], fill=MUTED)
        for row, item in enumerate(items):
            y = GRID_TOP + row * (CARD_HEIGHT + ROW_GAP)
            draw.rounded_rectangle(
                (x, y, x + CARD_WIDTH, y + CARD_HEIGHT), radius=14, fill=PANEL
            )
            fitted = None
            cover = covers.get(item.id)
            if cover is not None:
                try:
                    with Image.open(cover) as source:
                        fitted = fit_cover(
                            ImageOps.exif_transpose(source),
                            (CARD_WIDTH, COVER_HEIGHT),
                            14,
                            Image.Resampling.LANCZOS,
                        )
                except (OSError, ValueError, UnidentifiedImageError):
                    pass
            if fitted is not None:
                canvas.paste(fitted, (x, y), fitted)
                fitted.close()
            else:
                draw.rounded_rectangle(
                    (x, y, x + CARD_WIDTH, y + COVER_HEIGHT), radius=14, fill="#23344a"
                )
                draw.text((x + 78, y + 171), "暂无封面", font=fonts[32], fill=MUTED)
            draw_text_block(
                draw,
                (x + 16, y + 432, x + CARD_WIDTH - 16, y + 544),
                item.title,
                fonts[26],
                WHITE,
                max_lines=3,
                line_spacing=6,
            )
            score = f"BGM  {item.score:.1f}" if item.score is not None else "暂无评分"
            draw.text((x + 16, y + 551), score, font=fonts[24], fill=ACCENTS[column])
    footer_y = height - 135
    stamp = dt.datetime.fromtimestamp(data.fetched_at, BEIJING).strftime(
        "%Y-%m-%d %H:%M"
    )
    draw.text(
        (MARGIN, footer_y),
        f"数据来源：Bangumi 放送日历  ·  更新：{stamp}（北京时间）",
        font=fonts[24],
        fill=MUTED,
    )
    draw.text(
        (MARGIN, footer_y + 38),
        "按常规放送安排展示，临时休播及变更以实际放送为准。",
        font=fonts[24],
        fill=MUTED,
    )
    if data.note:
        draw.text((MARGIN, footer_y + 76), data.note, font=fonts[22], fill="#e6af77")
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(f".{output.name}.{uuid.uuid4().hex}.tmp")
    try:
        canvas.save(temp, format="PNG", optimize=True)
        if temp.stat().st_size > PNG_THRESHOLD:
            # Encode directly from the canvas, keeping the full resolution.
            canvas.save(temp, format="JPEG", quality=90, optimize=True)
            output = output.with_suffix(".jpg")
        os.replace(temp, output)
        return output
    finally:
        canvas.close()
        temp.unlink(missing_ok=True)
