import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ygo import catalog


class TestResources(unittest.TestCase):
    def test_selection_is_local_and_cancel_preserves_it(self):
        base, scripts, pics = catalog.paths()
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(catalog, "CONFIG", Path(folder) / "chosen.json"),
            patch("tkinter.Tk"),
            patch(
                "tkinter.filedialog.askdirectory",
                side_effect=[str(base), str(scripts), str(pics), str(base), ""],
            ),
        ):
            catalog.choose()
            self.assertEqual(
                catalog.paths(), tuple(p.resolve() for p in (base, scripts, pics))
            )
            original = catalog.CONFIG.read_bytes()
            catalog.choose()
            self.assertEqual(catalog.CONFIG.read_bytes(), original)
