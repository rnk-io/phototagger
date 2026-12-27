"""Tests for the app menu entry and Quit."""

import os
import tempfile
import threading
import unittest
import unittest.mock
import urllib.request
from pathlib import Path

from phototagger import launcher, web
from phototagger.app import App


class LauncherTests(unittest.TestCase):
    def test_entry_is_added_and_removed(self):
        with tempfile.TemporaryDirectory() as data, unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": data}):
            launcher.install()
            text = (Path(data) / "applications/phototagger.desktop").read_text()
            self.assertIn("start.sh", text)
            self.assertIn("Terminal=false", text)
            launcher.uninstall()
            self.assertEqual([p for p in Path(data).rglob("*") if p.is_file()], [])

    def test_odd_folder_names_are_quoted(self):
        self.assertEqual(launcher._quote("/a b/50%"), '"/a b/50%%"')
        self.assertEqual(launcher._quote("a$b"), '"a\\\\$b"')

    def test_quit_stops_the_server(self):
        with tempfile.TemporaryDirectory() as data:
            server = web.make_server(App(data), "127.0.0.1", 0)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/api/quit", b"{}", {"X-PhotoTagger": "1"})
            urllib.request.urlopen(request).close()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            server.server_close()


if __name__ == "__main__":
    unittest.main()
