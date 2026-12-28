"""Exercise the actual OCR backend with generated images only."""

import shutil
import subprocess
from difflib import SequenceMatcher

import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from src.core.ocr_processor import OCRProcessor, OCRResult

LINES = ["EXAMPLE CAFE", "2026-12-18", "COFFEE 19.90", "TOTAL HKD 19.90"]
requires_engine = pytest.mark.skipif(
    not shutil.which("tesseract"), reason="requires local Tesseract with eng"
)


def ticket(lines=LINES, dark=False):
    paper = Image.new(
        "RGB", (850, 100 + len(lines) * 74), "#555555" if dark else "white"
    )
    draw = ImageDraw.Draw(paper)
    font = ImageFont.load_default(size=46)
    for idx, line in enumerate(lines):
        draw.text(
            (50, 40 + idx * 74), line, fill="#333333" if dark else "black", font=font
        )
    return paper


@requires_engine
@pytest.mark.parametrize(
    "ext,angle", [("png", 0), ("jpg", 90), ("png", 180), ("png", 270)]
)
def test_jpeg_png_and_rotations(tmp_path, ext, angle):
    path = tmp_path / f"ticket.{ext}"
    ticket().rotate(angle, expand=True).save(path)
    result = OCRProcessor().extract_text(path)
    assert "19.90" in result.text
    assert SequenceMatcher(None, "\n".join(LINES), result.text).ratio() > 0.85
    assert result.rotation == (360 - angle) % 360
    assert 0.5 < result.confidence <= 1.0
    assert result.error is None


@requires_engine
def test_low_contrast_and_exif(tmp_path):
    path = tmp_path / "photo.jpg"
    exif = Image.Exif()
    exif[274] = 6
    ticket(dark=True).rotate(90, expand=True).filter(
        ImageFilter.GaussianBlur(0.6)
    ).save(path, exif=exif)
    result = OCRProcessor().extract_text(path)
    assert "TOTAL" in result.text and "19.90" in result.text
    assert result.rotation == 0


@requires_engine
@pytest.mark.skipif(not shutil.which("sips"), reason="macOS HEIC conversion")
def test_heic_conversion(tmp_path):
    src, path = tmp_path / "ticket.png", tmp_path / "ticket.heic"
    ticket().save(src)
    subprocess.run(
        ["sips", "-s", "format", "heic", str(src), "--out", str(path)],
        check=True,
        capture_output=True,
    )
    assert "19.90" in OCRProcessor().extract_text(path).text
    assert set(tmp_path.iterdir()) == {src, path}


@requires_engine
def test_batch_keeps_good_results_and_explains_bad_inputs(tmp_path):
    valid, blank = tmp_path / "good.png", tmp_path / "blank.png"
    corrupt = tmp_path / "bad.jpg"
    ticket().save(valid)
    Image.new("RGB", (400, 400), "white").save(blank)
    corrupt.write_bytes(b"not an image")
    results = OCRProcessor().process_batch(
        [corrupt, valid, blank, tmp_path / "missing"]
    )
    assert len(results) == 4
    assert results[0].error and results[2].error and results[3].error
    assert "TOTAL" in results[1].text
    assert results[0].confidence == 0 and not results[0].text


def test_missing_engine_returns_a_clear_error(tmp_path, monkeypatch):
    img = tmp_path / "receipt.png"
    ticket().save(img)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="Tesseract"):
        OCRProcessor().extract_text(img)


def test_small_images_have_no_usable_text():
    with pytest.raises(ValueError):
        OCRProcessor().recognize(Image.new("L", (12, 8)))


def test_preprocessing_preserves_thin_print_and_decimal_points():
    paper = Image.new("L", (180, 140), "white")
    draw = ImageDraw.Draw(paper)
    draw.line([(32, 64), (100, 64)], fill="black")
    draw.point((104, 68), fill="black")
    prepared = OCRProcessor.preprocess_image(paper)
    assert prepared.getpixel((66, 64)) < 50
    assert prepared.getpixel((104, 68)) < 50


def test_large_jpeg_uses_reduced_resolution_before_full_decode(tmp_path, monkeypatch):
    from src.core import ocr_processor

    image = tmp_path / "scan.jpg"
    ticket().resize((1800, 900)).save(image)
    monkeypatch.setattr(ocr_processor, "_MAX_PIXELS", 500_000)
    scaled = ocr_processor._read_image(image)
    assert scaled.mode == "L"
    assert scaled.size == (900, 450)
    large_png = tmp_path / "opaque.png"
    ticket().resize((1800, 900)).save(large_png)
    with pytest.raises(ValueError, match="pixel"):
        ocr_processor._read_image(large_png)


def test_recognizable_receipt_needs_no_quarter_turn_retries(monkeypatch):
    seen = []
    scanned = "STORE\n2026-12-18\nSUBTOTAL 12.00\nGST 0.60\nCASH 20.00\nCHANGE 7.40"

    def read(_engine, _image, rotation, mode):
        seen.append((rotation, mode))
        return OCRResult(scanned, 0.58, rotation)

    processor = OCRProcessor()
    monkeypatch.setattr(shutil, "which", lambda _: "tesseract")
    monkeypatch.setattr(processor, "_recognize_angle", read)
    assert processor.recognize(ticket()).text == scanned
    assert seen == [(0, "6")]


def test_unreadable_scan_retries_noise_removal(monkeypatch):
    seen = []

    def read(_engine, _image, rotation, mode):
        seen.append((rotation, mode))
        if len(seen) == 6:
            return OCRResult("STORE\nTOTAL 4.00", 0.9, rotation)
        return OCRResult("?", 0.1, rotation)

    processor = OCRProcessor()
    monkeypatch.setattr(shutil, "which", lambda _: "tesseract")
    monkeypatch.setattr(processor, "_recognize_angle", read)
    assert processor.recognize(ticket()).confidence == 0.9
    assert (0, "11") in seen and (270, "6") in seen


def test_vision_requires_an_explicitly_installed_local_helper(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="backend"):
        OCRProcessor(backend="unknown")
    with pytest.raises(RuntimeError, match="expense-vision-ocr"):
        OCRProcessor(backend="vision").recognize(ticket())


def test_vision_passes_only_pixels_and_language_codes(monkeypatch):
    def local(command, *, input, **kwargs):
        assert input.startswith(b"\x89PNG")
        assert command == ["/bin/example", "chi_tra+eng"]
        assert kwargs["timeout"] > 0 and kwargs.get("shell") is not True
        return subprocess.CompletedProcess(
            command,
            0,
            b'{"text":"Example Cafe\\nTOTAL HKD 19.90","confidence":0.94}',
        )

    monkeypatch.setattr(shutil, "which", lambda _: "/bin/example")
    monkeypatch.setattr(subprocess, "run", local)
    result = OCRProcessor("chi_tra+eng", backend="vision").recognize(ticket())
    assert result.text.endswith("19.90") and result.confidence == 0.94


@pytest.mark.parametrize(
    "response",
    [b"invalid", b"{}", b'{"confidence":1.5,"text":"Total 3.50"}', b"null"],
)
def test_vision_rejects_malformed_results(monkeypatch, response):
    monkeypatch.setattr(shutil, "which", lambda _: "/bin/example")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, response),
    )
    with pytest.raises(RuntimeError, match="Vision"):
        OCRProcessor(backend="vision").recognize(ticket())


@pytest.mark.skipif(
    not shutil.which("expense-vision-ocr"), reason="requires optional macOS helper"
)
@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_native_vision_ocr_on_generated_receipt(angle):
    image = ticket().rotate(angle, expand=True)
    result = OCRProcessor(backend="vision").recognize(image)
    assert result.text.splitlines()[0] == LINES[0]
    assert result.text.splitlines()[1] == LINES[1]
    assert result.text.splitlines()[-1] == LINES[-1]
    assert "19.90" in result.text
    assert 0.0 < result.confidence <= 1.0
