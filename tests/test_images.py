import unittest
from io import BytesIO

import numpy as np
from PIL import Image

from portraitune.images import (
    CredentialPreservationError,
    ImageValidationError,
    inspect_image,
    sanitize_image,
)
from tests.helpers import image_bytes


class ImageSafetyTests(unittest.TestCase):
    def test_jpeg_exif_is_removed_without_recompressing_pixels(self):
        exif = Image.Exif()
        exif[271] = "Private Camera"
        original = image_bytes(fmt="JPEG", exif=exif)
        cleaned, media_type, extension = sanitize_image(original)
        self.assertEqual((media_type, extension), ("image/jpeg", "jpeg"))
        with Image.open(BytesIO(cleaned)) as output:
            self.assertFalse(output.getexif())
        with Image.open(BytesIO(original)) as before, Image.open(BytesIO(cleaned)) as after:
            self.assertTrue(np.array_equal(np.asarray(before), np.asarray(after)))

    def test_png_text_metadata_is_removed(self):
        original = image_bytes(text="sensitive metadata")
        cleaned, media_type, _ = sanitize_image(original)
        self.assertEqual(media_type, "image/png")
        with Image.open(BytesIO(cleaned)) as output:
            self.assertNotIn("Description", output.info)
        self.assertTrue(np.array_equal(
            np.asarray(Image.open(BytesIO(original))),
            np.asarray(Image.open(BytesIO(cleaned))),
        ))

    def test_credentials_are_not_discarded_to_strip_metadata(self):
        exif = Image.Exif()
        exif[271] = "Private Camera"
        jpeg = image_bytes(fmt="JPEG", exif=exif)
        payload = b"c2pa manifest fixture"
        segment = b"\xff\xeb" + (len(payload) + 2).to_bytes(2, "big") + payload
        credentialed = jpeg[:2] + segment + jpeg[2:]
        with self.assertRaises(CredentialPreservationError):
            sanitize_image(credentialed)

    def test_malformed_and_oversized_images_fail_closed(self):
        with self.assertRaises(ImageValidationError):
            inspect_image(b"not an image")
        with self.assertRaises(ImageValidationError):
            inspect_image(b"x" * 14_000_001)


if __name__ == "__main__":
    unittest.main()
