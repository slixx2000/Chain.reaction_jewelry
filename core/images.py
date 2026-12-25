"""Turn a phone photo into something a mobile connection can actually load.

An unprocessed 12MP JPEG is 3-6MB. The browse grid shows twelve at ~350px wide.
Serving the originals there is the single worst performance problem the site
has, so every upload is resized on the way in.
"""
import io
from pathlib import Path

from django.core.files.base import ContentFile
from PIL import Image, ImageDraw, ImageFont, ImageOps

# Longest edge, in pixels.
FULL_SIZE = 1600      # detail page, retina-comfortable
THUMB_SIZE = 700      # grid cards at ~350px CSS, doubled for retina
QUALITY = 82          # visually lossless enough for jewelry, roughly 1/20th the bytes
THUMB_QUALITY = 60    # grainy dark backdrops cost the most bytes and show the least


def process(image_field, max_side, quality=QUALITY):
    """Return a resized, EXIF-stripped WebP `ContentFile`, or None.

    WebP because it is both smaller than JPEG and keeps transparency, so one
    output format covers every input we accept.
    """
    if not image_field:
        return None

    image_field.open()
    with Image.open(image_field) as img:
        # Phones record orientation in EXIF rather than rotating the pixels.
        # Apply it now, because stripping EXIF afterwards would lose it and the
        # picture would appear sideways.
        img = ImageOps.exif_transpose(img)

        if img.mode not in ('RGB', 'RGBA'):
            img = img.convert('RGBA' if 'A' in img.mode else 'RGB')

        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.LANCZOS)

        buffer = io.BytesIO()
        # No exif= argument, so location data from the phone is dropped.
        img.save(buffer, format='WEBP', quality=quality, method=6)

    stem = Path(image_field.name).stem or 'image'
    return ContentFile(buffer.getvalue(), name=f'{stem}.webp')


# The link preview card. Colours match static/tailwind.config.js.
CARD_SIZE = (1200, 630)   # what WhatsApp, Facebook and X show uncropped
CARD_PHOTO_WIDTH = 504    # 4:5, like the cards on the site
OBSIDIAN, CHARCOAL, IVORY, MUTED, ANTIQUE = '#090909', '#151515', '#f1eee7', '#a3a19c', '#d6a21a'
FONTS = Path(__file__).parent / 'fonts'


def _font(name, size, *axes):
    font = ImageFont.truetype(FONTS / f'{name}.ttf', size)
    font.set_variation_by_axes(list(axes))
    return font


def _caps(draw, xy, text, size, fill):
    """Letter-spaced capitals, the site's `.caps`."""
    x, y = xy
    font = _font('HankenGrotesk', size, 600)
    for letter in text.upper():
        draw.text((x, y), letter, font=font, fill=fill)
        x += font.getlength(letter) + size * .15


def _wrap(text, font, width):
    lines = []
    for word in text.split():
        if lines and font.getlength(f'{lines[-1]} {word}') <= width:
            lines[-1] += f' {word}'
        else:
            lines.append(word)
    return lines


def _fit_title(text, width):
    """The largest size at which the title takes at most four lines."""
    for size in (76, 64, 54, 44):
        # The small-print cut: previews are shrunk, and display hairlines vanish.
        font = _font('BodoniModa', size, 450, 14)
        lines = _wrap(text, font, width)
        if len(lines) <= 4 and all(font.getlength(line) <= width for line in lines):
            return font, lines
    lines = lines[:4]
    while lines[-1] and font.getlength(f'{lines[-1]}…') > width:
        lines[-1] = lines[-1][:-1]
    if ' '.join(lines) != ' '.join(text.split()):
        lines[-1] += '…'
    return font, lines


def share_card(photo, title, line, sold=False):
    """JPEG bytes for link previews: the photo beside the title and price.

    JPEG because WhatsApp's WebP support is not documented.
    """
    width, height = CARD_SIZE
    card = Image.new('RGB', CARD_SIZE, OBSIDIAN)
    draw = ImageDraw.Draw(card)
    left = 72

    if photo:
        with photo.open() as source, Image.open(source) as img:
            img = ImageOps.fit(img.convert('RGBA'), (CARD_PHOTO_WIDTH, height), Image.LANCZOS)
        panel = Image.new('RGBA', img.size, CHARCOAL)
        panel.alpha_composite(img)
        panel = panel.convert('RGB')
        if sold:  # Greyed and dimmed, as on the site.
            panel = Image.blend(Image.new('RGB', img.size, OBSIDIAN),
                                panel.convert('L').convert('RGB'), .4)
        card.paste(panel, (0, 0))
        left += CARD_PHOTO_WIDTH

    right = width - 72
    _caps(draw, (left, 64), 'Chain Reaction', 22, ANTIQUE)

    font, lines = _fit_title(title, right - left)
    leading = round(font.size * 1.15)
    y = (height - leading * len(lines)) // 2 - 20
    for text in lines:
        draw.text((left, y), text, font=font, fill=MUTED if sold else IVORY)
        y += leading

    draw.line((left, 500, right, 500), fill='#373633')
    _caps(draw, (left, 526), line, 38, MUTED if sold else ANTIQUE)

    buffer = io.BytesIO()
    card.save(buffer, format='JPEG', quality=QUALITY)
    return buffer.getvalue()


def full(image_field):
    return process(image_field, FULL_SIZE)


def thumbnail(image_field):
    return process(image_field, THUMB_SIZE, THUMB_QUALITY)
