import json
import re
import unittest
from pathlib import Path

EXT = Path(__file__).resolve().parents[2] / "extension"
IMPORT_RE = re.compile(r"""from\s+["'](\.[^"']+)["']""")


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.m = json.loads((EXT / "manifest.json").read_text())

    def test_mv3_basics(self):
        self.assertEqual(self.m["manifest_version"], 3)
        self.assertEqual(self.m["name"], "__MSG_name__")
        self.assertEqual(self.locale("en")["name"]["message"], "Chrome Bridge for Hermes Agent")
        self.assertIn("Unofficial — not affiliated with Nous Research",
                      self.locale("en")["description"]["message"])
        self.assertRegex(self.m["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(self.m["minimum_chrome_version"], "116")
        # Only the one URL of the daily "new version" check: no page access.
        self.assertEqual(self.m["host_permissions"],
                         ["https://api.github.com/repos/madkey77/chrome-bridge-for-hermes/releases/latest"])

    def locale(self, lang):
        return json.loads((EXT / "_locales" / lang / "messages.json").read_text(encoding="utf-8"))

    def test_permissions(self):
        self.assertEqual(sorted(self.m["permissions"]),
                         sorted(["debugger", "tabs", "tabGroups", "storage", "alarms", "notifications"]))

    def test_default_locale(self):
        self.assertEqual(self.m.get("default_locale"), "en")
        for lang in ("en", "pt_BR"):
            self.assertTrue((EXT / "_locales" / lang / "messages.json").is_file(), lang)

    def test_options_page(self):
        self.assertEqual(self.m["options_ui"], {"page": "options.html", "open_in_tab": True})

    def test_locales_have_the_same_keys(self):
        en, pt = self.locale("en"), self.locale("pt_BR")
        self.assertEqual(sorted(en), sorted(pt))
        for k, v in en.items():
            self.assertTrue(v.get("message"), k)
            self.assertTrue(pt[k].get("message"), k)
            # Placeholders must match, or the Portuguese text loses its values.
            self.assertEqual(sorted((v.get("placeholders") or {})), sorted((pt[k].get("placeholders") or {})), k)

    def test_approval_window_says_each_site_covers_its_subdomains(self):
        self.assertIn("t('approveSubdomains')", (EXT / "approve.js").read_text(encoding="utf-8"))
        self.assertIn("subdomains", self.locale("en")["approveSubdomains"]["message"])
        self.assertIn("subdomínios", self.locale("pt_BR")["approveSubdomains"]["message"])

    def test_every_message_key_exists(self):
        used = set(re.findall(r"__MSG_(\w+)__", json.dumps(self.m)))
        for f in list(EXT.rglob("*.html")) + list(EXT.rglob("*.js")):
            text = f.read_text(encoding="utf-8")
            used |= set(re.findall(r"__MSG_(\w+)__", text))
            used |= set(re.findall(r"""data-i18n(?:-[a-z]+)?=["'](\w+)["']""", text))
            used |= set(re.findall(r"""\b(?:t|getMessage)\(\s*["'](\w+)["']""", text))
        self.assertTrue(used)
        for lang in ("en", "pt_BR"):
            missing = sorted(used - set(self.locale(lang)))
            self.assertEqual(missing, [], lang)

    def test_no_hard_coded_portuguese(self):
        accented = re.compile(r"[ãõçáéíóúâêôàÃÕÇÁÉÍÓÚÂÊÔ]")
        words = re.compile(r"\b(Pausar|Retomar|Conectado|Desligado|Salvar|aba|ponte|Parar)\b")
        for f in list(EXT.rglob("*.html")) + list(EXT.rglob("*.js")):
            text = f.read_text(encoding="utf-8")
            self.assertIsNone(accented.search(text), f)
            self.assertIsNone(words.search(text), f)
        for f in EXT.glob("*.html"):
            self.assertNotIn('lang="pt', f.read_text(encoding="utf-8"), f)

    def test_referenced_files_exist(self):
        refs = [self.m["background"]["service_worker"], self.m["action"]["default_popup"],
                self.m["options_ui"]["page"], "approve.html"]
        self.assertEqual(self.m["background"].get("type"), "module")
        refs += list(self.m["icons"].values())
        refs += list(self.m["action"].get("default_icon", {}).values())
        for r in refs:
            self.assertTrue((EXT / r).is_file(), r)

    def test_imports_resolve(self):
        files = list(EXT.rglob("*.js"))
        self.assertTrue(files)
        for f in files:
            for imp in IMPORT_RE.findall(f.read_text()):
                self.assertTrue((f.parent / imp).resolve().is_file(), f"{f}: {imp}")

    def test_pages_have_no_inline_script(self):
        for page in ("popup.html", "options.html", "approve.html"):
            html = (EXT / page).read_text()
            for m in re.finditer(r"<script([^>]*)>(.*?)</script>", html, re.S):
                self.assertIn("src=", m.group(1), page)
                self.assertEqual(m.group(2).strip(), "", page)
            self.assertNotRegex(html, r"\son[a-z]+=", page)

    def test_approval_page_is_not_web_accessible(self):
        # Pages can't frame or open approve.html: only the extension shows it.
        self.assertNotIn("web_accessible_resources", self.m)
        self.assertNotIn("externally_connectable", self.m)
        self.assertNotIn("content_scripts", self.m)


if __name__ == "__main__":
    unittest.main()
