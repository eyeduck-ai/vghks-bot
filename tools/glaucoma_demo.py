"""Build-only geometric test cards for the offline glaucoma viewer's synthetic ZIP."""
from io import BytesIO
from math import pi, sin

from PIL import Image, ImageDraw, ImageFont
from vghks_sdk.models import BinaryAsset

from vghks_bot.retina_download import demo

_LABELS = {demo._VF: "VF", "Microsonography": "OCT", "Fundus Color Photo Picture, eac": "Color",
           "FAG": "FAG", "Pachometry": "Pachometry"}
_PALETTE = ("#42e5cd", "#7bc4ff", "#b699ff", "#ff9770", "#ffd971")


def _pattern(draw, label, variant):
    # These deliberately use plain geometry, without anatomy, measurements or findings.
    if label == "VF":
        for i in range(16):
            for j in range(8):
                x, y = 110 + 108 * i, 306 + 108 * j
                color = _PALETTE[(i + j + variant) % 3]
                if (i + 2 * j + variant) % 5 < 2:
                    draw.ellipse((x, y, x + 80, y + 80), fill=color)
                else:
                    draw.rounded_rectangle((x, y, x + 80, y + 80), 10, outline=color, width=6)
    elif label == "OCT":
        for x in range(96, 1825, 96):
            draw.line((x, 300, x, 1164), fill="#2b455c", width=3)
        for y in range(300, 1165, 96):
            draw.line((96, y, 1824, y), fill="#2b455c", width=3)
        for i in range(3):
            points = [(x, 444 + i * 288 + 100 * sin(x * pi / (220 + i * 100) + variant))
                      for x in range(96, 1825, 2)]
            draw.line(points, fill=_PALETTE[i], width=16)
    else:
        for i, radius in enumerate((410, 270, 130)):
            bounds = (960 - radius, 732 - radius, 960 + radius, 732 + radius)
            for j in range(10):
                angle = j * 36 + 9 * variant
                draw.arc(bounds, angle, angle + 33, fill=_PALETTE[(i + j + variant) % 5], width=114)


def demo_image(ref) -> BinaryAsset:
    """Map the demo SDK's study and image identifiers to an in-memory JPEG."""
    visit, index = divmod(int(ref.request_no) - 1, len(demo._GLAUCOMA_EXAMS))
    if visit not in (0, 1) or ref.uid not in ("1", "2"):
        raise ValueError("無此合成示範頁面。")
    day = (demo._FIRST, demo._FOLLOWUP)[visit]
    label = _LABELS[demo.glaucoma_labels(ref.mrn, day)[index]]
    title = f"VF {'AB'[index - 1]}" if label == "VF" else label
    image = Image.new("RGB", (1920, 1440), "#0e2034")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1920, 216), fill="#18314a")
    draw.rectangle((0, 1248, 1920, 1440), fill="#ffd971")
    draw.text((96, 108), title, font=ImageFont.load_default(size=90 if label == "Pachometry" else 128), fill=_PALETTE[index],
              anchor="lm", stroke_width=2)
    font = ImageFont.load_default(size=84)
    draw.text((960, 108), day.isoformat(), font=font, fill="white", anchor="mm")
    draw.text((1824, 108), f"Page {ref.uid}/2", font=font, fill="white", anchor="rm")
    draw.text((960, 1344), "SYNTHETIC / NOT FOR CLINICAL USE", fill="#0e2034",
              font=font, anchor="mm", stroke_width=2)
    _pattern(draw, label, 4 * visit + 2 * index + int(ref.uid))
    stream = BytesIO()
    image.resize((960, 720), Image.Resampling.LANCZOS).save(stream, "JPEG", quality=90)
    return BinaryAsset(stream.getvalue(), "image/jpeg")
