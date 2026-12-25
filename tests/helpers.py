from io import BytesIO
from pathlib import Path

from PIL import Image, PngImagePlugin


def image_bytes(color=(80, 120, 160), fmt="PNG", exif=None, text=None):
    image = Image.new("RGB", (24, 32), color)
    buffer = BytesIO()
    options = {}
    if exif:
        options["exif"] = exif
    if text:
        info = PngImagePlugin.PngInfo()
        info.add_text("Description", text)
        options["pnginfo"] = info
    image.save(buffer, format=fmt, **options)
    return buffer.getvalue()


def photo_paths(root: Path, count=10, distinct=False):
    paths = []
    for index in range(count):
        color = (index, 120, 160) if distinct else (80, 120, 160)
        path = root / f"photo-{index}.png"
        path.write_bytes(image_bytes(color=color))
        paths.append(path)
    return paths
