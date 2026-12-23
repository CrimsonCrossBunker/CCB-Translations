#!/usr/bin/env python3
"""Unit tests for validate_translations slimming and sanitization."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_translations as vt  # noqa: E402

TR_HEADER = (
    'msgid ""\n'
    'msgstr ""\n'
    '"Project-Id-Version: test\\n"\n'
    '"PO-Revision-Date: 2026-12-23 00:00+0000\\n"\n'
    '"Last-Translator: Test <test@example.com>\\n"\n'
    '"Language-Team: Turkish\\n"\n'
    '"Language: tr\\n"\n'
    '"MIME-Version: 1.0\\n"\n'
    '"Content-Type: text/plain; charset=UTF-8\\n"\n'
    '"Content-Transfer-Encoding: 8bit\\n"\n'
    '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"'
)


class ValidateTranslationsTest(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        script = Path(__file__).resolve().parent / "validate_translations.py"
        return subprocess.run(
            [sys.executable, str(script), *args],
            capture_output=True,
            text=True,
        )

    def test_slim_strips_untranslated_and_deletes_empty_stub(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            kept = root / "kept.po"
            kept.write_text(
                TR_HEADER
                + "\n\n"
                + 'msgid "hello"\nmsgstr "merhaba"\n\n'
                + 'msgid "empty"\nmsgstr ""\n',
                encoding="utf-8",
            )
            stub = root / "stub.po"
            stub.write_text(
                TR_HEADER + '\n\nmsgid "empty"\nmsgstr ""\n',
                encoding="utf-8",
            )

            self.assertTrue(vt.slim_po(kept))
            content = kept.read_text(encoding="utf-8")
            self.assertIn('msgid "hello"', content)
            self.assertNotIn('msgid "empty"', content)
            self.assertEqual(vt.count_translated(kept), 1)

            self.assertFalse(vt.slim_po(stub))
            self.assertFalse(stub.exists())

    def test_sanitize_strips_only_bad_plural_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            po = Path(td) / "02_items.po"
            po.write_text(
                TR_HEADER
                + "\n\n"
                + "#: data/json/items/comestibles/meat_dishes.data.lua\n"
                + "#, lua-format\n"
                + 'msgid "tio %s"\n'
                + 'msgid_plural "tio %s"\n'
                + 'msgstr[0] "tek %s"\n'
                + 'msgstr[1] ""\n\n'
                + "#: data/json/items/comestibles/meat_dishes.data.lua\n"
                + "#, lua-format\n"
                + 'msgid "talking %s"\n'
                + 'msgid_plural "talking %s"\n'
                + 'msgstr[0] "konuşan %s"\n'
                + 'msgstr[1] "konuşanlar %s"\n',
                encoding="utf-8",
            )

            ok, stripped, detail = vt.sanitize_po(po)
            self.assertTrue(ok, detail)
            self.assertEqual(stripped, 1)
            text = po.read_text(encoding="utf-8")
            self.assertNotIn('msgid "tio %s"', text)
            self.assertIn('msgid "talking %s"', text)
            valid, msg = vt.validate_po(po)
            self.assertTrue(valid, msg)

    def test_sanitize_strips_only_bad_singular_format_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            po = Path(td) / "single.po"
            po.write_text(
                TR_HEADER
                + "\n\n"
                + "#, c-format\n"
                + 'msgid "count %s"\n'
                + 'msgstr "sayi %d"\n\n'
                + 'msgid "sword"\n'
                + 'msgstr "kilic"\n',
                encoding="utf-8",
            )

            ok, stripped, detail = vt.sanitize_po(po)
            self.assertTrue(ok, detail)
            self.assertEqual(stripped, 1)
            text = po.read_text(encoding="utf-8")
            self.assertNotIn('msgid "count %s"', text)
            self.assertIn('msgid "sword"', text)
            valid, msg = vt.validate_po(po)
            self.assertTrue(valid, msg)

    def test_corrupt_header_fails_sanitize_and_is_pruned(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for loc in vt.REQUIRED_LOCALES:
                p = root / "translations" / loc / "core" / "01_engine_ui.po"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(
                    TR_HEADER + '\n\nmsgid "ok"\nmsgstr "tamam"\n',
                    encoding="utf-8",
                )
            bad = root / "translations" / "tr" / "core" / "02_items.po"
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.write_text(
                TR_HEADER.replace(
                    '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"',
                    '"Plural-Forms: nplurals=0; plural=0;\\n"',
                )
                + '\n\nmsgid "sword"\nmsgstr "kilic"\n',
                encoding="utf-8",
            )

            ok, _, _ = vt.sanitize_po(bad)
            self.assertFalse(ok)
            self.assertTrue(bad.exists())

            res = self._run_cli(
                "--repo-root", str(root), "--prune-invalid"
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(bad.exists())

    def test_anti_drop_guard_rejects_large_drop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for loc in vt.REQUIRED_LOCALES:
                p = root / "translations" / loc / "core" / "01_engine_ui.po"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(
                    TR_HEADER + '\n\nmsgid "ok"\nmsgstr "tamam"\n',
                    encoding="utf-8",
                )
            progress = root / "PROGRESS.md"
            progress.write_text(
                "<!-- total_translated: 1000 -->\n", encoding="utf-8"
            )

            res = self._run_cli(
                "--repo-root",
                str(root),
                "--write-progress",
                str(progress),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("Refusing translation drop", res.stderr)


if __name__ == "__main__":
    unittest.main()
