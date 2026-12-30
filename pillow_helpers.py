"""Pillow helpers extracted from united-pooh/astrbot_plugin_bangumi.

Source commit: 57638eb9a549c987bb1081dd703ab3c7c322acd3.
Copyright the upstream contributors. SPDX-License-Identifier: Apache-2.0
See licenses/Apache-2.0.txt and THIRD_PARTY.md.
Only standalone text layout and cover fitting are retained; no font downloads
or global ImageDraw patches are imported.
"""

import re
from PIL import Image, ImageDraw, ImageFont, ImageOps

FontType = ImageFont.FreeTypeFont | ImageFont.ImageFont
RGBColor = tuple[int, int, int]
RGBAColor = tuple[int, int, int, int]
Rect = tuple[int, int, int, int]


def measure_text(
    draw: ImageDraw.ImageDraw, text: str, font: FontType
) -> tuple[int, int]:
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    return int(right - left), int(bottom - top)


def line_height(draw: ImageDraw.ImageDraw, font: FontType) -> int:
    return measure_text(draw, "Hg国", font)[1]


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: FontType,
    max_width: int,
    max_lines: int | None,
) -> list[str]:
    normalized = re.sub(r"\s+", " ", text.replace("\r", " ").replace("\n", " ")).strip()
    if not normalized:
        return []
    if max_lines is not None and max_lines <= 0:
        return []

    def split_token(token: str) -> list[str]:
        parts: list[str] = []
        current_part = ""
        for char in token:
            candidate = f"{current_part}{char}"
            if current_part and measure_text(draw, candidate, font)[0] > max_width:
                parts.append(current_part)
                current_part = char
            else:
                current_part = candidate
        if current_part:
            parts.append(current_part)
        return parts

    def ellipsize_truncated_line(line: str) -> str:
        ellipsis = "..."
        candidate = line.rstrip()
        while candidate:
            merged = f"{candidate}{ellipsis}"
            if measure_text(draw, merged, font)[0] <= max_width:
                return merged
            candidate = candidate[:-1].rstrip()
        return ellipsis

    lines: list[str] = []
    current = ""

    for token in normalized.split(" "):
        candidate = token if not current else f"{current} {token}"
        if measure_text(draw, candidate, font)[0] <= max_width:
            current = candidate
            continue

        if current:
            lines.append(current)
            current = ""

        if measure_text(draw, token, font)[0] <= max_width:
            current = token
            continue

        token_parts = split_token(token)
        if token_parts:
            lines.extend(token_parts[:-1])
            current = token_parts[-1]

    if current:
        lines.append(current)

    if max_lines is None:
        return lines
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = ellipsize_truncated_line(lines[-1])
    return lines[:max_lines]


def measure_text_block(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: FontType,
    max_width: int,
    *,
    max_lines: int | None,
    line_spacing: int = 8,
) -> tuple[list[str], int]:
    lines = wrap_text(draw, text, font, max_width, max_lines)
    if not lines:
        return [], 0

    text_line_height = line_height(draw, font)
    height = len(lines) * text_line_height + (len(lines) - 1) * line_spacing
    return lines, height


def draw_text_block(
    draw: ImageDraw.ImageDraw,
    box: Rect,
    text: str,
    font: FontType,
    fill: RGBColor | RGBAColor,
    *,
    max_lines: int | None,
    line_spacing: int = 8,
) -> int:
    lines, block_height = measure_text_block(
        draw,
        text,
        font,
        box[2] - box[0],
        max_lines=max_lines,
        line_spacing=line_spacing,
    )
    text_line_height = line_height(draw, font)
    current_y = box[1]

    for line in lines:
        draw.text((box[0], current_y), line, font=font, fill=fill)
        current_y += text_line_height + line_spacing

    return block_height


def round_image(image: Image.Image, radius: int) -> Image.Image:
    rounded = image.convert("RGBA")
    mask = Image.new("L", rounded.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle(
        (0, 0, rounded.width, rounded.height), radius=radius, fill=255
    )
    rounded.putalpha(mask)
    return rounded


def fit_cover(
    image: Image.Image,
    size: tuple[int, int],
    radius: int,
    resample: Image.Resampling = Image.Resampling.BILINEAR,
) -> Image.Image:
    fitted = ImageOps.fit(image.convert("RGBA"), size, method=resample)
    return round_image(fitted, radius)
