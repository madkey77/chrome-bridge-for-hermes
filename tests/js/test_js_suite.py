import pathlib
import time
import unittest

from tests.support.chrome import Chrome, find_chrome
from tests.support.static_server import serve

ROOT = pathlib.Path(__file__).resolve().parents[2]


@unittest.skipUnless(find_chrome(), "chrome not installed")
class JsSuite(unittest.TestCase):
    def test_js_suite(self):
        server, base = serve(ROOT)
        try:
            with Chrome() as chrome:
                sid = chrome.new_page(base + "/tests/js/runner.html")
                deadline = time.monotonic() + 60
                results = None
                while time.monotonic() < deadline:
                    results = chrome.evaluate(sid, "window.__results || null")
                    if results is not None:
                        break
                    time.sleep(0.2)
        finally:
            server.shutdown()
            server.server_close()
        self.assertIsNotNone(results, "js suite did not finish in time")
        msg = "\n".join("%s\n%s" % (f["name"], f["error"]) for f in results["failed"])
        self.assertEqual(results["failed"], [], "JS tests failed:\n" + msg)
        self.assertGreater(results["passed"], 0)
