"""Offline recognition of receipt images."""

import io
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, Iterable, List, Optional, Tuple

from PIL import Image, ImageFilter, ImageOps, ImageStat

_MAX_PIXELS = 32_000_000
OCR_ERRORS = (
    OSError,
    RuntimeError,
    subprocess.TimeoutExpired,
    Image.DecompressionBombError,
)


@dataclass(frozen=True)
class OCRResult:
    """Text and recognition metadata for one image."""

    text: str = ""
    confidence: float = 0.0
    rotation: int = 0
    error: Optional[str] = None


def _read_image(path: Path) -> Image.Image:
    with Image.open(path) as img:
        if img.width * img.height > _MAX_PIXELS and img.format == "JPEG":
            # Ask the JPEG decoder for a smaller raster before loading pixels.
            img.draft("L", (max(1, img.width // 2), max(1, img.height // 2)))
        if img.width * img.height > _MAX_PIXELS:
            raise ValueError("Image exceeds decoded pixel limit")
        return ImageOps.exif_transpose(img).convert("L")


def _load(path: Path) -> Image.Image:
    if path.suffix.lower() not in {".heic", ".heif"}:
        return _read_image(path)
    converter = shutil.which("sips")
    if not converter:
        raise ValueError("HEIC needs macOS sips or prior conversion to PNG")
    with TemporaryDirectory() as tmp:
        dest = Path(tmp) / "converted.png"
        command = [
            converter,
            "-s",
            "format",
            "png",
            str(path.resolve()),
            "--out",
            str(dest),
        ]
        run = subprocess.run(command, capture_output=True, timeout=10, check=False)
        if run.returncode:
            raise ValueError("Cannot convert HEIC image")
        return _read_image(dest)


def _parse_tsv(tsv: str, rotation: int) -> OCRResult:
    lines: Dict[Tuple[str, ...], List[str]] = {}
    scores = []
    for row in tsv.splitlines():
        cells = row.split("\t", 11)
        if len(cells) == 12 and cells[0] == "5" and cells[-1].strip():
            lines.setdefault(tuple(cells[1:5]), []).append(cells[-1].strip())
            scores.append(max(0.0, min(100.0, float(cells[10]))))
    text = "\n".join(" ".join(words) for words in lines.values())
    return OCRResult(text, sum(scores) / (100 * max(1, len(scores))), rotation)


def _upright(result: OCRResult) -> bool:
    """Use several independent receipt labels as evidence of orientation."""
    if result.confidence >= 0.85 and len(result.text) >= 12:
        return True
    labels = re.findall(
        r"\b(?:total|cash|receipt|subtotal|tax|vat|gst|amount|change|payment|"
        r"qty|invoice|price)\b|合[計计]|[总總][計计]|付款|找零",
        result.text.lower(),
    )
    if len(set(labels)) >= 3:
        return True
    return result.confidence >= 0.65 and bool(
        re.search(
            r"(?i)(?:total|amount due|合[計计]|[总總][計计]).*\d+[.,]\d{2}", result.text
        )
    )


def _vision(engine: str, pixels: bytes, language: str, angle: int) -> OCRResult:
    run = subprocess.run(
        [engine, language], input=pixels, capture_output=True, timeout=90, check=False
    )
    if run.returncode:
        raise RuntimeError("Apple Vision failed. Check image and languages")
    try:
        data = json.loads(run.stdout)
        text, confidence = data["text"], data["confidence"]
        if (
            not isinstance(text, str)
            or type(confidence) not in (int, float)
            or not 0 <= confidence <= 1
        ):
            raise ValueError("Invalid OCR fields")
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError("Invalid Apple Vision output") from error
    return OCRResult(text, confidence, angle)


class OCRProcessor:
    """Recognize images locally using Tesseract or the optional macOS helper."""

    def __init__(self, language: str = "eng", *, backend: str = "tesseract") -> None:
        """Choose language codes such as eng or chi_tra+eng."""
        if not re.fullmatch(r"[A-Za-z_]+(?:\+[A-Za-z_]+)*", language):
            raise ValueError("Expected Tesseract language codes")
        if backend not in {"tesseract", "vision"}:
            raise ValueError("Unknown local OCR backend")
        self.language = language
        self.backend = backend

    @staticmethod
    def preprocess_image(image: Image.Image) -> Image.Image:
        """Normalize contrast without erasing small type or decimal points."""
        if min(image.size) < 32 or image.width * image.height > _MAX_PIXELS:
            raise ValueError("Image size outside OCR limits")
        grey = image.convert("L")
        grey.thumbnail((3200, 3200))
        if ImageStat.Stat(grey).stddev[0] < 1:
            raise ValueError("Image has insufficient contrast")
        return ImageOps.autocontrast(grey)

    def _recognize_angle(
        self, engine: str, image: Image.Image, angle: int, mode: str
    ) -> OCRResult:
        buffer = io.BytesIO()
        image.rotate(angle, expand=True).save(buffer, "PNG")
        if self.backend == "vision":
            return _vision(engine, buffer.getvalue(), self.language, angle)
        command = [engine, "stdin", "stdout", "-l", self.language, "--psm", mode, "tsv"]
        run = subprocess.run(
            command,
            input=buffer.getvalue(),
            capture_output=True,
            timeout=15,
            check=False,
        )
        if run.returncode:
            raise RuntimeError("Tesseract failed. Check installed language packs")
        return _parse_tsv(run.stdout.decode("utf-8"), angle)

    def recognize(self, image: Image.Image) -> OCRResult:
        """Read an in-memory image, retrying rotations and sparse text as needed."""
        grey = self.preprocess_image(image)
        program = "expense-vision-ocr" if self.backend == "vision" else "tesseract"
        engine = shutil.which(program)
        if not engine:
            name = "Tesseract" if program == "tesseract" else program
            raise RuntimeError(f"{name} is not installed")
        best = OCRResult()
        for angle in (0, 90, 270, 180):
            result = self._recognize_angle(engine, grey, angle, "6")
            if _upright(result):
                return result
            if result.confidence > best.confidence:
                best = result
        if best.confidence < 0.6:
            denoised = grey.filter(ImageFilter.MedianFilter(size=3))
            for candidate, mode in ((grey, "11"), (denoised, "6")):
                if self.backend == "vision" and mode == "11":
                    continue
                retry = self._recognize_angle(engine, candidate, best.rotation, mode)
                if (
                    retry.confidence > best.confidence
                    and len(retry.text) >= len(best.text) / 2
                ):
                    best = retry
        if not best.text:
            raise ValueError("No usable text found")
        return best

    def extract_text(self, path: Path) -> OCRResult:
        """Open a file after correcting EXIF orientation."""
        return self.recognize(_load(path))

    def process_batch(self, paths: Iterable[Path]) -> List[OCRResult]:
        """Keep one result per image in order, including failures."""
        results = []
        for path in paths:
            try:
                results.append(self.extract_text(path))
            except (ValueError, *OCR_ERRORS) as error:
                results.append(OCRResult(error=type(error).__name__))
        return results
