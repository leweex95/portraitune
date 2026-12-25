"""Conservative deterministic photo adjustments and private contact sheets."""

import hashlib
import io
import math
import secrets
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageEnhance, ImageFont, UnidentifiedImageError

from .images import (
    CredentialPreservationError,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    ImageValidationError,
    inspect_image,
    has_content_credentials,
)


@dataclass(frozen=True)
class ContactSheet:
    image: bytes
    labels: dict[str, str]
    sha256: str
    left_candidate: dict[str, bool] = field(default_factory=dict)


def apply_adjustments(
    source: bytes, adjustments: dict[str, float], variant_offset: float = 0.0
) -> tuple[bytes, str, str]:
    image_format, media_type, _ = inspect_image(source)
    if has_content_credentials(source):
        raise CredentialPreservationError(
            "deterministic processing cannot preserve embedded content credentials"
        )
    if not adjustments:
        raise ValueError("deterministic edit requires at least one adjustment")
    if set(adjustments) - {"brightness", "contrast", "color"}:
        raise ValueError("unsupported deterministic adjustment")
    try:
        with Image.open(io.BytesIO(source)) as opened:
            image = opened.convert("RGB")
    except (UnidentifiedImageError, OSError):
        raise ImageValidationError("image could not be decoded for local processing") from None
    operations = (
        ("brightness", ImageEnhance.Brightness),
        ("contrast", ImageEnhance.Contrast),
        ("color", ImageEnhance.Color),
    )
    for key, enhancer in operations:
        if key in adjustments:
            factor = min(1.2, max(0.8, adjustments[key] + variant_offset))
            image = enhancer(image).enhance(factor)
    output = io.BytesIO()
    options = {"JPEG": {"quality": 95, "optimize": False},
               "PNG": {"optimize": False},
               "WEBP": {"quality": 95, "method": 4}}
    image.save(output, format=image_format, **options[image_format])
    result = output.getvalue()
    if len(result) > MAX_IMAGE_BYTES or image.width * image.height > MAX_IMAGE_PIXELS:
        raise ImageValidationError("processed image exceeds local safety limits")
    _, checked_type, suffix = inspect_image(result)
    if checked_type != media_type:
        raise ImageValidationError("processed media type changed unexpectedly")
    return result, media_type, suffix


def contact_sheet(
    images: list[tuple[str, bytes]],
    *,
    columns: int = 4,
    cell_width: int = 320,
    cell_height: int = 300,
) -> ContactSheet:
    if not images or len(images) > 40 or not 1 <= columns <= 5:
        raise ValueError("contact sheet requires 1 to 40 images and at most five columns")
    rows = math.ceil(len(images) / columns)
    sheet = Image.new("RGB", (columns * cell_width, rows * cell_height), "white")
    draw = ImageDraw.Draw(sheet)
    labels = {}
    for index, (reference, data) in enumerate(images):
        inspect_image(data)
        label = f"PHOTO-{index + 1:02d}"
        labels[label] = reference
        with Image.open(io.BytesIO(data)) as opened:
            thumbnail = opened.convert("RGB")
            thumbnail.thumbnail((cell_width - 16, cell_height - 48))
        x = (index % columns) * cell_width
        y = (index // columns) * cell_height
        sheet.paste(thumbnail, (x + (cell_width - thumbnail.width) // 2, y + 8))
        draw.text((x + 10, y + cell_height - 28), label, fill="black", font=ImageFont.load_default())
    return _encode_sheet(sheet, labels)


def blind_comparison_sheet(
    pairs: list[tuple[str, bytes, bytes]],
    *,
    random_bytes=secrets.token_urlsafe,
) -> ContactSheet:
    if not pairs or len(pairs) > 20:
        raise ValueError("blind comparisons require 1 to 20 pairs")
    tile_width, tile_height = 260, 260
    sheet = Image.new("RGB", (tile_width * 2, tile_height * len(pairs)), "white")
    draw = ImageDraw.Draw(sheet)
    labels = {}
    left_candidate = {}
    for index, (candidate_id, original, candidate) in enumerate(pairs):
        pair_id = random_bytes(12)
        labels[pair_id] = candidate_id
        left, right = original, candidate
        is_candidate_left = False
        if secrets.randbelow(2):
            left, right = right, left
            is_candidate_left = True
        left_candidate[pair_id] = is_candidate_left
        for side, data in enumerate((left, right)):
            inspect_image(data)
            with Image.open(io.BytesIO(data)) as opened:
                thumbnail = opened.convert("RGB")
                thumbnail.thumbnail((tile_width - 12, tile_height - 36))
            x = side * tile_width
            y = index * tile_height
            sheet.paste(thumbnail, (x + (tile_width - thumbnail.width) // 2, y + 8))
            draw.text((x + 10, y + tile_height - 22), "LEFT" if side == 0 else "RIGHT",
                      fill="black", font=ImageFont.load_default())
        draw.text((10, index * tile_height + 2), pair_id, fill="black",
                  font=ImageFont.load_default())
    return _encode_sheet(sheet, labels, left_candidate)


def identity_comparison_sheet(
    pairs: list[tuple[str, bytes, bytes]], *, columns: int = 2
) -> ContactSheet:
    if not pairs or len(pairs) > 20:
        raise ValueError("identity comparison requires 1 to 20 pairs")
    cell_width, cell_height = 520, 300
    rows = math.ceil(len(pairs) / columns)
    sheet = Image.new("RGB", (columns * cell_width, rows * cell_height), "white")
    draw = ImageDraw.Draw(sheet)
    labels = {}
    for index, (candidate_id, original, candidate) in enumerate(pairs):
        label = f"PHOTO-{index + 1:02d}"
        labels[label] = candidate_id
        x = (index % columns) * cell_width
        y = (index // columns) * cell_height
        for side, (caption, data) in enumerate(
            (("ORIGINAL", original), ("CANDIDATE", candidate))
        ):
            inspect_image(data)
            with Image.open(io.BytesIO(data)) as opened:
                thumbnail = opened.convert("RGB")
                thumbnail.thumbnail((cell_width // 2 - 12, cell_height - 45))
            tile_x = x + side * (cell_width // 2)
            sheet.paste(
                thumbnail,
                (tile_x + (cell_width // 2 - thumbnail.width) // 2, y + 24),
            )
            draw.text((tile_x + 10, y + 4), caption, fill="black",
                      font=ImageFont.load_default())
        draw.text((x + 10, y + cell_height - 18), label, fill="black",
                  font=ImageFont.load_default())
    return _encode_sheet(sheet, labels)


def _encode_sheet(
    image: Image.Image,
    labels: dict[str, str],
    left_candidate: dict[str, bool] | None = None,
) -> ContactSheet:
    image.thumbnail((1600, 10000))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=88, optimize=True)
    data = output.getvalue()
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageValidationError("private contact sheet exceeds the image safety limit")
    return ContactSheet(
        data, labels, hashlib.sha256(data).hexdigest(), left_candidate or {}
    )
