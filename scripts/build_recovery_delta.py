#!/usr/bin/env python3
"""Build non-overwriting delta PO files from an intact .mo release archive.

Extracts entries from <mo_root>/<locale>/LC_MESSAGES/cataclysm-dda.mo via
msgunfmt and emits ONLY (msgctxt, msgid) entries that:
  1. exist in the current split POT templates under --sources-dir,
  2. are currently untranslated under --translations-dir/<locale>/,
  3. match the POT singular/plural kind,
  4. are non-empty and (for singular entries) differ from msgid.

Copies any *-format flags (e.g. c-format, lua-format) from the POT entry so
sanitize_po validates placeholders before upload.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys

from upload_translations_to_crowdin import LOCALE_TO_CROWDIN
from validate_translations import (
    _unescape_po,
    count_translated,
    sanitize_po,
)

PotKey = tuple[str | None, str]
PotMeta = tuple[str, bool, tuple[str, ...]]


@dataclass(frozen=True)
class ParsedBlock:
    msgctxt: str | None
    msgid: str
    is_plural: bool
    is_obsolete: bool
    is_fuzzy: bool
    has_translation: bool
    singular_msgstr: str
    plural_msgstrs: tuple[tuple[int, str], ...]
    format_flags: tuple[str, ...]
    raw_lines: tuple[str, ...]

    @property
    def key(self) -> PotKey:
        return (self.msgctxt, self.msgid)


def _extract_format_flags(lines: list[str]) -> tuple[str, ...]:
    tokens: list[str] = []
    for line in lines:
        if not line.startswith("#,"):
            continue
        for raw in line[2:].replace(",", " ").split():
            if raw.endswith("-format") and raw not in tokens:
                tokens.append(raw)
    if not tokens:
        return ()
    return (f"#, {', '.join(tokens)}",)


def parse_block(block: str) -> ParsedBlock | None:
    lines = [ln for ln in block.splitlines() if ln]
    if not lines or all(ln.startswith("#") for ln in lines):
        return None
    obsolete = False
    fuzzy = False
    is_plural = False
    msgctxt_parts: list[str] | None = None
    msgid_parts: list[str] = []
    msgstr_parts: list[str] = []
    plural_parts: dict[int, list[str]] = {}
    section: str | None = None
    plural_idx = -1
    for line in lines:
        if line.startswith("#~"):
            obsolete = True
            break
        if line.startswith("#,") and (
            "fuzzy" in line.split() or ",fuzzy" in line.replace(" ", "")
        ):
            fuzzy = True
        elif line.startswith("msgctxt "):
            msgctxt_parts = [_unescape_po(line[8:])]
            section = "msgctxt"
        elif line.startswith("msgid "):
            msgid_parts = [_unescape_po(line[6:])]
            section = "msgid"
        elif line.startswith("msgid_plural "):
            is_plural = True
            section = "msgid_plural"
        elif line.startswith("msgstr["):
            is_plural = True
            close = line.find("]")
            if close > 7 and line[7:close].isdigit():
                plural_idx = int(line[7:close])
                plural_parts[plural_idx] = [_unescape_po(line[close + 1:])]
                section = "msgstr_plural"
            else:
                section = None
        elif line.startswith("msgstr "):
            msgstr_parts = [_unescape_po(line[7:])]
            section = "msgstr"
        elif line.startswith('"'):
            val = _unescape_po(line)
            if section == "msgctxt" and msgctxt_parts is not None:
                msgctxt_parts.append(val)
            elif section == "msgid":
                msgid_parts.append(val)
            elif section == "msgstr":
                msgstr_parts.append(val)
            elif section == "msgstr_plural" and plural_idx >= 0:
                plural_parts[plural_idx].append(val)
        else:
            section = None
    msgid = "".join(msgid_parts)
    msgctxt = None if msgctxt_parts is None else "".join(msgctxt_parts)
    singular_msgstr = "".join(msgstr_parts)
    plural_msgstrs = tuple(
        (idx, "".join(parts)) for idx, parts in sorted(plural_parts.items())
    )
    if is_plural:
        has_translation = any(val != "" for _, val in plural_msgstrs)
    else:
        has_translation = singular_msgstr != ""
    return ParsedBlock(
        msgctxt=msgctxt,
        msgid=msgid,
        is_plural=is_plural,
        is_obsolete=obsolete,
        is_fuzzy=fuzzy,
        has_translation=has_translation,
        singular_msgstr=singular_msgstr,
        plural_msgstrs=plural_msgstrs,
        format_flags=_extract_format_flags(lines),
        raw_lines=tuple(lines),
    )


def _is_header(parsed: ParsedBlock) -> bool:
    if parsed.msgid != "" or parsed.is_plural:
        return False
    return any("Content-Type:" in ln for ln in parsed.raw_lines)


def load_pot_index(sources_dir: Path) -> dict[PotKey, PotMeta]:
    index: dict[PotKey, PotMeta] = {}
    for pot_path in sorted(sources_dir.rglob("*.pot")):
        rel = pot_path.relative_to(sources_dir).with_suffix(".po").as_posix()
        text = pot_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for raw in text.split("\n\n"):
            parsed = parse_block(raw.strip())
            if parsed is None or parsed.is_obsolete or parsed.msgid == "":
                continue
            index[parsed.key] = (
                rel,
                parsed.is_plural,
                parsed.format_flags,
            )
    return index


def load_existing_keys(locale_dir: Path) -> set[tuple[str, PotKey]]:
    existing: set[tuple[str, PotKey]] = set()
    if not locale_dir.is_dir():
        return existing
    for po_path in sorted(locale_dir.rglob("*.po")):
        rel = po_path.relative_to(locale_dir).as_posix()
        text = po_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for raw in text.split("\n\n"):
            parsed = parse_block(raw.strip())
            if (
                parsed is None
                or parsed.is_obsolete
                or parsed.is_fuzzy
                or parsed.msgid == ""
                or not parsed.has_translation
            ):
                continue
            existing.add((rel, parsed.key))
    return existing


def _default_header() -> str:
    return (
        'msgid ""\n'
        'msgstr ""\n'
        '"Content-Type: text/plain; charset=UTF-8\\n"\n'
        '"Content-Transfer-Encoding: 8bit\\n"'
    )


def _escape_po(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _format_singular_block(
    msgctxt: str | None,
    msgid: str,
    msgstr: str,
    format_flags: tuple[str, ...],
) -> str:
    lines = list(format_flags)
    if msgctxt is not None:
        lines.append(f"msgctxt {_escape_po(msgctxt)}")
    lines.append(f"msgid {_escape_po(msgid)}")
    lines.append(f"msgstr {_escape_po(msgstr)}")
    return "\n".join(lines)


def _prepend_format_flags(
    raw_lines: tuple[str, ...], format_flags: tuple[str, ...]
) -> str:
    if not format_flags:
        return "\n".join(raw_lines)
    existing_flags = _extract_format_flags(list(raw_lines))
    missing = [fl for fl in format_flags if fl not in existing_flags]
    if not missing:
        return "\n".join(raw_lines)
    return "\n".join(missing + list(raw_lines))


def build_locale_delta(
    loc: str,
    mo_path: Path,
    pot_index: dict[PotKey, PotMeta],
    translations_dir: Path,
    output_dir: Path,
) -> tuple[int, int, int]:
    """Return (files_written, entries_kept, sanitized_entries)."""
    po_text = subprocess.check_output(
        ["msgunfmt", "--no-wrap", str(mo_path)], text=True
    ).replace("\r\n", "\n")
    existing = load_existing_keys(translations_dir / loc)
    header = ""
    buckets: dict[str, list[str]] = defaultdict(list)
    seen: set[PotKey] = set()

    for raw in po_text.split("\n\n"):
        parsed = parse_block(raw.strip())
        if parsed is None or parsed.is_obsolete or parsed.is_fuzzy:
            continue
        if not header and _is_header(parsed):
            header = "\n".join(parsed.raw_lines)
            continue
        if parsed.msgid == "" or not parsed.has_translation:
            continue
        if parsed.key in seen:
            continue
        meta = pot_index.get(parsed.key)
        if meta is None:
            continue
        rel, pot_is_plural, format_flags = meta
        if (rel, parsed.key) in existing:
            continue
        if parsed.is_plural != pot_is_plural:
            if not (parsed.is_plural and not pot_is_plural):
                continue
            plural_map = dict(parsed.plural_msgstrs)
            sing_idx = (
                1 if loc == "ar" and plural_map.get(1) else 0
            )
            singular = plural_map.get(sing_idx, "")
            if not singular or singular == parsed.msgid:
                continue
            seen.add(parsed.key)
            buckets[rel].append(
                _format_singular_block(
                    parsed.msgctxt, parsed.msgid, singular, format_flags
                )
            )
            continue
        if not parsed.is_plural and parsed.singular_msgstr == parsed.msgid:
            continue
        seen.add(parsed.key)
        buckets[rel].append(
            _prepend_format_flags(parsed.raw_lines, format_flags)
        )

    if not header:
        header = _default_header()

    files_written = 0
    entries_kept = 0
    sanitized_total = 0
    for rel, blocks in sorted(buckets.items()):
        out_path = output_dir / loc / rel
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            header + "\n\n" + "\n\n".join(blocks) + "\n",
            encoding="utf-8",
        )
        ok, stripped, detail = sanitize_po(out_path)
        sanitized_total += stripped
        if not ok:
            print(
                f"::warning file={out_path}::Dropped invalid delta PO "
                f"({detail})",
                file=sys.stderr,
            )
            out_path.unlink(missing_ok=True)
            continue
        kept = count_translated(out_path)
        if kept == 0:
            out_path.unlink(missing_ok=True)
            continue
        files_written += 1
        entries_kept += kept
    return files_written, entries_kept, sanitized_total


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mo-root", type=Path, required=True)
    parser.add_argument("--sources-dir", type=Path, default=Path("sources"))
    parser.add_argument(
        "--translations-dir", type=Path, default=Path("translations")
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()

    if not args.mo_root.is_dir():
        print(f"ERROR: missing --mo-root {args.mo_root}", file=sys.stderr)
        return 1
    if not args.sources_dir.is_dir():
        print(
            f"ERROR: missing --sources-dir {args.sources_dir}",
            file=sys.stderr,
        )
        return 1

    pot_index = load_pot_index(args.sources_dir)
    if not pot_index:
        print(f"ERROR: no POT entries found in {args.sources_dir}")
        return 1
    args.output_dir.mkdir(parents=True, exist_ok=True)

    total_files = 0
    total_entries = 0
    total_locales = 0
    total_sanitized = 0
    for loc in sorted(LOCALE_TO_CROWDIN):
        mo_path = args.mo_root / loc / "LC_MESSAGES" / "cataclysm-dda.mo"
        if not mo_path.is_file():
            print(f"  {loc:6s}: skipped (no .mo)")
            continue
        fw, ek, st = build_locale_delta(
            loc, mo_path, pot_index, args.translations_dir, args.output_dir
        )
        print(
            f"  {loc:6s}: files={fw:2d}, entries={ek:6d}, sanitized={st:2d}"
        )
        if fw > 0:
            total_locales += 1
        total_files += fw
        total_entries += ek
        total_sanitized += st

    print(
        f"DELTA SUMMARY: files={total_files}, entries={total_entries}, "
        f"locales={total_locales}, sanitized_entries={total_sanitized}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
