"""Only synthetic lettering and fabricated OCR output. No clinical fixtures."""
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

from vghks_bot.retina_vision import _MACULA, _TABLES, SECTORS, _measure, _sector_boxes, analyze

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


def _label(image, xy, eye, scale=1):
    tile = Image.new("L", (40, 20), 255)
    pen = ImageDraw.Draw(tile)
    pen.ellipse((0, 0, 17, 19), outline=0, width=3)
    if eye == "OD":
        pen.rounded_rectangle((22, 0, 38, 19), radius=7, outline=0, width=3)
        pen.rectangle((22, 0, 24, 19), fill=0)
        pen.rectangle((22, 0, 30, 2), fill=0)
        pen.rectangle((22, 17, 30, 19), fill=0)
    else:
        pen.arc((22, 0, 38, 10), 70, 360, fill=0, width=3)
        pen.arc((22, 8, 38, 19), -110, 180, fill=0, width=3)
    image.paste(tile.resize((int(40 * scale), int(20 * scale))), xy)


def _image(eye="OD", *, table=True):
    if eye == "OU":
        image = Image.new("L", (2104, 1628), 255)
        _label(image, (130, 190), "OD", 1.2)
        _label(image, (110, 800), "OS", 1.2)
    else:
        image = Image.new("L", (1596, 990), 255)
        if eye:
            _label(image, (1544, 12), eye)
        if table:
            ImageDraw.Draw(image).text((1267, 82), "Fovea", fill=0)
    stream = BytesIO()
    image.save(stream, "JPEG", quality=95)
    return stream.getvalue()


@unittest.skipIf(Image is None, "Optional image reader not installed")
class RetinaVisionTests(unittest.TestCase):
    def test_sector_orientation_and_isolated_low_or_conflicting_cells(self):
        for size, layout in _MACULA.items():
            image = Image.new("L", size, 255)
            ImageDraw.Draw(image).text((layout.rings[0][0]+2, layout.rings[0][1]+2), "Para", fill=0)
            x, y, *_ = _TABLES[size][0]
            ImageDraw.Draw(image).text((x+2, y+2), "Fovea", fill=0)
            for eye in ("OD", "OS"):
                with self.subTest(size=size, eye=eye):
                    fields = list(_sector_boxes(layout, eye))
                    self.assertEqual(fields[0][2][0] < fields[2][2][0], eye == "OD")
                    self.assertEqual(fields[4][2][0] < fields[6][2][0], eye == "OD")
                    self.assertLess(fields[5][2][1], fields[1][2][1])
                    self.assertLess(fields[3][2][1], fields[7][2][1])
                    # Invalid centre, one conflicting value, an unconfirmed row and
                    # one low-confidence direction must not discard other regions.
                    labels = [("Tempo", .99), ("Superior", .99), ("Nasal", .99), ("Inferior", .99)]*4
                    labels[5] = ("Inferior", .99)
                    values = [(str(300+i), .99) for i in range(8)]*4
                    values[8] = ("301", .99)
                    values[2] = values[18] = ("302", .93)
                    values[23] = ("999", .99)
                    reader = Mock(side_effect=[
                        [("Fovea", .99), ("Thick (µm)", .99), ("222", .99), ("444", .99)],
                        [("Parafovea", .99), ("Perifovea", .99)], labels, values])
                    metrics, status = _measure(image, eye, reader)
                    self.assertEqual(status, "ok")
                    self.assertEqual([(m["name"], m["eye"], m["value"]) for m in metrics],
                                     [(SECTORS[i], eye, 300+i) for i in (1, 3, 4, 6)])
                    self.assertEqual(metrics[0]["bbox"]["y0"], fields[1][1][1]/image.height)
                    self.assertTrue(all(crop.width < 200 and crop.height < 60
                                        for call in reader.call_args_list for crop in call.args[0]))

    def test_sector_reader_unavailable_does_not_erase_centre(self):
        image = Image.new("L", (1596, 990), 255)
        for y in (82, 102):
            ImageDraw.Draw(image).text((1267, y), "Test", fill=0)
        header = [("Fovea", .99), ("Thick (µm)", .99), ("280", .99), ("280", .99)]
        reader = Mock(side_effect=[header, RuntimeError("private")])
        readings, status = _measure(image, "OD", reader)
        self.assertEqual((status, [v["name"] for v in readings]), ("unavailable", ["CST"]))

    def test_printed_labels_and_distinct_regions_without_ocr(self):
        reader = Mock()
        for eye in ("OD", "OS", "OU"):
            with self.subTest(eye=eye):
                result = analyze(_image(eye), "image/jpeg", reader=reader)
                self.assertEqual(result["eye"], eye)
                self.assertGreaterEqual(result["score"], .94)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["metrics"], [])
        reader.assert_not_called()

    def test_corrupt_wrong_format_and_ambiguous_labels_do_not_guess(self):
        for content, mime, status in (
            (b"invalid", "image/jpeg", "invalid"),
            (_image(), "image/png", "invalid"),
            (b"%PDF", "application/pdf", "unsupported"),
            (_image(""), "image/jpeg", "unknown"),
        ):
            with self.subTest(status=status):
                result = analyze(content, mime, ocr=True)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["eye"], "")
                self.assertEqual(result["metrics"], [])

    def test_lite_detects_eye_but_never_attempts_thickness_ocr(self):
        reader = Mock()
        with patch("vghks_bot.biometry.biometry_variant", return_value="lite"):
            result = analyze(_image("OS"), "image/jpeg", ocr=True, reader=reader)
        self.assertEqual(result["eye"], "OS")
        self.assertEqual(result["metrics_status"], "not_requested")
        self.assertEqual(result["metrics"], [])
        reader.assert_not_called()

    def test_recognizer_only_receives_four_cropped_fields(self):
        readings = [("Fovea", .99), ("Thick (µm)", .96), ("263", .97), ("263", .98)]
        reader = Mock(return_value=readings)
        result = analyze(_image("OS"), "image/jpeg", ocr=True, reader=reader)
        self.assertEqual(result["metrics_status"], "ok")
        self.assertEqual(len(result["metrics"]), 1)
        metric = result["metrics"][0]
        self.assertEqual((metric["name"], metric["value"], metric["unit"], metric["eye"]),
                         ("CST", 263, "µm", "OS"))
        self.assertEqual(metric["score"], .96)
        self.assertEqual(metric["bbox"], {"x0": 1377 / 1596, "y0": 80 / 990,
                                          "x1": 1415 / 1596, "y1": 100 / 990})
        self.assertEqual([tile.size for tile in reader.call_args.args[0]],
                         [(50, 20), (82, 21), (38, 20), (40, 26)])

    def test_weak_read_or_disagreement_never_produces_a_number(self):
        data = _image()
        for index, bad in enumerate([("ParaFovea", 1), ("Vol (mm³)", 1), ("263", .92), ("268", 1)]):
            with self.subTest(field=index):
                readings = [("Fovea", .99), ("Thick (µm)", .99), ("263", .99), ("263", .99)]
                readings[index] = bad
                result = analyze(data, "image/jpeg", ocr=True, reader=Mock(return_value=readings))
                self.assertEqual(result["metrics"], [])
                self.assertEqual(result["metrics_status"], "unconfirmed")

    def test_optional_ocr_failure_preserves_eye_and_filters_errors(self):
        reader = Mock(side_effect=RuntimeError("private path"))
        for data in (_image(table=False), _image("OU"), _image("")):
            analyze(data, "image/jpeg", ocr=True, reader=reader)
        reader.assert_not_called()
        result = analyze(_image(), "image/jpeg", ocr=True, reader=reader)
        self.assertEqual(result["metrics_status"], "unavailable")
        self.assertEqual(result["eye"], "OD")
        self.assertNotIn("private path", str(result))

    def test_features_only_with_injected_model_and_no_arbitrary_metadata(self):
        data = _image("OS")
        plain = analyze(data, "image/jpeg")
        self.assertEqual(plain["features"], [])
        self.assertEqual(plain["features_status"], "not_configured")
        model = Mock(model="synthetic", version="0.1", return_value=[
            {"name": "IRF", "score": .78, "debug": "omit"},
            {"name": "SRF", "score": .19},
        ])
        result = analyze(data, "image/jpeg", feature_model=model)
        model.assert_called_once_with(data, "image/jpeg", "OS")
        self.assertEqual(result["features_status"], "ok")
        self.assertEqual(result["features"], [
            {"name": "IRF", "score": .78, "model": "synthetic", "version": "0.1", "eye": "OS"},
            {"name": "SRF", "score": .19, "model": "synthetic", "version": "0.1", "eye": "OS"},
        ])

    def test_failed_or_unusable_feature_scores_are_not_negative_findings(self):
        data = _image()
        model = Mock(model="synthetic", version="0.1", return_value=[])
        result = analyze(data, "image/jpeg", feature_model=model)
        self.assertEqual(result["features_status"], "not_applicable")
        for bad in ({"name": "SRF", "score": float("nan")}, {"name": "SRF", "score": 1.1},
                    {"name": "SRF", "score": .2, "eye": "OS"}, {"name": "other", "score": .3}):
            model.return_value = [{"name": "IRF", "score": .6}, bad]
            result = analyze(data, "image/jpeg", feature_model=model)
            self.assertEqual(result["features"], [])
            self.assertEqual(result["features_status"], "unavailable")
            self.assertEqual(result["eye"], "OD")
