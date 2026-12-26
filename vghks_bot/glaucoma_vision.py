"""Read printed glaucoma measurements from known report layouts, entirely locally."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from io import BytesIO

from .retina_vision import _local_read, _read_label

OCT_VERSION = "glaucoma-2"
VF_VERSION = "glaucoma-2"

RNFL_LABELS = {"RNFL": "AVERAGERNFL(UM)", "RNFL Superior": "SUPERIORRNFL(UM)",
               "RNFL Inferior": "INFERIORRNFL(UM)"}


@dataclass(frozen=True)
class _RNFLLayout:
    section: tuple
    eyes: tuple
    average: tuple
    row_step: int

    def row(self, index):
        """Printed row name, OD / OS and a tighter crop of each cell."""
        dy = self.row_step * index
        boxes = tuple((x0, y0 + dy, x1, y1 + dy) for x0, y0, x1, y1 in self.average)
        inner = tuple((x0 + 2, y0 + 2, x1 - 2, y1 - 2) for x0, y0, x1, y1 in boxes[1:])
        return boxes + inner


# ONH/GCC reports. The pitch locates the next row but does not identify it.
_RNFL = {
    (2104, 1628): _RNFLLayout(
        (1612, 280, 1740, 309), ((1799, 281, 1841, 308), (1849, 281, 1889, 308)),
        ((1630, 310, 1790, 338), (1798, 310, 1844, 337), (1846, 310, 1891, 337)), 28),
    (1596, 990): _RNFLLayout(
        (1221, 102, 1310, 123), ((1365, 102, 1393, 123), (1401, 102, 1431, 123)),
        ((1235, 123, 1355, 144), (1362, 123, 1397, 144), (1398, 123, 1433, 144)), 20),
}


@dataclass(frozen=True)
class _FieldLayout:
    eye: tuple
    headings: tuple
    rows: tuple
    cells: tuple
    fovea: tuple


# VF Fovea is the printed dB result (or Off), unrelated to the OCT Fovea
# thickness column. GPA also prints earlier results above the current exam.
_VF = {
    (1241, 1755): _FieldLayout(
        (145, 245, 194, 275), (((208, 245, 485, 275), "SINGLEFIELDANALYSIS"),),
        ((857, 1031, 1044, 1054), (857, 1053, 1178, 1075), (857, 1075, 1178, 1097)),
        ((960, 1031, 1030, 1054), (960, 1053, 1052, 1075), (960, 1075, 1049, 1097)),
        ((98, 439, 376, 465), (307, 439, 372, 465))),
    # GPA repeats two baseline examinations at the top. Read only the lower
    # current exam, with an explicit "Deviation from Baseline" section.
    (1240, 1754): _FieldLayout(
        (81, 245, 132, 275), (((142, 244, 400, 277), "GPA-SUMMARY"),
                             ((651, 1019, 873, 1049), "DEVIATIONFROMBASELINE")),
        ((68, 1367, 166, 1390), (239, 1365, 510, 1392), (239, 1388, 510, 1414)),
        ((108, 1363, 174, 1390), (326, 1366, 414, 1390), (335, 1388, 417, 1414)),
        ((63, 1387, 191, 1415), (126, 1388, 190, 1414))),
}


def _compact(text):
    text = unicodedata.normalize("NFKC", text).replace("μ", "u").replace("−", "-")
    return re.sub(r"\s+", "", text).upper()


def _read(image, boxes, reader):
    """Only the bounded cells and headings reach the shared recognizer."""
    try:
        values = reader(tuple(image.crop(box) for box in boxes))
        if len(values) != len(boxes):
            return None
        return [(_compact(text), float(score)) for text, score in values]
    except Exception:
        # A local provider may fail at import, model loading or inference.
        # Do not disclose its raw errors or allow this result to be cached.
        return None


def _metric(image, box, name, eye, value, unit, score):
    left, top, right, bottom = box
    return {"name": name, "eye": eye, "value": value, "unit": unit, "score": round(score, 4),
            "bbox": {"x0": left / image.width, "y0": top / image.height,
                     "x1": right / image.width, "y1": bottom / image.height}}


def _rnfl(image, layout, reader):
    from PIL.ImageStat import Stat

    # Other OCT pages often have black scan data or blank space here.
    average, superior, inferior = (layout.row(i) for i in range(3))
    header = Stat(image.crop(average[0]).convert("L"))
    if header.mean[0] < 150 or header.extrema[0][0] > 120:
        return "unsupported", []
    # Keep the original batch unchanged. The recognizer scales crops by batch.
    readings = _read(image, (layout.section, average[0]) + layout.eyes + average[1:], reader)
    if readings is None:
        return "unavailable", []
    section, label, first, second = readings[:4]
    if section[0] != "RNFLANALYSIS" or label[0] != RNFL_LABELS["RNFL"]:
        return "unsupported", []
    if (first[0], second[0]) != ("OD", "OS") or not all(.95 <= s <= 1 for _, s in readings[:4]):
        return "unknown", []
    sectors = _read(image, superior + inferior, reader)
    if sectors is None:
        return "unavailable", []
    metrics = []
    for name, boxes, row in (("RNFL", average, [label, *readings[4:]]),
                             ("RNFL Superior", superior, sectors[:5]),
                             ("RNFL Inferior", inferior, sectors[5:])):
        title, confidence = row[0]
        if title != RNFL_LABELS[name] or not .95 <= confidence <= 1:
            continue
        for i, (eye, eye_score) in enumerate((first, second), 1):
            text, score = row[i]
            check, other = row[i+2]
            if (not re.fullmatch(r"[1-9][0-9]{1,2}", text) or text != check
                    or not (.95 <= score <= 1 and .95 <= other <= 1)):
                continue
            metrics.append(_metric(image, boxes[i], name, eye, int(text), "µm",
                                   min(score, other, eye_score, section[1], confidence)))
    return ("ok" if metrics else "unconfirmed"), metrics


def _vf_value(name, row, cell):
    # Check the sign, decimal point, unit and exact value against a second
    # narrower crop. Significance percentages after dB are never measurements.
    if name == "Fovea":
        if row != "FOVEA:" + cell:
            return None
        if cell == "OFF":
            return "Off"
        if cell == "<0DB":
            return "<0"
        match = re.fullmatch(r"(0|[1-9][0-9]?)DB", cell)
        return int(match[1]) if match else None
    if name == "VFI":
        match = re.fullmatch(r"VFI:([0-9]{1,3})%", row)
        if match and cell == match[1] + "%" and int(match[1]) <= 100:
            return int(match[1])
        return None
    number = r"([0-9]{1,2}\.[0-9]{2})" if name == "PSD" else r"([+-]?[0-9]{1,2}\.[0-9]{2})"
    match = re.fullmatch(name + r"(?:[0-9]{2}-[0-9]C?)?:" + number + r"DB(?:P<[0-9]+(?:\.[0-9]+)?%)?", row)
    if match and cell in (match[1] + "DB", match[1] + "DBP"):
        return float(match[1])
    return None


def _vf(image, layout, reader):
    # Keep the fine gray edges of the HFA letters after PDF rasterization.
    tile = image.crop(layout.eye).convert("L").point([255 * int(v >= 140) for v in range(256)])
    eye, eye_score = _read_label(tile, (0, 0, tile.width, tile.height))
    if not eye:
        return "unknown", []
    headings, expected = zip(*layout.headings, strict=True)
    readings = _read(image, headings + layout.rows + layout.cells, reader)
    if readings is None:
        return "unavailable", []
    if any(text != target or not .95 <= score <= 1
           for (text, score), target in zip(readings[:len(headings)], expected, strict=True)):
        return "unsupported", []
    metrics = []
    title_score = min(score for _, score in readings[:len(headings)])
    for i, name in enumerate(("VFI", "MD", "PSD")):
        row, score = readings[len(headings) + i]
        cell, other = readings[len(headings) + len(layout.rows) + i]
        if not (.90 <= score <= 1 and .90 <= other <= 1):
            continue
        value = _vf_value(name, row, cell)
        if value is not None:
            metrics.append(_metric(image, layout.cells[i], name, eye, value,
                                   "%" if name == "VFI" else "dB", min(score, other, title_score, eye_score)))
    # Keep the original batch unchanged. RapidOCR scales crops to the longest
    # text in a batch, so mixing different widths can change other readings.
    fovea = _read(image, layout.fovea, reader)
    if fovea is None:
        return "unavailable", []
    (row, score), (cell, other) = fovea
    value = _vf_value("Fovea", row, cell)
    if value is not None and .95 <= score <= 1 and .95 <= other <= 1:
        metrics.append(_metric(image, layout.fovea[1], "Fovea", eye, value, "dB",
                               min(score, other, title_score, eye_score)))
    return ("ok" if metrics else "unconfirmed"), metrics


def _page(image, kind, reader):
    from PIL.Image import Resampling

    layouts = _VF if kind == "vf" else _RNFL
    extract = _vf if kind == "vf" else _rnfl
    # The two VF pages have nearly identical aspect ratios. Use the printed
    # eye at the respective position *and* the heading, never aspect alone.
    status = "unsupported"
    for (width, height), layout in layouts.items():
        if (image.width < width or image.height < height
                or abs(image.width - width * image.height / height) > 2):
            continue
        if image.size == (width, height):
            state, metrics = extract(image, layout, reader)
        else:
            with image.resize((width, height), Resampling.LANCZOS) as scaled:
                state, metrics = extract(scaled, layout, reader)
        if state in ("ok", "unavailable", "unconfirmed"):
            return state, metrics
        if state == "unknown":
            status = state
    return status, []


def analyze(data: bytes, mime: str, kind: str, *, page=1, reader=None) -> dict:
    """Return candidates only. The caller associates each result with its source page."""
    empty = {"status": "unsupported", "metrics": []}
    formats = {"image/jpeg": "JPEG", "image/jpg": "JPEG", "image/png": "PNG"}
    if kind not in ("vf", "oct") or mime not in formats or type(page) is not int or page < 1:
        return empty
    try:
        from PIL import Image, ImageOps
    except (ImportError, OSError):
        return {"status": "unavailable", "metrics": []}
    try:
        with Image.open(BytesIO(data), formats=[formats[mime]]) as source:
            if max(source.size) > 3000:
                return empty
            with ImageOps.exif_transpose(source) as image:
                status, metrics = _page(image, kind, reader or _local_read)
                return {"status": status, "metrics": metrics}
    except (OSError, ValueError, Image.DecompressionBombError):
        return empty
