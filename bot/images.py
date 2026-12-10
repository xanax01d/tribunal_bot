"""Pillow image generators for mugshots and polygraph charts."""

from __future__ import annotations

import io
import textwrap
import math
import os
import random
from typing import Optional

from PIL import Image, ImageDraw, ImageFont, ImageOps


FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def _fit_line(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
) -> str:
    """Truncate a single line with ellipsis if it exceeds max_width in pixels."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "..."
    cut = text
    while cut and draw.textlength(cut + ellipsis, font=font) > max_width:
        cut = cut[:-1]
    return (cut.rstrip() + ellipsis) if cut else ellipsis


def _wrap_pixels(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width: int,
    max_lines: int = 3,
) -> list[str]:
    """Wrap text strictly by pixel width so it never overflows image borders."""
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = ""

    for word in words:
        # Break single oversized tokens (e.g. long URLs or spam) by character.
        while draw.textlength(word, font=font) > max_width and len(word) > 1:
            split_at = len(word) - 1
            while split_at > 1 and draw.textlength(word[:split_at], font=font) > max_width:
                split_at -= 1
            chunk, word = word[:split_at], word[split_at:]
            if current:
                lines.append(current)
                current = ""
            lines.append(chunk)

        candidate = f"{current} {word}".strip() if current else word
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word

    if current:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _fit_line(draw, lines[-1] + "...", font, max_width)
    return lines


def _fit_wrapped_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    max_height: int,
    start_font_size: int,
    min_font_size: int = 12,
    line_gap: int = 6,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str], int]:
    """Shrink font size until wrapped text fits within max_width x max_height without ellipsis."""
    for fsize in range(start_font_size, min_font_size - 1, -1):
        font = _load_font(fsize)
        lines = _wrap_pixels(draw, text, font, max_width=max_width, max_lines=999)
        line_h = fsize + line_gap
        if len(lines) * line_h <= max_height:
            return font, lines, line_h
    font = _load_font(min_font_size)
    line_h = min_font_size + line_gap
    max_lines = max(1, max_height // line_h)
    lines = _wrap_pixels(draw, text, font, max_width=max_width, max_lines=max_lines)
    return font, lines, line_h


def _wrap_text(text: str, max_chars: int = 34) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        if len(current) + len(word) + 1 <= max_chars:
            current = f"{current} {word}".strip()
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:3]


def _placeholder_avatar(display_name: str, size: int = 512) -> Image.Image:
    img = Image.new("RGB", (size, size), color=(38, 41, 48))
    draw = ImageDraw.Draw(img)
    initials = (display_name.lstrip("@")[:2] or "??").upper()
    font = _load_font(150)
    bbox = draw.textbbox((0, 0), initials, font=font)
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    draw.text(((size - w) // 2, (size - h) // 2 - 20), initials, fill=(210, 215, 225), font=font)
    return img


def generate_mugshot(
    avatar_bytes: Optional[bytes],
    display_name: str,
    case_id: int,
    article: str,
) -> bytes:
    """Create a B&W mugshot behind prison bars with a case placard."""
    width, height = 640, 720
    canvas = Image.new("RGB", (width, height), color=(22, 24, 28))
    draw = ImageDraw.Draw(canvas)

    # Height-chart background lines.
    small_font = _load_font(18)
    for y in range(40, 560, 45):
        draw.line([(0, y), (width, y)], fill=(48, 52, 60), width=2)
        cm = 210 - (y - 40) // 4
        draw.text((14, y - 22), f"{cm} cm", fill=(110, 115, 125), font=small_font)

    # Load and stylize avatar.
    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
        except Exception:
            avatar = _placeholder_avatar(display_name)
    else:
        avatar = _placeholder_avatar(display_name)

    avatar = ImageOps.fit(avatar, (440, 440), method=Image.Resampling.LANCZOS)
    avatar = ImageOps.grayscale(avatar).convert("RGB")
    avatar = ImageOps.autocontrast(avatar, cutoff=2)
    canvas.paste(avatar, (100, 70))

    # Prison bars overlay.
    for x in range(70, width - 50, 75):
        draw.rectangle([x, 0, x + 12, 550], fill=(15, 15, 18))
        draw.line([(x + 3, 0), (x + 3, 550)], fill=(70, 72, 78), width=2)

    # Red "ДЕЛО №" stamp at top-right.
    stamp_font = _load_font(26)
    stamp_txt = f"ДЕЛО № {case_id:04d}"
    draw.rectangle([380, 22, 615, 70], fill=(185, 28, 28), outline=(255, 220, 220), width=2)
    stw = draw.textlength(stamp_txt, font=stamp_font)
    draw.text((380 + (235 - stw) / 2, 31), stamp_txt, fill=(255, 255, 255), font=stamp_font)

    # Bottom mugshot placard.
    draw.rectangle([40, 525, 600, 695], fill=(242, 242, 238), outline=(15, 15, 15), width=4)
    title_font = _load_font(30)

    clean_name = _fit_line(draw, f"ПОДСУДИМЫЙ: {display_name}", title_font, 515)
    draw.text((62, 542), clean_name, fill=(15, 15, 15), font=title_font)

    art_font, lines, art_lh = _fit_wrapped_text(
        draw, article.upper(), max_width=515, max_height=96, start_font_size=22, min_font_size=14, line_gap=6
    )
    y_text = 592
    for line in lines:
        draw.text((62, y_text), line, fill=(180, 20, 20), font=art_font)
        y_text += art_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_quote_card(
    avatar_bytes: Optional[bytes],
    display_name: str,
    quote_text: str,
    sticker_bytes: Optional[bytes] = None,
) -> bytes:
    """Create a classic B&W 'Quotes of Great People' meme card."""
    width, height = 820, 440
    canvas = Image.new("RGB", (width, height), color=(14, 14, 16))
    draw = ImageDraw.Draw(canvas)

    # Subtle outer frame.
    draw.rectangle([16, 16, width - 16, height - 16], outline=(55, 55, 62), width=2)

    # Circular grayscale avatar on the left.
    ava_size = 220
    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
        except Exception:
            avatar = _placeholder_avatar(display_name, size=ava_size)
    else:
        avatar = _placeholder_avatar(display_name, size=ava_size)

    avatar = ImageOps.fit(avatar, (ava_size, ava_size), method=Image.Resampling.LANCZOS)
    avatar = ImageOps.grayscale(avatar).convert("RGB")
    avatar = ImageOps.autocontrast(avatar, cutoff=2)

    mask = Image.new("L", (ava_size, ava_size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, ava_size, ava_size], fill=255)
    ava_x, ava_y = 48, (height - ava_size) // 2
    canvas.paste(avatar, (ava_x, ava_y), mask)
    draw.ellipse(
        [ava_x - 2, ava_y - 2, ava_x + ava_size + 2, ava_y + ava_size + 2],
        outline=(180, 180, 188),
        width=3,
    )

    header_font = _load_font(20)
    author_font = _load_font(24)

    draw.text((305, 48), "ЦИТАТЫ ВЕЛИКИХ ЛЮДЕЙ", fill=(135, 135, 145), font=header_font)

    if sticker_bytes:
        try:
            st = Image.open(io.BytesIO(sticker_bytes)).convert("RGBA")
            st.thumbnail((250, 240), Image.Resampling.LANCZOS)
            sx = 305 + (475 - st.width) // 2
            sy = 92 + (255 - st.height) // 2
            canvas.paste(st, (sx, sy), st)
        except Exception:
            quote_font, lines, q_lh = _fit_wrapped_text(
                draw, f"«{quote_text.strip()}»", max_width=475, max_height=252, start_font_size=28, min_font_size=14, line_gap=8
            )
            y = 105
            for line in lines:
                draw.text((305, y), line, fill=(242, 242, 245), font=quote_font)
                y += q_lh
    else:
        quote_font, lines, q_lh = _fit_wrapped_text(
            draw, f"«{quote_text.strip()}»", max_width=475, max_height=252, start_font_size=28, min_font_size=14, line_gap=8
        )
        y = 105
        for line in lines:
            draw.text((305, y), line, fill=(242, 242, 245), font=quote_font)
            y += q_lh

    draw.text(
        (305, height - 72),
        _fit_line(draw, f"— © {display_name}", author_font, 475),
        fill=(185, 185, 195),
        font=author_font,
    )

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_polygraph(display_name: str, lie_percent: int) -> bytes:
    """Create a dark ECG-style polygraph chart image."""
    width, height = 720, 420
    canvas = Image.new("RGB", (width, height), color=(12, 16, 20))
    draw = ImageDraw.Draw(canvas)

    # Grid lines.
    for x in range(0, width, 40):
        draw.line([(x, 0), (x, height)], fill=(22, 38, 30), width=1)
    for y in range(0, height, 40):
        draw.line([(0, y), (width, y)], fill=(22, 38, 30), width=1)

    header_font = _load_font(24)
    big_font = _load_font(54)
    small_font = _load_font(20)

    draw.text((28, 22), _fit_line(draw, f"ПОЛИГРАФ ЧАТА // {display_name}", header_font, width - 56), fill=(160, 220, 175), font=header_font)

    # Generate ECG waveform with amplitude proportional to lie_percent.
    mid_y = 215
    points: list[tuple[int, int]] = []
    amp = 25 + int((lie_percent / 100.0) * 95)
    for x in range(20, width - 20, 6):
        spike = 0
        if (x % 72) in (0, 6):
            spike = -amp + random.randint(-15, 15)
        elif (x % 72) in (12, 18):
            spike = int(amp * 0.7) + random.randint(-10, 10)
        else:
            spike = int(math.sin(x * 0.15) * 12) + random.randint(-8, 8)
        points.append((x, max(90, min(320, mid_y + spike))))

    line_color = (239, 68, 68) if lie_percent >= 60 else (34, 197, 94)
    draw.line(points, fill=line_color, width=4)

    status_label = "КРИТИЧЕСКИЙ ПИЗДЁЖ" if lie_percent >= 70 else (
        "ПОДОЗРИТЕЛЬНО" if lie_percent >= 40 else "ВРОДЕ НЕ ВРЁТ"
    )
    draw.text((28, 330), f"ПИЗДЁЖ: {lie_percent}%", fill=line_color, font=big_font)
    draw.text((380, 352), status_label, fill=(225, 225, 230), font=small_font)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_psych_note(
    avatar_bytes: Optional[bytes],
    display_name: str,
    diagnosis: str,
    recipe: str,
) -> bytes:
    """Create a meme psychiatric clinic certificate with avatar and stamp."""
    width, height = 760, 520
    canvas = Image.new("RGB", (width, height), color=(244, 241, 232))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([18, 18, width - 18, height - 18], outline=(35, 65, 130), width=4)
    draw.rectangle([26, 26, width - 26, height - 26], outline=(35, 65, 130), width=1)

    header_font = _load_font(22)
    title_font = _load_font(30)
    label_font = _load_font(20)
    body_font = _load_font(21)

    draw.text((44, 42), "МИНЗДРАВ ЧАТА // ПНД №69", fill=(35, 65, 130), font=header_font)
    draw.text((44, 74), "МЕДИЦИНСКАЯ СПРАВКА", fill=(18, 22, 30), font=title_font)
    draw.line([(44, 114), (width - 44, 114)], fill=(35, 65, 130), width=2)

    # Patient avatar on the left.
    ava_size = 145
    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
        except Exception:
            avatar = _placeholder_avatar(display_name, size=ava_size)
    else:
        avatar = _placeholder_avatar(display_name, size=ava_size)

    avatar = ImageOps.fit(avatar, (ava_size, ava_size), method=Image.Resampling.LANCZOS)
    avatar = ImageOps.grayscale(avatar).convert("RGB")
    canvas.paste(avatar, (46, 132))
    draw.rectangle([46, 132, 46 + ava_size, 132 + ava_size], outline=(40, 40, 45), width=2)

    draw.text(
        (215, 134),
        _fit_line(draw, f"Пациент: {display_name}", body_font, 498),
        fill=(15, 15, 20),
        font=body_font,
    )

    draw.text((215, 174), "ДИАГНОЗ:", fill=(180, 25, 25), font=label_font)
    diag_font, diag_lines, diag_lh = _fit_wrapped_text(
        draw, diagnosis, max_width=498, max_height=92, start_font_size=21, min_font_size=13, line_gap=5
    )
    y = 202
    for line in diag_lines:
        draw.text((215, y), line, fill=(20, 20, 25), font=diag_font)
        y += diag_lh

    draw.text((46, 300), "НАЗНАЧЕНИЕ / РЕЦЕПТ:", fill=(35, 65, 130), font=label_font)
    rec_font, rec_lines, rec_lh = _fit_wrapped_text(
        draw, recipe, max_width=666, max_height=98, start_font_size=20, min_font_size=13, line_gap=5
    )
    y = 330
    for line in rec_lines:
        draw.text((46, y), line, fill=(20, 20, 25), font=rec_font)
        y += rec_lh

    # Red stamp box at bottom right (below recipe lines).
    stamp_f = _load_font(21)
    stamp_t = "ГОДЕН К ДУРКЕ"
    draw.rectangle([475, 434, 715, 488], outline=(195, 30, 30), width=4)
    stw = draw.textlength(stamp_t, font=stamp_f)
    draw.text((475 + (240 - stw) / 2, 449), stamp_t, fill=(195, 30, 30), font=stamp_f)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def _load_avatar_square(
    avatar_bytes: Optional[bytes], display_name: str, size: int, grayscale: bool = False
) -> Image.Image:
    if avatar_bytes:
        try:
            avatar = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
        except Exception:
            avatar = _placeholder_avatar(display_name, size=size)
    else:
        avatar = _placeholder_avatar(display_name, size=size)
    avatar = ImageOps.fit(avatar, (size, size), method=Image.Resampling.LANCZOS)
    if grayscale:
        avatar = ImageOps.grayscale(avatar).convert("RGB")
        avatar = ImageOps.autocontrast(avatar, cutoff=2)
    return avatar


def generate_newspaper(
    hero_avatar_bytes: Optional[bytes],
    hero_name: str,
    headline: str,
    summary: str,
    quote: str,
) -> bytes:
    """Create a yellow-press newspaper front page 'ВЕЧЕРНИЙ ПИЗДЁЖ'."""
    width, height = 820, 560
    canvas = Image.new("RGB", (width, height), color=(234, 226, 208))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([16, 16, width - 16, height - 16], outline=(25, 25, 25), width=4)
    draw.line([(28, 92), (width - 28, 92)], fill=(25, 25, 25), width=4)
    draw.line([(28, 98), (width - 28, 98)], fill=(25, 25, 25), width=1)

    draw.text((34, 28), "ВЕЧЕРНИЙ ПИЗДЁЖ", fill=(20, 20, 20), font=_load_font(42))
    badge_font = _load_font(17)
    badge_txt = "ЭКСТРЕННЫЙ ВЫПУСК"
    bw = draw.textlength(badge_txt, font=badge_font)
    draw.text((width - 34 - bw, 44), badge_txt, fill=(175, 20, 20), font=badge_font)

    # Big headline.
    head_font, head_lines, head_lh = _fit_wrapped_text(
        draw, headline.upper(), max_width=750, max_height=80, start_font_size=30, min_font_size=18, line_gap=6
    )
    y = 112
    for line in head_lines:
        draw.text((32, y), line, fill=(180, 18, 18), font=head_font)
        y += head_lh

    # Left column: hero photo + caption.
    ava = _load_avatar_square(hero_avatar_bytes, hero_name, 220, grayscale=True)
    canvas.paste(ava, (34, 200))
    draw.rectangle([34, 200, 254, 420], outline=(20, 20, 20), width=3)
    hero_font = _load_font(15)
    draw.text(
        (34, 428),
        _fit_line(draw, f"ГЕРОЙ ДНЯ: {hero_name}", hero_font, 236),
        fill=(25, 25, 25),
        font=hero_font,
    )

    # Right column: summary text (auto-scales so full story fits without cutoff).
    body_font, body_lines, body_lh = _fit_wrapped_text(
        draw, summary.strip(), max_width=500, max_height=252, start_font_size=21, min_font_size=13, line_gap=6
    )

    y = 200
    for line in body_lines:
        draw.text((280, y), line, fill=(25, 25, 25), font=body_font)
        y += body_lh

    # Bottom quote box.
    draw.rectangle([34, 464, width - 34, 534], fill=(218, 210, 190), outline=(40, 40, 40), width=2)
    q_font, q_lines, q_lh = _fit_wrapped_text(
        draw, f"ЦИТАТА ДНЯ: «{quote}»", max_width=720, max_height=58, start_font_size=18, min_font_size=12, line_gap=5
    )
    qy = 472
    for ql in q_lines:
        draw.text((46, qy), ql, fill=(20, 20, 20), font=q_font)
        qy += q_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_marriage_cert(
    ava1_bytes: Optional[bytes],
    name1: str,
    ava2_bytes: Optional[bytes],
    name2: str,
    reason: str,
) -> bytes:
    """Create a meme ZAGS marriage certificate with two avatars."""
    width, height = 800, 540
    canvas = Image.new("RGB", (width, height), color=(253, 240, 244))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([16, 16, width - 16, height - 16], outline=(190, 45, 95), width=5)
    draw.rectangle([26, 26, width - 26, height - 26], outline=(218, 165, 32), width=2)

    draw.text((175, 40), "ЗАГС ТРИБУНАЛА ЧАТА", fill=(175, 30, 80), font=_load_font(34))
    draw.text((230, 82), "СВИДЕТЕЛЬСТВО О БРАКЕ", fill=(85, 30, 50), font=_load_font(24))

    ava1 = _load_avatar_square(ava1_bytes, name1, 170)
    ava2 = _load_avatar_square(ava2_bytes, name2, 170)
    canvas.paste(ava1, (110, 130))
    canvas.paste(ava2, (width - 280, 130))
    draw.rectangle([110, 130, 280, 300], outline=(190, 45, 95), width=4)
    draw.rectangle([width - 280, 130, width - 110, 300], outline=(190, 45, 95), width=4)

    draw.text((365, 190), "+", fill=(200, 35, 85), font=_load_font(64))

    name_font = _load_font(22)
    draw.text((110, 310), _fit_line(draw, name1, name_font, 230), fill=(35, 20, 25), font=name_font)
    draw.text((width - 280, 310), _fit_line(draw, name2, name_font, 230), fill=(35, 20, 25), font=name_font)

    r_font, reason_lines, r_lh = _fit_wrapped_text(
        draw, f"Причина союза: {reason}", max_width=680, max_height=100, start_font_size=20, min_font_size=13, line_gap=5
    )
    y = 352
    for line in reason_lines:
        draw.text((60, y), line, fill=(60, 25, 40), font=r_font)
        y += r_lh

    stamp_f = _load_font(18)
    stamp_t = "СОВЕТ ДА ЛЮБОВЬ"
    draw.rectangle([505, 456, 760, 504], outline=(185, 30, 80), width=3)
    stw = draw.textlength(stamp_t, font=stamp_f)
    draw.text((505 + (255 - stw) / 2, 470), stamp_t, fill=(185, 30, 80), font=stamp_f)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def _circle_avatar(
    avatar_bytes: Optional[bytes], display_name: str, size: int
) -> Image.Image:
    ava = _load_avatar_square(avatar_bytes, display_name, size, grayscale=False)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size, size], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(ava.convert("RGBA"), (0, 0), mask)
    return out


def generate_fake_dm_screenshot(
    ava1_bytes: Optional[bytes],
    name1: str,
    ava2_bytes: Optional[bytes],
    name2: str,
    messages: list[tuple[int, str]],
) -> bytes:
    """Create a dark-theme Telegram DM screenshot between two users."""
    width = 760
    msg_font = _load_font(22)
    time_font = _load_font(15)
    header_name_font = _load_font(24)
    sub_font = _load_font(16)

    # Pre-wrap messages to compute dynamic height by pixel width.
    tmp_draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    wrapped: list[tuple[int, list[str], str]] = []
    total_h = 100  # header + top padding
    for idx, (sender, text) in enumerate(messages[:6]):
        lines = _wrap_pixels(tmp_draw, text.strip(), msg_font, max_width=415, max_lines=12) or ["..."]
        t_str = f"03:{12 + idx:02d}"
        wrapped.append((sender, lines, t_str))
        total_h += len(lines) * 28 + 38

    height = max(500, total_h + 78)
    canvas = Image.new("RGB", (width, height), color=(14, 22, 33))
    draw = ImageDraw.Draw(canvas)

    # Top Telegram bar.
    draw.rectangle([0, 0, width, 78], fill=(23, 33, 43))
    draw.line([(0, 78), (width, 78)], fill=(10, 16, 24), width=2)
    draw.text((22, 22), "←", fill=(170, 185, 200), font=_load_font(28))

    header_ava = _circle_avatar(ava2_bytes, name2, 50)
    canvas.paste(header_ava, (64, 14), header_ava)
    draw.text((128, 14), name2[:26], fill=(245, 248, 252), font=header_name_font)
    draw.text((128, 44), "был(а) в сети в 03:18", fill=(115, 145, 175), font=sub_font)

    # Date pill.
    draw.rounded_rectangle([305, 92, 455, 120], radius=12, fill=(24, 37, 51))
    draw.text((342, 97), "Сегодня", fill=(185, 200, 215), font=sub_font)

    small_ava1 = _circle_avatar(ava1_bytes, name1, 38)
    small_ava2 = _circle_avatar(ava2_bytes, name2, 38)

    y = 136
    for sender, lines, t_str in wrapped:
        max_line_w = 0
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=msg_font)
            max_line_w = max(max_line_w, bbox[2] - bbox[0])

        bubble_w = max(140, min(500, max_line_w + 84))
        bubble_h = len(lines) * 28 + 24

        if sender == 2:
            # Incoming bubble on the left.
            bx0 = 66
            bx1 = bx0 + bubble_w
            canvas.paste(small_ava2, (18, y + bubble_h - 38), small_ava2)
            draw.rounded_rectangle([bx0, y, bx1, y + bubble_h], radius=16, fill=(24, 37, 51))
            ty = y + 10
            for line in lines:
                draw.text((bx0 + 14, ty), line, fill=(240, 244, 248), font=msg_font)
                ty += 28
            draw.text((bx1 - 50, y + bubble_h - 22), t_str, fill=(115, 138, 160), font=time_font)
        else:
            # Outgoing bubble on the right.
            bx1 = width - 66
            bx0 = bx1 - bubble_w
            canvas.paste(small_ava1, (width - 56, y + bubble_h - 38), small_ava1)
            draw.rounded_rectangle([bx0, y, bx1, y + bubble_h], radius=16, fill=(43, 82, 120))
            ty = y + 10
            for line in lines:
                draw.text((bx0 + 14, ty), line, fill=(245, 249, 255), font=msg_font)
                ty += 28
            draw.text((bx1 - 74, y + bubble_h - 22), f"{t_str} ✓✓", fill=(135, 185, 230), font=time_font)

        y += bubble_h + 14

    # Bottom input bar.
    draw.rectangle([0, height - 58, width, height], fill=(23, 33, 43))
    draw.line([(0, height - 58), (width, height - 58)], fill=(10, 16, 24), width=2)
    draw.text((26, height - 40), "Сообщение...", fill=(105, 125, 145), font=_load_font(20))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_tombstone(
    avatar_bytes: Optional[bytes],
    display_name: str,
    epitaph: str,
) -> bytes:
    """Create a dark marble tombstone meme image with B&W avatar and epitaph."""
    width, height = 680, 740
    canvas = Image.new("RGB", (width, height), color=(18, 21, 26))
    draw = ImageDraw.Draw(canvas)

    # Stone arch + slab.
    draw.pieslice([110, 40, width - 110, 320], start=180, end=360, fill=(76, 82, 92), outline=(120, 126, 138), width=4)
    draw.rectangle([110, 180, width - 110, 660], fill=(76, 82, 92), outline=(120, 126, 138), width=4)
    # Inner bevel.
    draw.rectangle([130, 190, width - 130, 640], outline=(52, 56, 64), width=3)
    # Base plinth.
    draw.rectangle([60, 656, width - 60, 710], fill=(54, 58, 66), outline=(105, 110, 120), width=3)

    draw.text((290, 78), "R.I.P.", fill=(225, 228, 234), font=_load_font(36))

    ava_size = 180
    ava = _load_avatar_square(avatar_bytes, display_name, ava_size, grayscale=True)
    mask = Image.new("L", (ava_size, ava_size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, ava_size, ava_size], fill=255)
    ax, ay = (width - ava_size) // 2, 135
    canvas.paste(ava.convert("RGBA"), (ax, ay), mask)
    draw.ellipse([ax - 3, ay - 3, ax + ava_size + 3, ay + ava_size + 3], outline=(200, 205, 215), width=4)

    name_font = _load_font(28)
    clean_name = _fit_line(draw, display_name, name_font, 380)
    bbox = draw.textbbox((0, 0), clean_name, font=name_font)
    nw = bbox[2] - bbox[0]
    draw.text(((width - nw) // 2, 338), clean_name, fill=(240, 242, 246), font=name_font)

    years = "???? — 2026"
    yb = draw.textbbox((0, 0), years, font=_load_font(20))
    draw.text(((width - (yb[2] - yb[0])) // 2, 376), years, fill=(190, 195, 205), font=_load_font(20))

    draw.line([(165, 415), (width - 165, 415)], fill=(52, 56, 64), width=3)

    ep_font, ep_lines, ep_lh = _fit_wrapped_text(
        draw, f"«{epitaph}»", max_width=380, max_height=190, start_font_size=23, min_font_size=14, line_gap=7
    )

    y = 442
    for line in ep_lines:
        lb = draw.textbbox((0, 0), line, font=ep_font)
        lw = lb[2] - lb[0]
        draw.text(((width - lw) // 2, y), line, fill=(230, 232, 238), font=ep_font)
        y += ep_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_resume_card(
    avatar_bytes: Optional[bytes],
    display_name: str,
    salary: str,
    experience: str,
    skills: str,
    fired_reason: str,
) -> bytes:
    """Create a HeadHunter-style meme resume card."""
    width, height = 800, 540
    canvas = Image.new("RGB", (width, height), color=(248, 249, 251))
    draw = ImageDraw.Draw(canvas)

    # Top red HH-style banner.
    draw.rectangle([0, 0, width, 74], fill=(214, 0, 28))
    draw.text((32, 20), "hh.chat // РЕЗЮМЕ КАНДИДАТА", fill=(255, 255, 255), font=_load_font(28))

    ava = _load_avatar_square(avatar_bytes, display_name, 165)
    canvas.paste(ava, (34, 98))
    draw.rectangle([34, 98, 199, 263], outline=(210, 214, 220), width=3)

    draw.text((224, 96), _fit_line(draw, display_name, _load_font(28), 540), fill=(20, 24, 30), font=_load_font(28))
    sal_f, sal_lines, sal_lh = _fit_wrapped_text(
        draw, f"Желаемая ЗП: {salary}", max_width=540, max_height=52, start_font_size=20, min_font_size=14, line_gap=4
    )
    ry = 134
    for line in sal_lines:
        draw.text((224, ry), line, fill=(0, 140, 60), font=sal_f)
        ry += sal_lh

    exp_f, exp_lines, exp_lh = _fit_wrapped_text(
        draw, f"Опыт: {experience}", max_width=540, max_height=82, start_font_size=19, min_font_size=13, line_gap=4
    )
    ry += 4
    for line in exp_lines:
        draw.text((224, ry), line, fill=(70, 76, 86), font=exp_f)
        ry += exp_lh

    draw.line([(34, 282), (width - 34, 282)], fill=(220, 224, 230), width=2)

    draw.text((34, 298), "КЛЮЧЕВЫЕ НАВЫКИ:", fill=(214, 0, 28), font=_load_font(20))
    sk_font, sk_lines, sk_lh = _fit_wrapped_text(
        draw, skills, max_width=730, max_height=84, start_font_size=21, min_font_size=14, line_gap=5
    )
    y = 328
    for line in sk_lines:
        draw.text((34, y), line, fill=(30, 34, 42), font=sk_font)
        y += sk_lh

    draw.text((34, 418), "ПРИЧИНА УВОЛЬНЕНИЯ С ПРОШЛОЙ РАБОТЫ:", fill=(120, 125, 135), font=_load_font(18))
    fr_font, fr_lines, fr_lh = _fit_wrapped_text(
        draw, fired_reason, max_width=730, max_height=76, start_font_size=21, min_font_size=14, line_gap=5
    )
    y = 446
    for line in fr_lines:
        draw.text((34, y), line, fill=(30, 34, 42), font=fr_font)
        y += fr_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_breaking_news(
    avatar_bytes: Optional[bytes],
    display_name: str,
    headline: str,
    ticker: str,
) -> bytes:
    """Create a 'ПЗДЦ TV' breaking news broadcast frame."""
    width, height = 840, 480
    canvas = Image.new("RGB", (width, height), color=(18, 28, 52))
    draw = ImageDraw.Draw(canvas)

    # Studio backdrop stripes.
    for x in range(0, width, 60):
        draw.line([(x, 0), (x + 120, height)], fill=(26, 40, 72), width=3)

    # LIVE ПЗДЦ TV badge.
    live_f = _load_font(20)
    live_t = "LIVE  •  ПЗДЦ TV"
    draw.rectangle([24, 22, 236, 62], fill=(205, 22, 28))
    ltw = draw.textlength(live_t, font=live_f)
    draw.text((24 + (212 - ltw) / 2, 31), live_t, fill=(255, 255, 255), font=live_f)

    # Avatar in broadcast frame.
    ava = _load_avatar_square(avatar_bytes, display_name, 246)
    canvas.paste(ava, (32, 84))
    draw.rectangle([32, 84, 278, 330], outline=(230, 235, 245), width=4)

    # Main headline area.
    draw.rectangle([304, 84, 812, 330], fill=(12, 18, 34), outline=(55, 80, 130), width=2)
    h_font, h_lines, h_lh = _fit_wrapped_text(
        draw, headline.upper(), max_width=468, max_height=216, start_font_size=28, min_font_size=16, line_gap=8
    )
    y = 104
    for line in h_lines:
        draw.text((324, y), line, fill=(250, 250, 255), font=h_font)
        y += h_lh

    # Red СРОЧНО banner + white info bar.
    sro_f = _load_font(25)
    sro_t = "СРОЧНО"
    draw.rectangle([0, 350, 175, 400], fill=(215, 20, 25))
    stw = draw.textlength(sro_t, font=sro_f)
    draw.text(((175 - stw) / 2, 362), sro_t, fill=(255, 255, 255), font=sro_f)
    draw.rectangle([175, 350, width, 400], fill=(242, 244, 248))
    sub_f = _load_font(20)
    draw.text(
        (192, 364),
        _fit_line(draw, f"ГЕРОЙ ЭФИРА: {display_name}  •  СПЕЦРЕПОРТАЖ", sub_f, 628),
        fill=(18, 20, 25),
        font=sub_f,
    )

    # Bottom ticker bar (auto-scales so full text fits without cutoff).
    draw.rectangle([0, 400, width, height], fill=(10, 14, 24))
    tick_f, t_lines, tick_lh = _fit_wrapped_text(
        draw, f"▶ {ticker}", max_width=790, max_height=68, start_font_size=18, min_font_size=13, line_gap=5
    )
    ty = 428 if len(t_lines) == 1 else 410
    for line in t_lines:
        draw.text((24, ty), line, fill=(235, 200, 70), font=tick_f)
        ty += tick_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_tarot_card(
    avatar_bytes: Optional[bytes],
    display_name: str,
    card_name: str,
    is_reversed: bool = False,
) -> bytes:
    """Create a mystic gold-framed meme Tarot card."""
    width, height = 520, 760
    canvas = Image.new("RGB", (width, height), color=(22, 14, 38))
    draw = ImageDraw.Draw(canvas)

    gold = (218, 175, 65)
    draw.rectangle([18, 18, width - 18, height - 18], outline=gold, width=5)
    draw.rectangle([30, 30, width - 30, height - 30], outline=(145, 110, 45), width=2)

    top_label = "ПЕРЕВЁРНУТАЯ КАРТА" if is_reversed else "АРКАН ДНЯ"
    tl_font = _load_font(22)
    tb = draw.textbbox((0, 0), top_label, font=tl_font)
    draw.text(((width - (tb[2] - tb[0])) // 2, 48), top_label, fill=gold, font=tl_font)

    ava = _load_avatar_square(avatar_bytes, display_name, 300)
    if is_reversed:
        ava = ava.rotate(180)
    canvas.paste(ava, (110, 105))
    draw.rectangle([110, 105, 410, 405], outline=gold, width=4)

    draw.line([(60, 440), (width - 60, 440)], fill=gold, width=2)

    title_font, lines, t_lh = _fit_wrapped_text(
        draw, card_name.upper(), max_width=420, max_height=198, start_font_size=30, min_font_size=18, line_gap=8
    )
    y = 472
    for line in lines:
        lb = draw.textbbox((0, 0), line, font=title_font)
        draw.text(((width - (lb[2] - lb[0])) // 2, y), line, fill=(248, 240, 220), font=title_font)
        y += t_lh

    sub_font = _load_font(20)
    sub = _fit_line(draw, f"Для: {display_name}", sub_font, 420)
    sb = draw.textbbox((0, 0), sub, font=sub_font)
    draw.text(((width - (sb[2] - sb[0])) // 2, height - 78), sub, fill=(190, 175, 210), font=sub_font)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_book_cover(
    avatar_bytes: Optional[bytes],
    display_name: str,
    book_title: str,
    subtitle: str,
) -> bytes:
    """Create a hardcover autobiography meme book cover."""
    width, height = 540, 780
    canvas = Image.new("RGB", (width, height), color=(115, 22, 28))
    draw = ImageDraw.Draw(canvas)

    # Book spine shadow on the left.
    draw.rectangle([0, 0, 34, height], fill=(78, 12, 16))
    draw.line([(36, 0), (36, height)], fill=(155, 45, 50), width=3)

    gold = (228, 188, 92)
    draw.rectangle([50, 24, width - 22, height - 24], outline=gold, width=3)

    author_font = _load_font(24)
    author_lbl = _fit_line(draw, display_name.upper(), author_font, 430)
    ab = draw.textbbox((0, 0), author_lbl, font=author_font)
    draw.text(((width + 28 - (ab[2] - ab[0])) // 2, 46), author_lbl, fill=gold, font=author_font)

    title_font, t_lines, t_lh = _fit_wrapped_text(
        draw, book_title.upper(), max_width=430, max_height=144, start_font_size=32, min_font_size=18, line_gap=8
    )
    y = 98
    for line in t_lines:
        tb = draw.textbbox((0, 0), line, font=title_font)
        draw.text(((width + 28 - (tb[2] - tb[0])) // 2, y), line, fill=(252, 248, 240), font=title_font)
        y += t_lh

    ava = _load_avatar_square(avatar_bytes, display_name, 260)
    ax = (width + 28 - 260) // 2
    canvas.paste(ava, (ax, 250))
    draw.rectangle([ax, 250, ax + 260, 510], outline=gold, width=4)

    sub_font, s_lines, s_lh = _fit_wrapped_text(
        draw, subtitle, max_width=430, max_height=160, start_font_size=20, min_font_size=14, line_gap=6
    )
    sy = 540
    for line in s_lines:
        sb = draw.textbbox((0, 0), line, font=sub_font)
        draw.text(((width + 28 - (sb[2] - sb[0])) // 2, sy), line, fill=(240, 228, 210), font=sub_font)
        sy += s_lh

    pub = "ИЗДАТЕЛЬСТВО «БАЛАБОЛ-ПРЕСС»"
    pb = draw.textbbox((0, 0), pub, font=_load_font(17))
    draw.text(((width + 28 - (pb[2] - pb[0])) // 2, height - 66), pub, fill=gold, font=_load_font(17))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()




def generate_fine_ticket(
    display_name: str,
    violation: str,
    amount: int,
) -> bytes:
    """Create a GIBDD/police-style fine receipt image."""
    width, height = 740, 460
    canvas = Image.new("RGB", (width, height), color=(246, 246, 242))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([16, 16, width - 16, height - 16], outline=(30, 35, 45), width=3)
    draw.rectangle([16, 16, width - 16, 84], fill=(28, 52, 110))
    draw.text((34, 34), "ГИБДД ЧАТА // ПОСТАНОВЛЕНИЕ О ШТРАФЕ", fill=(255, 255, 255), font=_load_font(24))

    draw.text(
        (36, 108),
        _fit_line(draw, f"НАРУШИТЕЛЬ: {display_name}", _load_font(24), 660),
        fill=(20, 22, 28),
        font=_load_font(24),
    )
    draw.line([(36, 148), (width - 36, 148)], fill=(180, 185, 195), width=2)

    draw.text((36, 166), "СУТЬ ПРАВОНАРУШЕНИЯ:", fill=(185, 25, 25), font=_load_font(20))
    v_font, v_lines, v_lh = _fit_wrapped_text(
        draw, violation, max_width=660, max_height=120, start_font_size=23, min_font_size=14, line_gap=6
    )
    y = 200
    for line in v_lines:
        draw.text((36, y), line, fill=(20, 22, 28), font=v_font)
        y += v_lh

    fine_f = _load_font(25)
    fine_t = f"ШТРАФ: {amount} БАЛЛОВ"
    draw.rectangle([36, 330, 406, 410], fill=(252, 232, 232), outline=(195, 28, 28), width=3)
    ftw = draw.textlength(fine_t, font=fine_f)
    draw.text((36 + (370 - ftw) / 2, 354), fine_t, fill=(195, 28, 28), font=fine_f)

    # Fake barcode on bottom right.
    bx = 440
    for i in range(28):
        bw = 3 if i % 3 == 0 else (6 if i % 5 == 0 else 2)
        draw.rectangle([bx, 335, bx + bw, 405], fill=(25, 25, 30))
        bx += bw + 4

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()



def quote_image_to_sticker_png(image_bytes: bytes) -> bytes:
    """Convert a quote card image into a 512px-wide PNG valid for Telegram static stickers."""
    img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
    w, h = img.size
    if w >= h:
        new_w = 512
        new_h = max(1, int(round(h * (512 / w))))
    else:
        new_h = 512
        new_w = max(1, int(round(w * (512 / h))))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    resized.save(out, format="PNG")
    return out.getvalue()


def generate_passport_card(
    avatar_bytes: Optional[bytes],
    display_name: str,
    doc_number: str,
    title: str,
    points: int,
    convictions: int,
    bs_caught: int,
    traits: str,
    quote: str,
) -> bytes:
    """Create a chat citizen passport PNG card (820x520)."""
    width, height = 820, 520
    canvas = Image.new("RGB", (width, height), color=(248, 242, 232))
    draw = ImageDraw.Draw(canvas)

    # Outer double border + maroon passport header.
    maroon = (128, 22, 38)
    draw.rectangle([10, 10, width - 10, height - 10], outline=maroon, width=4)
    draw.rectangle([18, 18, width - 18, height - 18], outline=(195, 165, 115), width=2)
    draw.rectangle([18, 18, width - 18, 78], fill=maroon)

    hdr_f = _load_font(25)
    hdr_t = "ПАСПОРТ ГРАЖДАНИНА ЧАТА"
    htw = draw.textlength(hdr_t, font=hdr_f)
    draw.text((34, 34), hdr_t, fill=(250, 240, 210), font=hdr_f)

    num_f = _load_font(18)
    num_t = _fit_line(draw, f"№ {doc_number}", num_f, max(120, width - 80 - int(htw)))
    ntw = draw.textlength(num_t, font=num_f)
    draw.text((width - 34 - ntw, 38), num_t, fill=(240, 215, 165), font=num_f)

    # Left: photo + status stamp.
    ava = _load_avatar_square(avatar_bytes, display_name, 195)
    canvas.paste(ava, (38, 102))
    draw.rectangle([38, 102, 233, 297], outline=maroon, width=3)

    is_criminal = convictions > 0
    stamp_color = (185, 24, 24) if is_criminal else (24, 115, 65)
    stamp_text = "РЕЦИДИВИСТ" if is_criminal else "ЧИСТ ПЕРЕД ЗАКОНОМ"
    stamp_f = _load_font(16)
    draw.rectangle([38, 314, 233, 356], fill=(252, 246, 240), outline=stamp_color, width=3)
    st_fit = _fit_line(draw, stamp_text, stamp_f, 180)
    stw = draw.textlength(st_fit, font=stamp_f)
    draw.text((38 + (195 - stw) / 2, 326), st_fit, fill=stamp_color, font=stamp_f)

    # Right: citizen fields.
    lbl_f = _load_font(16)
    val_f = _load_font(22)
    small_f = _load_font(19)
    rx = 262
    max_rw = width - rx - 34

    draw.text((rx, 102), "ВЛАДЕЛЕЦ:", fill=maroon, font=lbl_f)
    draw.text((rx, 122), _fit_line(draw, display_name, val_f, max_rw), fill=(20, 22, 28), font=val_f)

    draw.text((rx, 158), "ПОГОНЯЛО / ТЕГ:", fill=maroon, font=lbl_f)
    draw.text((rx, 178), _fit_line(draw, title or "Без погоняла", small_f, max_rw), fill=(45, 48, 55), font=small_f)

    draw.text((rx, 212), "ДОСЬЕ:", fill=maroon, font=lbl_f)
    stats_line = f"Баланс: {points} б.  •  Ходки: {convictions}  •  Пиздёж: {bs_caught}"
    draw.text((rx, 232), _fit_line(draw, stats_line, small_f, max_rw), fill=(25, 28, 35), font=small_f)

    draw.text((rx, 266), "ОСОБЫЕ ПРИМЕТЫ:", fill=maroon, font=lbl_f)
    trait_font, trait_lines, trait_lh = _fit_wrapped_text(
        draw, traits, max_width=max_rw, max_height=86, start_font_size=19, min_font_size=13, line_gap=5
    )
    ty = 288
    for line in trait_lines:
        draw.text((rx, ty), line, fill=(35, 38, 45), font=trait_font)
        ty += trait_lh

    # Bottom quote box.
    draw.rectangle([38, 382, width - 38, height - 32], fill=(240, 232, 218), outline=(185, 165, 135), width=2)
    draw.text((52, 392), "КОРОННАЯ ЦИТАТА:", fill=maroon, font=lbl_f)
    q_f, q_lines, q_lh = _fit_wrapped_text(
        draw, f"«{quote}»", max_width=width - 108, max_height=66, start_font_size=18, min_font_size=12, line_gap=4
    )
    qy = 416
    for line in q_lines:
        draw.text((52, qy), line, fill=(30, 32, 38), font=q_f)
        qy += q_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def generate_shame_poster(chat_title: str, summary: dict[str, object]) -> bytes:
    """Create a dark-editorial 'Hall of Shame' poster PNG (900x840) for the chat."""
    width, height = 900, 840
    canvas = Image.new("RGB", (width, height), color=(15, 17, 23))
    draw = ImageDraw.Draw(canvas)

    # Outer frame + crimson-gold header banner.
    draw.rectangle([14, 14, width - 14, height - 14], outline=(52, 56, 72), width=2)
    draw.rectangle([14, 14, width - 14, 118], fill=(120, 22, 36))
    draw.rectangle([14, 115, width - 14, 118], fill=(215, 170, 75))

    title_f = _load_font(34)
    sub_f = _load_font(19)
    draw.text((38, 28), "ИТОГИ ПОЗОРА ЧАТА", fill=(255, 245, 230), font=title_f)
    treasury = int(summary.get("treasury") or 0)
    sub_txt = _fit_line(draw, f"{chat_title}  •  Общак: {treasury} б.", sub_f, width - 76)
    draw.text((38, 76), sub_txt, fill=(245, 210, 140), font=sub_f)

    def _fmt_entry(key: str, unit: str, empty_txt: str = "Пока чисто") -> tuple[str, str]:
        val = summary.get(key)
        if isinstance(val, tuple) and len(val) == 2:
            return str(val[0]), f"{val[1]} {unit}"
        return empty_txt, "—"

    cards = [
        ("РЕЦИДИВИСТ #1", (220, 68, 68), *_fmt_entry("criminal", "ходок")),
        ("ГЛАВНЫЙ ПИЗДАБОЛ", (235, 130, 50), *_fmt_entry("liar", "вбросов")),
        ("ТОП-СУТЯГА / СТУКАЧ", (215, 175, 55), *_fmt_entry("snitch", "доносов")),
        ("КОРОЛЬ ФЛУДА", (75, 165, 235), *_fmt_entry("flooder", "сообщений")),
        ("ГЛАВНЫЙ ОЛИГАРХ", (70, 195, 120), *_fmt_entry("rich", "б.")),
        ("ГЛАВНЫЙ БОМЖ", (165, 115, 225), *_fmt_entry("broke", "б.")),
    ]

    lbl_f = _load_font(15)
    name_f = _load_font(24)
    stat_f = _load_font(20)

    card_w = 412
    card_h = 138
    gap_x = 24
    gap_y = 20
    start_x = 26
    start_y = 142

    for idx, (label, accent, who, metric) in enumerate(cards):
        col = idx % 2
        row = idx // 2
        x1 = start_x + col * (card_w + gap_x)
        y1 = start_y + row * (card_h + gap_y)
        x2 = x1 + card_w
        y2 = y1 + card_h

        draw.rounded_rectangle([x1, y1, x2, y2], radius=12, fill=(24, 27, 36), outline=(46, 50, 66), width=2)
        draw.rectangle([x1, y1 + 14, x1 + 6, y2 - 14], fill=accent)
        draw.text((x1 + 22, y1 + 16), label, fill=accent, font=lbl_f)
        draw.text((x1 + 22, y1 + 46), _fit_line(draw, who, name_f, card_w - 40), fill=(242, 244, 248), font=name_f)
        draw.text((x1 + 22, y1 + 88), _fit_line(draw, metric, stat_f, card_w - 40), fill=(175, 182, 200), font=stat_f)

    # Bottom golden quote box.
    qy1 = start_y + 3 * (card_h + gap_y) + 4
    qy2 = height - 28
    draw.rounded_rectangle([26, qy1, width - 26, qy2], radius=12, fill=(28, 24, 22), outline=(205, 165, 70), width=2)
    draw.text((46, qy1 + 16), "ЗОЛОТАЯ ЦИТАТА ИЗ АРХИВА", fill=(230, 185, 85), font=lbl_f)

    q_val = summary.get("quote")
    if isinstance(q_val, tuple) and len(q_val) == 2:
        q_author, q_text = str(q_val[0]), str(q_val[1])
        q_f, q_lines, q_lh = _fit_wrapped_text(
            draw,
            f"«{q_text}» — {q_author}",
            max_width=width - 96,
            max_height=max(60, qy2 - qy1 - 58),
            start_font_size=20,
            min_font_size=13,
            line_gap=6,
        )
    else:
        q_f = _load_font(20)
        q_lh = 28
        q_lines = ["Пока никто не сохранил ни одной крылатой фразы (/цитата)."]

    cy = qy1 + 48
    for line in q_lines:
        draw.text((46, cy), line, fill=(245, 240, 225), font=q_f)
        cy += q_lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()

def generate_weekly_poster(
    chat_title: str, stats: dict[str, object], digest: dict[str, str]
) -> bytes:
    """Create a dark-editorial 'Weekly Digest' poster PNG (900x760) for admins."""
    width, height = 900, 760
    canvas = Image.new("RGB", (width, height), color=(14, 18, 26))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([14, 14, width - 14, height - 14], outline=(52, 60, 80), width=2)
    draw.rectangle([14, 14, width - 14, 114], fill=(24, 58, 115))
    draw.rectangle([14, 111, width - 14, 115], fill=(95, 180, 255))

    title_f = _load_font(34)
    sub_f = _load_font(19)
    draw.text((38, 26), "ИТОГИ НЕДЕЛИ ЧАТА", fill=(245, 250, 255), font=title_f)
    msg_cnt = int(stats.get("msg_count") or 0)
    cases_cnt = int(stats.get("cases_count") or 0)
    treasury = int(stats.get("treasury") or 0)
    sub_txt = _fit_line(
        draw,
        f"{chat_title}  •  Сообщений: {msg_cnt}  •  Судов: {cases_cnt}  •  Общак: {treasury} б.",
        sub_f,
        width - 76,
    )
    draw.text((38, 74), sub_txt, fill=(175, 215, 255), font=sub_f)

    lbl_f = _load_font(15)
    body_f = _load_font(20)

    # Top row: 2 compact stat cards (Top flooders + Top defendants).
    flooders = stats.get("top_flooders") or []
    defendants = stats.get("top_defendants") or []

    def _draw_list_card(x1: int, y1: int, x2: int, y2: int, title: str, accent: tuple[int, int, int], items: list) -> None:
        draw.rounded_rectangle([x1, y1, x2, y2], radius=12, fill=(22, 26, 36), outline=(48, 54, 72), width=2)
        draw.rectangle([x1, y1 + 12, x1 + 6, y2 - 12], fill=accent)
        draw.text((x1 + 22, y1 + 14), title, fill=accent, font=lbl_f)
        yy = y1 + 42
        if not items:
            draw.text((x1 + 22, yy), "Пока пусто", fill=(160, 168, 185), font=body_f)
            return
        for idx, (who, cnt) in enumerate(items[:3], 1):  # type: ignore[misc]
            line = _fit_line(draw, f"{idx}. {who} — {cnt}", body_f, x2 - x1 - 40)
            draw.text((x1 + 22, yy), line, fill=(238, 242, 248), font=body_f)
            yy += 30

    _draw_list_card(28, 134, 440, 276, "ТОП ФЛУДЕРОВ (7 ДНЕЙ)", (75, 175, 245), list(flooders))  # type: ignore[arg-type]
    _draw_list_card(460, 134, width - 28, 276, "ЧАЩЕ ВСЕГО ПОД СУДОМ", (235, 95, 95), list(defendants))  # type: ignore[arg-type]

    # Bottom 3 narrative sections from LLM.
    sections = [
        ("ГЛАВНЫЕ ТЕМЫ НЕДЕЛИ", (95, 205, 145), digest.get("topics", ""), 294, 434),
        ("ДРАМА / СРАЧ НЕДЕЛИ", (240, 155, 65), digest.get("drama", ""), 450, 586),
        ("ГЕРОЙ / МЕМ НЕДЕЛИ", (185, 130, 245), digest.get("mvp", ""), 602, height - 28),
    ]
    for sec_title, accent, content, y1, y2 in sections:
        draw.rounded_rectangle([28, y1, width - 28, y2], radius=12, fill=(22, 26, 36), outline=(48, 54, 72), width=2)
        draw.rectangle([28, y1 + 12, 34, y2 - 12], fill=accent)
        draw.text((50, y1 + 14), sec_title, fill=accent, font=lbl_f)
        font, lines, lh = _fit_wrapped_text(
            draw,
            content or "—",
            max_width=width - 104,
            max_height=max(44, y2 - y1 - 48),
            start_font_size=19,
            min_font_size=13,
            line_gap=5,
        )
        cy = y1 + 40
        for line in lines:
            draw.text((50, cy), line, fill=(238, 242, 248), font=font)
            cy += lh

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


def _wrap_by_px(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, max_px: int) -> list[str]:
    words = (text or "").split()
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if draw.textlength(cand, font=font) <= max_px:
            cur = cand
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def generate_rpg_card(
    avatar_bytes: bytes | None,
    display_name: str,
    rpg_class: str,
    level: int,
    perk: str,
    stats: dict[str, int],
) -> bytes:
    """Render an RPG character sheet card (760x520 PNG) for /класс."""
    w, h = 760, 520
    img = Image.new("RGB", (w, h), (18, 20, 30))
    draw = ImageDraw.Draw(img)

    draw.rectangle((12, 12, w - 12, h - 12), outline=(92, 74, 158), width=3)
    draw.rectangle((12, 12, w - 12, 86), fill=(36, 30, 66))

    f_title = _load_font(25)
    f_sub = _load_font(20)
    f_stat = _load_font(19)

    header_txt = f"RPG-ПРОФИЛЬ: {display_name}"
    while len(header_txt) > 16 and draw.textlength(header_txt, font=f_title) > 540:
        header_txt = header_txt[:-2].rstrip() + "…"
    draw.text((28, 25), header_txt, font=f_title, fill=(248, 224, 130))
    draw.text((w - 145, 25), f"LVL {level}", font=f_title, fill=(140, 240, 180))

    ava_size = 136
    ava_x, ava_y = 32, 112
    ava = _circle_avatar(avatar_bytes, display_name, ava_size)
    img.paste(ava, (ava_x, ava_y), ava)

    cls_txt = f"Класс: {rpg_class}"
    while len(cls_txt) > 10 and draw.textlength(cls_txt, font=f_sub) > 520:
        cls_txt = cls_txt[:-2].rstrip() + "…"
    draw.text((196, 110), cls_txt, font=f_sub, fill=(235, 238, 250))

    bar_colors = {
        "Духота": (235, 110, 90),
        "Угар": (250, 198, 72),
        "Слив": (148, 130, 246),
        "Харизма": (82, 214, 146),
    }
    y_cursor = 156
    for stat_name in ("Духота", "Угар", "Слив", "Харизма"):
        val = max(0, min(100, int(stats.get(stat_name, 50))))
        draw.text((196, y_cursor), stat_name, font=f_stat, fill=(210, 216, 232))
        bar_x, bar_y, bar_w, bar_h = 315, y_cursor + 4, 340, 18
        draw.rounded_rectangle((bar_x, bar_y, bar_x + bar_w, bar_y + bar_h), radius=6, fill=(42, 46, 68))
        fill_w = max(8, int(bar_w * (val / 100.0)))
        draw.rounded_rectangle(
            (bar_x, bar_y, bar_x + fill_w, bar_y + bar_h),
            radius=6,
            fill=bar_colors.get(stat_name, (100, 180, 255)),
        )
        draw.text((bar_x + bar_w + 14, y_cursor), f"{val}", font=f_stat, fill=(240, 242, 250))
        y_cursor += 44

    draw.rounded_rectangle((28, 354, w - 28, h - 28), radius=10, fill=(28, 31, 48), outline=(72, 62, 120), width=2)
    draw.text((44, 366), "Коронная пассивка:", font=f_sub, fill=(248, 224, 130))

    max_box_px = (w - 44) - 44  # 672px inside box with 16px margin each side
    chosen_font = _load_font(18)
    perk_lines: list[str] = []
    for fsize in (18, 16, 14):
        cand_font = _load_font(fsize)
        cand_lines = _wrap_by_px(draw, perk.strip(), cand_font, max_box_px)
        chosen_font = cand_font
        perk_lines = cand_lines
        if len(cand_lines) <= 3:
            break
    perk_lines = perk_lines[:3]
    py = 400
    line_step = 26 if len(perk_lines) <= 2 else 23
    for ln in perk_lines:
        draw.text((44, py), ln, font=chosen_font, fill=(224, 228, 242))
        py += line_step

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()
