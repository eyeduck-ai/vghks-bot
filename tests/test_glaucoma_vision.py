"""Synthetic reports and local-reader output only."""
import unittest
from io import BytesIO
from unittest.mock import Mock

from test_retina_vision import _label

from vghks_bot.glaucoma_vision import analyze

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


def _report(size, eye="OD", *, scale=1, fmt="PNG"):
    image = Image.new("L", size, 255)
    pos = {(1241, 1755): (151, 251), (1240, 1754): (87, 251)}.get(size)
    if pos and eye:
        _label(image, pos, eye, .9)
    header = {(2104, 1628): (1639, 316), (1596, 990): (1240, 127)}.get(size)
    if header:
        ImageDraw.Draw(image).text(header, "Average RNFL", fill=0)
    if scale != 1:
        image = image.resize(tuple(round(n * scale) for n in size))
    stream = BytesIO()
    image.save(stream, fmt, quality=98)
    return stream.getvalue()


def _reader(*texts, fovea=("", ""), sectors=("",) * 10):
    def read(tiles):
        values = {2: fovea, 10: sectors}.get(len(tiles), texts)
        return [(t, .99) if isinstance(t, str) else t for t in values]

    return Mock(side_effect=read)


_RNFL = ("RNFL Analysis", "Average RNFL (µm)", "OD", "OS", "102", "69", "102", "69")
_SECTORS = ("Superior RNFL (µm)", "128", "89", "128", "89",
            "Inferior RNFL (µm)", "76", "49", "76", "49")
_MEASUREMENTS = ("VFI: 89%", "MD24-2: −6.07 dB P < 1%", "PSD24-2: 4.35 dB P < 0.5%",
                 "89%", "-6.07 dB", "4.35 dB P")
_SINGLE = ("Single Field Analysis", *_MEASUREMENTS)
_GPA = ("GPA - Summary", "Deviation from Baseline", *_MEASUREMENTS)


@unittest.skipIf(Image is None, "Optional image reader not installed")
class GlaucomaVisionTests(unittest.TestCase):
    def test_average_rnfl_reads_two_labelled_cells_and_no_other_rows(self):
        for size in ((2104, 1628), (1596, 990)):
            with self.subTest(size=size):
                reader = _reader(*_RNFL)
                result = analyze(_report(size, fmt="JPEG"), "image/jpeg", "oct", reader=reader)
                self.assertEqual(result["status"], "ok")
                right, left = result["metrics"]
                self.assertEqual([(m["name"], m["value"], m["eye"], m["unit"]) for m in (right, left)],
                                 [("RNFL", 102, "OD", "µm"), ("RNFL", 69, "OS", "µm")])
                self.assertLess(right["bbox"]["x1"], left["bbox"]["x0"])
                self.assertTrue(all(0 < n < 1 for m in (right, left) for n in m["bbox"].values()))
                self.assertEqual([len(call.args[0]) for call in reader.call_args_list], [8, 10])
                self.assertTrue(all(tile.width < 200 for call in reader.call_args_list for tile in call.args[0]))

    def test_rnfl_sectors_keep_their_own_eye_row_and_coordinates(self):
        for size, pitch in (((2104, 1628), 28), ((1596, 990), 20)):
            with self.subTest(size=size):
                result = analyze(_report(size), "image/png", "oct", reader=_reader(*_RNFL, sectors=_SECTORS))
                self.assertEqual(result["status"], "ok")
                rows = result["metrics"]
                self.assertEqual([(m["name"], m["eye"], m["value"]) for m in rows], [
                    ("RNFL", "OD", 102), ("RNFL", "OS", 69),
                    ("RNFL Superior", "OD", 128), ("RNFL Superior", "OS", 89),
                    ("RNFL Inferior", "OD", 76), ("RNFL Inferior", "OS", 49)])
                for i, m in enumerate(rows):
                    self.assertEqual(m["unit"], "µm")
                    anchor = rows[i % 2]["bbox"]
                    self.assertEqual(m["bbox"]["x0"], anchor["x0"])
                    self.assertAlmostEqual(m["bbox"]["y0"], anchor["y0"] + (i // 2) * pitch / size[1])

    def test_rnfl_sectors_require_their_labels_and_matching_high_confidence_cells(self):
        data = _report((1596, 990))
        for position, bad, remaining in (
                (0, _SECTORS[5], [76, 49]), (0, "Superior GCC (µm)", [76, 49]),
                (5, "Inferior RNFL (mm)", [128, 89]), (5, (_SECTORS[5], .94), [128, 89]),
                (1, "129", [89, 76, 49]), (4, ("89", .93), [128, 76, 49]),
                (7, ("49", float("nan")), [128, 89, 76]), (8, "7.6", [128, 89, 49])):
            with self.subTest(position=position, bad=bad):
                sectors = list(_SECTORS)
                sectors[position] = bad
                result = analyze(data, "image/png", "oct", reader=_reader(*_RNFL, sectors=sectors))
                self.assertEqual([m["value"] for m in result["metrics"]], [102, 69, *remaining])
        self.assertEqual(analyze(data, "image/png", "oct", reader=_reader(*_RNFL, sectors=())),
                         {"status": "unavailable", "metrics": []})

    def test_non_average_or_ambiguous_eye_never_assigns_rnfl(self):
        data = _report((2104, 1628))
        for index, bad in ((0, "GCC Analysis"), (1, "Superior RNFL (µm)"), (1, "Average RNFL (mm)"),
                           (2, "OS"), (3, ("OS", .7)), (3, "OU")):
            texts = list(_RNFL)
            texts[index] = bad
            with self.subTest(index=index, bad=bad):
                self.assertEqual(analyze(data, "image/png", "oct", reader=_reader(*texts, sectors=_SECTORS))["metrics"], [])

    def test_unreliable_cell_is_skipped_without_losing_the_other_eye(self):
        data = _report((1596, 990))
        for bad in ("128", "69.1", ("69", .87), ("69", float("nan")), "6O"):
            result = analyze(data, "image/png", "oct", reader=_reader(*_RNFL[:-1], bad))
            self.assertEqual([m["eye"] for m in result["metrics"]], ["OD"])

    def test_visual_field_sign_unit_and_source_on_both_layouts(self):
        for size, eye, texts in (((1241, 1755), "OD", _SINGLE), ((1240, 1754), "OS", _GPA)):
            with self.subTest(size=size):
                reader = _reader(*texts)
                result = analyze(_report(size, eye), "image/png", "vf", page=3, reader=reader)
                self.assertEqual(result["status"], "ok")
                self.assertEqual({m["name"]: (m["value"], m["unit"], m["eye"]) for m in result["metrics"]},
                                 {"VFI": (89, "%", eye), "MD": (-6.07, "dB", eye), "PSD": (4.35, "dB", eye)})
                for metric in result["metrics"]:
                    self.assertGreater(metric["bbox"]["y0"], .75 if texts == _GPA else .55)
                self.assertTrue(all(tile.height <= 40 for call in reader.call_args_list for tile in call.args[0]))

    def test_visual_field_fovea_is_a_printed_integer_off_or_less_than_zero(self):
        for size, eye, texts in (((1241, 1755), "OD", _SINGLE), ((1240, 1754), "OS", _GPA)):
            for cell, expected in (("32 dB", 32), ("0 dB", 0), ("99 dB", 99), ("Off", "Off"), ("< 0 dB", "<0")):
                with self.subTest(size=size, cell=cell):
                    reader = _reader(*texts, fovea=("Fovea: " + cell, cell))
                    result = analyze(_report(size, eye), "image/png", "vf", reader=reader)
                    self.assertEqual(len(result["metrics"]), 4)
                    item = result["metrics"][-1]
                    self.assertEqual((item["name"], item["eye"], item["unit"], item["value"]),
                                     ("Fovea", eye, "dB", expected))
                    self.assertIs(type(item["value"]), type(expected))
                    self.assertEqual(item["bbox"]["y0"], 1388 / 1754 if texts == _GPA else 439 / 1755)
                    self.assertEqual(reader.call_count, 2)

    def test_fovea_absence_ambiguity_or_wrong_unit_preserves_other_metrics(self):
        data = _report((1241, 1755))
        for row, cell in (("Fovea: Off", "0 dB"), ("Fovea: <0 dB", "0 dB"), ("Fovea: 0 dB", "<0 dB"),
                          ("Fovea: 0ff", "0ff"), ("Fovea: —", "—"), ("Fovea: <1 dB", "<1 dB"),
                          ("Fovea: -2 dB", "-2 dB"), ("Fovea: 29.5 dB", "29.5 dB"), ("Fovea: 34", "34"),
                          ("Fovea: 100 dB", "100 dB"), ("Fovea: 290 µm", "290 µm"), ("MD: 28 dB", "28 dB"),
                          (("Fovea: Off", .92), "Off"), ("Fovea: 28 dB", ("28 dB", .92))):
            with self.subTest(row=row, cell=cell):
                result = analyze(data, "image/png", "vf", reader=_reader(*_SINGLE, fovea=(row, cell)))
                self.assertEqual([m["name"] for m in result["metrics"]], ["VFI", "MD", "PSD"])

    def test_oct_never_uses_the_field_fovea_reader(self):
        reader = _reader(*_RNFL, fovea=("Fovea: 28 dB", "28 dB"))
        result = analyze(_report((2104, 1628)), "image/png", "oct", reader=reader)
        self.assertEqual([m["name"] for m in result["metrics"]], ["RNFL", "RNFL"])
        self.assertEqual([len(call.args[0]) for call in reader.call_args_list], [8, 10])

    def test_visual_field_requires_matching_values_sign_and_units(self):
        image = _report((1241, 1755))
        for index, bad, skipped in ((1, "VFI: 101%", "VFI"), (1, "VFI: 89", "VFI"), (4, "92%", "VFI"),
                                    (2, "MD24-2: 6.07 dB P < 1%", "MD"), (5, "6.07 dB", "MD"),
                                    (2, "MD24-2: -6.07 %", "MD"), (3, "PSD24-2: -4.35 dB", "PSD"),
                                    (3, "PSD24-2: 4.35 dB 8.22 dB", "PSD"), (6, ("4.35 dB", .74), "PSD")):
            with self.subTest(index=index, bad=bad):
                texts = list(_SINGLE)
                texts[index] = bad
                result = analyze(image, "image/png", "vf", reader=_reader(*texts))
                self.assertEqual({m["name"] for m in result["metrics"]}, {"VFI", "MD", "PSD"} - {skipped})

    def test_gpa_requires_current_exam_heading_and_known_eye(self):
        absent = analyze(_report((1240, 1754), None), "image/png", "vf", reader=_reader(*_GPA))
        self.assertEqual(absent, {"status": "unknown", "metrics": []})
        for wrong in (("GPA", _GPA[1]), (_GPA[0], "Baseline")):
            result = analyze(_report((1240, 1754)), "image/png", "vf", reader=_reader(*wrong, *_MEASUREMENTS))
            self.assertEqual(result, {"status": "unsupported", "metrics": []})

    def test_enlarged_layout_keeps_relative_coordinates_and_selects_by_heading(self):
        for size, texts, kind in (((1240, 1754), _GPA, "vf"), ((1241, 1755), _SINGLE, "vf"),
                                  ((1596, 990), _RNFL, "oct"), ((2104, 1628), _RNFL, "oct")):
            with self.subTest(size=size):
                fovea = ("Fovea: Off", "OFF")
                small = analyze(_report(size), "image/png", kind, reader=_reader(*texts, fovea=fovea, sectors=_SECTORS))
                large = analyze(_report(size, scale=1.2), "image/png", kind,
                                reader=_reader(*texts, fovea=fovea, sectors=_SECTORS))
                self.assertEqual(large["status"], "ok")
                self.assertEqual([m["bbox"] for m in small["metrics"]], [m["bbox"] for m in large["metrics"]])

    def test_unrelated_reports_and_invalid_media_do_not_start_ocr(self):
        reader = _reader(*_SINGLE)
        image = _report((1241, 1755))
        for data, mime, kind in ((image, "image/jpeg", "vf"), (image, "image/png", "other"),
                                 (image, "image/png", "oct"), (b"%PDF", "application/pdf", "vf"),
                                 (b"invalid", "image/png", "vf"), (_report((1550, 1800)), "image/png", "vf")):
            self.assertEqual(analyze(data, mime, kind, reader=reader), {"status": "unsupported", "metrics": []})
        reader.assert_not_called()

    def test_provider_failure_is_retryable_and_does_not_expose_error_text(self):
        image = _report((1241, 1755))
        for reader in (Mock(side_effect=RuntimeError("private")), _reader("incomplete")):
            self.assertEqual(analyze(image, "image/png", "vf", reader=reader), {"status": "unavailable", "metrics": []})
