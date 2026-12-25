#!/usr/bin/env python3
"""Unit tests for build_recovery_delta non-overwriting delta extraction."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_recovery_delta as brd  # noqa: E402
import validate_translations as vt  # noqa: E402

TR_HEADER = (
    'msgid ""\n'
    'msgstr ""\n'
    '"Project-Id-Version: test\\n"\n'
    '"PO-Revision-Date: 2026-12-20 00:00+0000\\n"\n'
    '"Last-Translator: Test <test@example.com>\\n"\n'
    '"Language-Team: Turkish\\n"\n'
    '"Language: tr\\n"\n'
    '"MIME-Version: 1.0\\n"\n'
    '"Content-Type: text/plain; charset=UTF-8\\n"\n'
    '"Content-Transfer-Encoding: 8bit\\n"\n'
    '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"'
)


def _compile_mo(po_text: str, mo_path: Path) -> None:
    mo_path.parent.mkdir(parents=True, exist_ok=True)
    po_path = mo_path.with_suffix(".po")
    po_path.write_text(po_text, encoding="utf-8")
    subprocess.run(
        ["msgfmt", "-o", str(mo_path), str(po_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    po_path.unlink()


class BuildRecoveryDeltaTest(unittest.TestCase):
    def test_emits_only_missing_matching_entries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sources = root / "sources"
            (sources / "core").mkdir(parents=True)
            (sources / "mods").mkdir(parents=True)
            (sources / "core" / "engine_ui.pot").write_text(
                TR_HEADER
                + "\n\n"
                + 'msgid "existing"\nmsgstr ""\n\n'
                + 'msgid "missing ui"\nmsgstr ""\n\n'
                + 'msgid "same as eng"\nmsgstr ""\n\n'
                + 'msgid "mismatch"\n'
                + 'msgid_plural "mismatches"\n'
                + 'msgstr[0] ""\nmsgstr[1] ""\n',
                encoding="utf-8",
            )
            (sources / "mods" / "Magiclysm.pot").write_text(
                TR_HEADER
                + '\n\nmsgid "fireball"\nmsgstr ""\n',
                encoding="utf-8",
            )

            translations = root / "translations"
            existing_po = (
                translations / "tr" / "core" / "engine_ui.po"
            )
            existing_po.parent.mkdir(parents=True)
            existing_po.write_text(
                TR_HEADER
                + '\n\nmsgid "existing"\nmsgstr "mevcut"\n',
                encoding="utf-8",
            )

            mo_path = (
                root / "mo" / "tr" / "LC_MESSAGES" / "cataclysm-dda.mo"
            )
            _compile_mo(
                TR_HEADER
                + "\n\n"
                + 'msgid "existing"\nmsgstr "OLD OVERWRITE"\n\n'
                + 'msgid "missing ui"\nmsgstr "eksik arayuz"\n\n'
                + 'msgid "same as eng"\nmsgstr "same as eng"\n\n'
                + 'msgid "mismatch"\nmsgstr "uyumsuz"\n\n'
                + 'msgid "fireball"\nmsgstr "ates topu"\n\n'
                + 'msgid "obsolete dropped"\nmsgstr "eski"\n',
                mo_path,
            )

            out_dir = root / "out"
            pot_index = brd.load_pot_index(sources)
            fw, ek, st = brd.build_locale_delta(
                "tr", mo_path, pot_index, translations, out_dir
            )
            self.assertEqual((fw, ek, st), (2, 2, 0))

            ui_out = (
                out_dir / "tr" / "core" / "engine_ui.po"
            ).read_text(encoding="utf-8")
            self.assertIn('msgid "missing ui"', ui_out)
            self.assertNotIn("OLD OVERWRITE", ui_out)
            self.assertNotIn('msgid "same as eng"', ui_out)
            self.assertNotIn('msgid "mismatch"', ui_out)
            self.assertNotIn('msgid "obsolete dropped"', ui_out)

            mod_out = (
                out_dir / "tr" / "mods" / "Magiclysm.po"
            ).read_text(encoding="utf-8")
            self.assertIn('msgid "fireball"', mod_out)

    def test_copies_pot_format_flags_and_sanitizes_bad_entry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sources = root / "sources"
            (sources / "core").mkdir(parents=True)
            (sources / "core" / "engine_ui.pot").write_text(
                TR_HEADER
                + "\n\n"
                + "#, lua-format\n"
                + 'msgid "bad %s"\nmsgstr ""\n\n'
                + "#, lua-format\n"
                + 'msgid "good %s"\nmsgstr ""\n',
                encoding="utf-8",
            )
            mo_path = (
                root / "mo" / "tr" / "LC_MESSAGES" / "cataclysm-dda.mo"
            )
            _compile_mo(
                TR_HEADER
                + "\n\n"
                + 'msgid "bad %s"\nmsgstr "kotu %d"\n\n'
                + 'msgid "good %s"\nmsgstr "iyi %s"\n',
                mo_path,
            )

            out_dir = root / "out"
            pot_index = brd.load_pot_index(sources)
            fw, ek, st = brd.build_locale_delta(
                "tr", mo_path, pot_index, root / "empty_tr", out_dir
            )
            self.assertEqual((fw, ek, st), (1, 1, 1))
            ui_po = out_dir / "tr" / "core" / "engine_ui.po"
            content = ui_po.read_text(encoding="utf-8")
            self.assertIn("#, lua-format", content)
            self.assertIn('msgid "good %s"', content)
            self.assertNotIn('msgid "bad %s"', content)
            ok, msg = vt.validate_po(ui_po)
            self.assertTrue(ok, msg)

    def test_converts_mo_plural_to_pot_singular(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sources = root / "sources"
            (sources / "core").mkdir(parents=True)
            (sources / "core" / "items.pot").write_text(
                TR_HEADER
                + "\n\n"
                + 'msgctxt "jewelry"\n'
                + 'msgid "amber \\"ring\\"\\n"\n'
                + 'msgstr ""\n\n'
                + 'msgid "same item"\n'
                + 'msgstr ""\n',
                encoding="utf-8",
            )
            tr_mo = root / "mo" / "tr" / "LC_MESSAGES" / "cataclysm-dda.mo"
            _compile_mo(
                TR_HEADER
                + "\n\n"
                + 'msgctxt "jewelry"\n'
                + 'msgid "amber \\"ring\\"\\n"\n'
                + 'msgid_plural "amber \\"rings\\"\\n"\n'
                + 'msgstr[0] "amber \\"yuzuk\\"\\n"\n'
                + 'msgstr[1] "amber \\"yuzukler\\"\\n"\n\n'
                + 'msgid "same item"\n'
                + 'msgid_plural "same items"\n'
                + 'msgstr[0] "same item"\n'
                + 'msgstr[1] "same items"\n',
                tr_mo,
            )
            pot_index = brd.load_pot_index(sources)
            out_dir = root / "out"
            fw, ek, st = brd.build_locale_delta(
                "tr", tr_mo, pot_index, root / "empty", out_dir
            )
            self.assertEqual((fw, ek, st), (1, 1, 0))
            tr_po = out_dir / "tr" / "core" / "items.po"
            text = tr_po.read_text(encoding="utf-8")
            self.assertIn('msgctxt "jewelry"', text)
            self.assertIn('msgstr "amber \\"yuzuk\\"\\n"', text)
            self.assertNotIn("msgstr[0]", text)
            self.assertNotIn('msgid "same item"', text)
            ok, msg = vt.validate_po(tr_po)
            self.assertTrue(ok, msg)

            ar_header = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Project-Id-Version: test\\n"\n'
                '"PO-Revision-Date: 2026-12-20 00:00+0000\\n"\n'
                '"Last-Translator: Test <test@example.com>\\n"\n'
                '"Language-Team: Arabic\\n"\n'
                '"Language: ar\\n"\n'
                '"MIME-Version: 1.0\\n"\n'
                '"Content-Type: text/plain; charset=UTF-8\\n"\n'
                '"Content-Transfer-Encoding: 8bit\\n"\n'
                '"Plural-Forms: nplurals=6; plural='
                "n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : "
                "n%100>=3 && n%100<=10 ? 3 : "
                'n%100>=11 ? 4 : 5;\\n"'
            )
            ar_mo = root / "mo" / "ar" / "LC_MESSAGES" / "cataclysm-dda.mo"
            _compile_mo(
                ar_header
                + "\n\n"
                + 'msgctxt "jewelry"\n'
                + 'msgid "amber \\"ring\\"\\n"\n'
                + 'msgid_plural "amber \\"rings\\"\\n"\n'
                + 'msgstr[0] "zero\\n"\n'
                + 'msgstr[1] "one ring\\n"\n'
                + 'msgstr[2] "two\\n"\n'
                + 'msgstr[3] "few\\n"\n'
                + 'msgstr[4] "many\\n"\n'
                + 'msgstr[5] "other\\n"\n',
                ar_mo,
            )
            fw_ar, ek_ar, st_ar = brd.build_locale_delta(
                "ar", ar_mo, pot_index, root / "empty", out_dir
            )
            self.assertEqual((fw_ar, ek_ar, st_ar), (1, 1, 0))
            ar_po = out_dir / "ar" / "core" / "items.po"
            ar_text = ar_po.read_text(encoding="utf-8")
            self.assertIn('msgstr "one ring\\n"', ar_text)
            ok_ar, msg_ar = vt.validate_po(ar_po)
            self.assertTrue(ok_ar, msg_ar)

    def test_recovers_entry_moved_between_split_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sources = root / "sources"
            (sources / "core").mkdir(parents=True)
            (sources / "mods").mkdir(parents=True)
            (sources / "core" / "items.pot").write_text(
                TR_HEADER
                + '\n\nmsgid "survival bow"\nmsgstr ""\n'
                + '\nmsgid "already core"\nmsgstr ""\n',
                encoding="utf-8",
            )
            translations = root / "translations"
            old_po = translations / "tr" / "mods" / "Old.po"
            old_po.parent.mkdir(parents=True)
            old_po.write_text(
                TR_HEADER + '\n\nmsgid "survival bow"\nmsgstr "yay"\n',
                encoding="utf-8",
            )
            core_po = translations / "tr" / "core" / "items.po"
            core_po.parent.mkdir(parents=True)
            core_po.write_text(
                TR_HEADER + '\n\nmsgid "already core"\nmsgstr "mevcut"\n',
                encoding="utf-8",
            )
            mo_path = root / "mo" / "tr" / "LC_MESSAGES" / "cataclysm-dda.mo"
            _compile_mo(
                TR_HEADER
                + '\n\nmsgid "survival bow"\nmsgstr "hayatta kalma yayi"\n'
                + '\nmsgid "already core"\nmsgstr "OLD"\n',
                mo_path,
            )
            out_dir = root / "out"
            pot_index = brd.load_pot_index(sources)
            fw, ek, st = brd.build_locale_delta(
                "tr", mo_path, pot_index, translations, out_dir
            )
            self.assertEqual((fw, ek, st), (1, 1, 0))
            items_out = (
                out_dir / "tr" / "core" / "items.po"
            ).read_text(encoding="utf-8")
            self.assertIn('msgid "survival bow"', items_out)
            self.assertNotIn('msgid "already core"', items_out)


if __name__ == "__main__":
    unittest.main()
