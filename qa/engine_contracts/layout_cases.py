"""Shared saved-page render protocol assertions."""

from hashlib import sha256
from io import BytesIO

from PIL import Image


def check_engine(self, engine, extension, data):
    self.assertIsInstance(engine.policy(), str)
    self.assertTrue(engine.accepts(extension, data))
    session = engine.open(extension, data, sha256(data).hexdigest())
    try:
        first = session.render(1)
        self.assertEqual(first.number, 1)
        self.assertGreaterEqual(first.page_count, 1)
        self.assertTrue(first.png.startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(BytesIO(first.png)) as image:
            self.assertEqual(image.size, (first.width_px, first.height_px))
        self.assertGreater(first.width_pt, 0)
        self.assertGreater(first.height_pt, 0)
        last = session.render(first.page_count + 1)
        self.assertEqual(last.number, first.page_count)
    finally:
        session.close()
