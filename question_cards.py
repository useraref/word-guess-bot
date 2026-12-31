"""Theme-independent Persian letter tiles for word questions."""
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, features

FONT_PATH = Path(__file__).resolve().parent / "assets" / "fonts" / "Vazirmatn.ttf"
WIDTH = 840
PER_ROW = 7
TILE = 88
GAP = 12
BG = "#172238"
PANEL = "#24334b"
INK = "#f3f7ff"
MUTED = "#a7b7d1"
TILE_BG = "#33567f"
TILE_EDGE = "#6288b1"
FOUND = "#75dfce"


def _font(size, bold=False):
    font = ImageFont.truetype(str(FONT_PATH), size)
    if bold:
        font.set_variation_by_axes([700])
    return font


def render_question_card(question) -> BytesIO:
    """Render scrambled letters and revealed positions without exposing hidden slots."""
    letters = question.scrambled_word.split(" • ")
    from word_db import normalise_word
    target = normalise_word(question.original_word)
    rows = (max(1, len(letters)) + PER_ROW - 1) // PER_ROW
    hint_rows = (max(1, len(target)) + PER_ROW - 1) // PER_ROW
    height = 92 + rows * (TILE + GAP) + 70 + hint_rows * (TILE + GAP) + 28
    image = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(image)
    title_font, tile_font = _font(28, True), _font(43, True)
    rtl = {"direction": "rtl", "language": "fa"} if features.check_feature("raqm") else {}

    def heading(text, y, color):
        if rtl:
            draw.text((WIDTH - 32, y), text, font=title_font, fill=color, anchor="ra", **rtl)

    def tiles(items, top, hint=False):
        for offset in range(0, len(items), PER_ROW):
            chunk = items[offset:offset + PER_ROW]
            span = len(chunk) * TILE + (len(chunk) - 1) * GAP
            right = (WIDTH + span) // 2
            y = top + (offset // PER_ROW) * (TILE + GAP)
            for index, item in enumerate(chunk):
                x = right - TILE - index * (TILE + GAP)
                visible = not hint or offset + index in question.revealed
                fill = FOUND if hint and visible else TILE_BG if not hint else PANEL
                edge = FOUND if hint and visible else TILE_EDGE
                draw.rounded_rectangle((x, y, x + TILE, y + TILE), radius=17,
                                       fill=fill, outline=edge, width=2)
                if visible:
                    draw.text((x + TILE / 2, y + TILE / 2), item, font=tile_font,
                              fill=BG if hint else INK, anchor="mm")
                else:
                    draw.rounded_rectangle((x + 31, y + 42, x + 57, y + 46),
                                           radius=2, fill=MUTED)

    heading("حروف به‌هم‌ریخته", 23, INK)
    tiles(letters, 72)
    hint_top = 72 + rows * (TILE + GAP) + 50
    heading("راهنمای جای حروف", hint_top - 49, MUTED)
    tiles(list(target), hint_top, hint=True)
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    output.name = "question.png"
    output.seek(0)
    return output


def question_caption(question, total, level):
    return (f"🎯 <b>سؤال {question.question_number} از {total}</b>\n"
            f"📊 {level} · ⏱ {question.timeout} ثانیه\n"
            "💡 خانه‌های فیروزه‌ای جای حروف آشکارشده‌اند.\n"
            "با حروف تصویر کلمه بسازید و در گروه بنویسید.")
