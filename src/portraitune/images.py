"""Image validation and metadata-safe provider/derivative byte handling."""

from io import BytesIO

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError


MAX_IMAGE_BYTES = 14_000_000
MAX_IMAGE_PIXELS = 50_000_000
SUPPORTED_FORMATS = {
    "JPEG": ("image/jpeg", ".jpg"),
    "PNG": ("image/png", ".png"),
    "WEBP": ("image/webp", ".webp"),
}
_JPEG_METADATA = {b"Exif\x00\x00", b"http://ns.adobe.com/xap/1.0/\x00"}
_PNG_METADATA_CHUNKS = {b"eXIf", b"tEXt", b"zTXt", b"iTXt"}
_WEBP_METADATA_CHUNKS = {b"EXIF", b"XMP "}


class ImageValidationError(ValueError):
    """Image bytes are malformed or exceed local safety limits."""


class CredentialPreservationError(ValueError):
    """Sensitive metadata cannot be removed without risking image credentials."""


def inspect_image(data: bytes) -> tuple[str, str, str]:
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ImageValidationError("image is empty or exceeds the 14 MB limit")
    try:
        with Image.open(BytesIO(data)) as image:
            image_format = image.format or ""
            width, height = image.size
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageValidationError("image data is malformed or unsupported") from exc
    if image_format not in SUPPORTED_FORMATS:
        raise ImageValidationError("only JPEG, PNG, and WebP images are supported")
    if width * height > MAX_IMAGE_PIXELS:
        raise ImageValidationError("image exceeds the 50 megapixel limit")
    decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if decoded is None:
        raise ImageValidationError("OpenCV could not decode the image")
    media_type, suffix = SUPPORTED_FORMATS[image_format]
    return image_format, media_type, suffix


def sanitize_image(data: bytes) -> tuple[bytes, str, str]:
    """Remove metadata without recompressing pixels or discarding credentials."""
    image_format, media_type, _ = inspect_image(data)
    if image_format == "JPEG":
        cleaned, removed = _sanitize_jpeg(data)
    elif image_format == "PNG":
        cleaned, removed = _sanitize_png(data)
    else:
        cleaned, removed = _sanitize_webp(data)
    if removed and _contains_credentials(data):
        raise CredentialPreservationError(
            "cannot remove metadata without risking embedded content credentials"
        )
    inspect_image(cleaned)
    return cleaned, media_type, image_format.lower()


def _sanitize_jpeg(data: bytes) -> tuple[bytes, bool]:
    if not data.startswith(b"\xff\xd8"):
        raise ImageValidationError("invalid JPEG header")
    output = bytearray(data[:2])
    position = 2
    removed = False
    while position < len(data):
        if data[position] != 0xFF:
            raise ImageValidationError("malformed JPEG segment")
        marker_start = position
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position >= len(data):
            raise ImageValidationError("truncated JPEG marker")
        marker = data[position]
        position += 1
        if marker == 0xDA:
            output.extend(data[marker_start:])
            break
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            output.extend(data[marker_start:position])
            if marker == 0xD9:
                break
            continue
        if position + 2 > len(data):
            raise ImageValidationError("truncated JPEG segment")
        size = int.from_bytes(data[position:position + 2], "big")
        end = position + size
        if size < 2 or end > len(data):
            raise ImageValidationError("invalid JPEG segment length")
        is_metadata = marker == 0xE1
        if is_metadata:
            removed = True
        else:
            output.extend(data[marker_start:end])
        position = end
    return bytes(output), removed


def _sanitize_png(data: bytes) -> tuple[bytes, bool]:
    signature = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(signature):
        raise ImageValidationError("invalid PNG header")
    output = bytearray(signature)
    position = len(signature)
    removed = False
    while position + 12 <= len(data):
        size = int.from_bytes(data[position:position + 4], "big")
        end = position + 12 + size
        if end > len(data):
            raise ImageValidationError("truncated PNG chunk")
        kind = data[position + 4:position + 8]
        chunk = data[position:end]
        if kind in _PNG_METADATA_CHUNKS:
            removed = True
        else:
            output.extend(chunk)
        position = end
        if kind == b"IEND":
            break
    if position != len(data):
        raise ImageValidationError("invalid trailing PNG data")
    return bytes(output), removed


def _sanitize_webp(data: bytes) -> tuple[bytes, bool]:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ImageValidationError("invalid WebP header")
    output = bytearray(data[:12])
    position = 12
    removed = False
    while position + 8 <= len(data):
        kind = data[position:position + 4]
        size = int.from_bytes(data[position + 4:position + 8], "little")
        end = position + 8 + size + size % 2
        if end > len(data):
            raise ImageValidationError("truncated WebP chunk")
        if kind in _WEBP_METADATA_CHUNKS:
            removed = True
        else:
            output.extend(data[position:end])
        position = end
    if position != len(data):
        raise ImageValidationError("invalid trailing WebP data")
    output[4:8] = (len(output) - 8).to_bytes(4, "little")
    return bytes(output), removed


def _contains_credentials(data: bytes) -> bool:
    lowered = data.lower()
    return b"c2pa" in lowered or b"jumbf" in lowered or b"content credentials" in lowered


def has_content_credentials(data: bytes) -> bool:
    """Conservatively detect embedded content credentials before lossy edits."""
    return _contains_credentials(data)
