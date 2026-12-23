#!/usr/bin/env python3
"""Validate modular PO files and generate PROGRESS.md for CCB-Translations."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REQUIRED_LOCALES = ("zh_CN", "zh_TW", "es_ES", "es_AR", "pt", "pt_BR")


def _unescape_po(quoted: str) -> str:
    quoted = quoted.strip()
    if len(quoted) < 2 or quoted[0] != '"' or quoted[-1] != '"':
        return ""
    raw = quoted[1:-1]
    out: list[str] = []
    i = 0
    escapes = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
    while i < len(raw):
        if raw[i] == "\\" and i + 1 < len(raw):
            out.append(escapes.get(raw[i + 1], raw[i + 1]))
            i += 2
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)


def count_translated(po_path: Path) -> int:
    text = po_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    count = 0
    for block in text.split("\n\n"):
        lines = [ln for ln in block.splitlines() if ln]
        if not lines or all(ln.startswith("#") for ln in lines):
            continue
        obsolete = False
        fuzzy = False
        msgid_parts: list[str] = []
        msgstr_parts: list[str] = []
        plural_parts: dict[int, list[str]] = {}
        is_plural = False
        section: str | None = None
        plural_idx = -1
        for line in lines:
            if line.startswith("#~"):
                obsolete = True
                break
            if line.startswith("#,") and "fuzzy" in line.split():
                fuzzy = True
            elif line.startswith("#,") and ",fuzzy" in line.replace(" ", ""):
                fuzzy = True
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
                    plural_parts[plural_idx] = [
                        _unescape_po(line[close + 1:])
                    ]
                    section = "msgstr_plural"
                else:
                    section = None
            elif line.startswith("msgstr "):
                msgstr_parts = [_unescape_po(line[7:])]
                section = "msgstr"
            elif line.startswith('"'):
                val = _unescape_po(line)
                if section == "msgid":
                    msgid_parts.append(val)
                elif section == "msgstr":
                    msgstr_parts.append(val)
                elif section == "msgstr_plural" and plural_idx >= 0:
                    plural_parts[plural_idx].append(val)
            else:
                section = None
        if obsolete or fuzzy:
            continue
        msgid = "".join(msgid_parts)
        if not msgid:
            continue
        if is_plural:
            if any("".join(p) != "" for p in plural_parts.values()):
                count += 1
        elif "".join(msgstr_parts) != "":
            count += 1
    return count


def validate_po(po_path: Path) -> tuple[bool, str]:
    res = subprocess.run(
        ["msgfmt", "-c", "-o", "/dev/null", str(po_path)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).strip().splitlines()
        return False, msg[0] if msg else f"exit {res.returncode}"
    return True, ""


def slim_po(po_path: Path) -> bool:
    """Drop untranslated/fuzzy/obsolete entries. Return False if deleted."""
    tmp = po_path.with_suffix(".po.slim.tmp")
    res = subprocess.run(
        [
            "msgattrib",
            "--translated",
            "--no-fuzzy",
            "--no-obsolete",
            "--no-wrap",
            "-o",
            str(tmp),
            str(po_path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        tmp.unlink(missing_ok=True)
        return True
    if (
        not tmp.is_file()
        or tmp.stat().st_size == 0
        or count_translated(tmp) == 0
    ):
        tmp.unlink(missing_ok=True)
        po_path.unlink(missing_ok=True)
        return False
    os.replace(tmp, po_path)
    return True


def _parse_po_blocks(text: str) -> list[tuple[int, int, list[str]]]:
    """Return 1-indexed (start_line, end_line, lines) for non-blank blocks."""
    raw_lines = text.replace("\r\n", "\n").splitlines()
    blocks: list[tuple[int, int, list[str]]] = []
    cur: list[str] = []
    start = 0
    for idx, line in enumerate(raw_lines, 1):
        if line.strip() == "":
            if cur:
                blocks.append((start, idx - 1, cur))
                cur = []
        else:
            if not cur:
                start = idx
            cur.append(line)
    if cur:
        blocks.append((start, len(raw_lines), cur))
    return blocks


def _block_msgid(lines: list[str]) -> str:
    msgid_parts: list[str] = []
    in_msgid = False
    for line in lines:
        if line.startswith("msgid "):
            msgid_parts = [_unescape_po(line[6:])]
            in_msgid = True
        elif in_msgid and line.startswith('"'):
            msgid_parts.append(_unescape_po(line))
        elif in_msgid:
            break
    return "".join(msgid_parts)


def _is_header_block(idx: int, lines: list[str]) -> bool:
    has_empty_msgid = 'msgid ""' in lines
    has_empty_msgstr = 'msgstr ""' in lines
    has_plural = any(ln.startswith("msgid_plural ") for ln in lines)
    if has_empty_msgid and has_empty_msgstr and not has_plural:
        if any("Content-Type:" in ln for ln in lines):
            return True
    return idx == 0 and _block_msgid(lines) == "" and not has_plural


def _extract_error_lines(stderr: str, po_path: Path) -> dict[int, str]:
    escaped = "|".join((re.escape(str(po_path)), re.escape(po_path.name)))
    pattern = re.compile(rf"^(?:{escaped}):(\d+):\s*(?!warning:)(.+)")
    found: dict[int, str] = {}
    for line in stderr.splitlines():
        match = pattern.match(line.strip())
        if match:
            found[int(match.group(1))] = match.group(2).strip()
    return found


def sanitize_po(
    po_path: Path, max_passes: int = 10
) -> tuple[bool, int, str]:
    """Strip individual entries rejected by msgfmt -c, keeping valid ones."""
    total_stripped = 0
    last_err = ""
    for _ in range(max_passes):
        res = subprocess.run(
            ["msgfmt", "-c", "-o", "/dev/null", str(po_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            return True, total_stripped, ""
        stderr = res.stderr or res.stdout
        lines_err = stderr.strip().splitlines()
        last_err = lines_err[0] if lines_err else f"exit {res.returncode}"
        err_map = _extract_error_lines(stderr, po_path)
        if not err_map:
            return False, total_stripped, last_err
        blocks = _parse_po_blocks(po_path.read_text(encoding="utf-8"))
        bad_indices: dict[int, str] = {}
        for ln, reason in sorted(err_map.items()):
            for idx, (start, end, _) in enumerate(blocks):
                if start <= ln <= end:
                    bad_indices.setdefault(idx, reason)
                    break
        if not bad_indices:
            return False, total_stripped, last_err
        if any(
            _is_header_block(idx, blocks[idx][2]) for idx in bad_indices
        ):
            return False, total_stripped, last_err
        for idx in sorted(bad_indices):
            start, _, blines = blocks[idx]
            snippet = _block_msgid(blines).replace("\n", "\\n")[:60]
            print(
                f"::warning file={po_path}::Stripped invalid PO entry "
                f"(line {start}, msgid={snippet!r}): {bad_indices[idx]}",
                file=sys.stderr,
            )
        kept = [
            "\n".join(b[2])
            for idx, b in enumerate(blocks)
            if idx not in bad_indices
        ]
        if not kept:
            return False, total_stripped, last_err
        po_path.write_text("\n\n".join(kept) + "\n", encoding="utf-8")
        total_stripped += len(bad_indices)
    return False, total_stripped, last_err


def read_previous_total(progress_path: Path) -> int:
    if not progress_path.is_file():
        return 0
    text = progress_path.read_text(encoding="utf-8")
    marker = re.search(r"<!--\s*total_translated:\s*(\d+)\s*-->", text)
    if marker:
        return int(marker.group(1))
    total = 0
    for line in text.splitlines():
        if not line.startswith("| `"):
            continue
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) >= 4:
            match = re.match(r"([\d,]+)/", cols[3])
            if match:
                total += int(match.group(1).replace(",", ""))
    return total


def write_progress(
    repo_root: Path,
    out_path: Path,
    locale_stats: list[tuple[str, int, int, int]],
    total_all: int,
    total_ui: int,
    total_core: int,
) -> None:
    lines = [
        "# Translation Progress / 翻译进度",
        "",
        "Auto-generated by `scripts/validate_translations.py`. ",
        "Contribute on [Crowdin]"
        "(https://crowdin.com/project/cataclysm-cleanwater-bomb).",
        "",
        f"- Total template strings: **{total_all:,}**",
        f"- Core (`core/*.pot`): **{total_core:,}**",
        f"- Engine & UI (`core/01_engine_ui.pot`): **{total_ui:,}**",
        "",
        "| Locale | Engine & UI | Core (6 files) | All (21 files) |",
        "| --- | ---: | ---: | ---: |",
    ]
    current_total = sum(row[3] for row in locale_stats)
    for loc, ui_c, core_c, all_c in sorted(
        locale_stats, key=lambda row: (-row[3], row[0])
    ):
        ui_pct = (100.0 * ui_c / total_ui) if total_ui else 0.0
        core_pct = (100.0 * core_c / total_core) if total_core else 0.0
        all_pct = (100.0 * all_c / total_all) if total_all else 0.0
        lines.append(
            f"| `{loc}` | {ui_c:,}/{total_ui:,} ({ui_pct:.1f}%) "
            f"| {core_c:,}/{total_core:,} ({core_pct:.1f}%) "
            f"| {all_c:,}/{total_all:,} ({all_pct:.1f}%) |"
        )
    lines.append("")
    lines.append(f"<!-- total_translated: {current_total} -->")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--slim", action="store_true")
    parser.add_argument("--sanitize-invalid", action="store_true")
    parser.add_argument("--prune-invalid", action="store_true")
    parser.add_argument("--write-progress", type=Path, default=None)
    parser.add_argument("--max-drop-pct", type=float, default=10.0)
    parser.add_argument("--allow-drop", action="store_true")
    args = parser.parse_args()

    repo_root: Path = args.repo_root
    tr_root = repo_root / "translations"
    if not tr_root.is_dir():
        print(f"ERROR: missing {tr_root}", file=sys.stderr)
        return 1

    manifest_path = repo_root / "sources" / "manifest.json"
    total_all = 0
    total_ui = 0
    total_core = 0
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        total_all = int(manifest.get("total_entries", 0))
        for item in manifest.get("files", []):
            p = str(item["path"])
            c = int(item["entries"])
            if p.startswith("core/"):
                total_core += c
            if p == "core/01_engine_ui.pot":
                total_ui = c

    invalid_count = 0
    sanitized_entries = 0
    slimmed_empty = 0
    locale_stats: list[tuple[str, int, int, int]] = []
    healthy_locales: set[str] = set()

    for locale_dir in sorted(p for p in tr_root.iterdir() if p.is_dir()):
        loc = locale_dir.name
        ui_c = 0
        core_c = 0
        all_c = 0
        for po_file in sorted(locale_dir.rglob("*.po")):
            if args.slim and not slim_po(po_file):
                slimmed_empty += 1
                continue
            if args.sanitize_invalid or args.prune_invalid:
                ok, stripped, detail = sanitize_po(po_file)
                sanitized_entries += stripped
            else:
                ok, detail = validate_po(po_file)
            if not ok:
                invalid_count += 1
                print(
                    f"::warning file={po_file}::Invalid PO ({detail})",
                    file=sys.stderr,
                )
                if args.prune_invalid:
                    po_file.unlink(missing_ok=True)
                continue
            c = count_translated(po_file)
            if args.slim and c == 0:
                po_file.unlink(missing_ok=True)
                slimmed_empty += 1
                continue
            all_c += c
            rel = po_file.relative_to(locale_dir).as_posix()
            if rel.startswith("core/"):
                core_c += c
            if rel == "core/01_engine_ui.po":
                ui_c = c
        if all_c > 0:
            healthy_locales.add(loc)
        locale_stats.append((loc, ui_c, core_c, all_c))

    missing = [
        loc
        for loc in REQUIRED_LOCALES
        if not (tr_root / loc / "core" / "01_engine_ui.po").is_file()
        or (tr_root / loc / "core" / "01_engine_ui.po").stat().st_size == 0
    ]
    if missing:
        print(
            f"ERROR: missing/empty core/01_engine_ui.po for: "
            f"{', '.join(missing)}",
            file=sys.stderr,
        )
        return 1
    if invalid_count > 0 and not args.prune_invalid:
        print(
            f"ERROR: found {invalid_count} invalid PO file(s)",
            file=sys.stderr,
        )
        return 1

    if args.write_progress is not None:
        current_total = sum(row[3] for row in locale_stats)
        previous_total = read_previous_total(args.write_progress)
        floor = previous_total * (1.0 - args.max_drop_pct / 100.0)
        if (
            previous_total > 0
            and not args.allow_drop
            and current_total < floor
        ):
            print(
                f"::error::Refusing translation drop from {previous_total} "
                f"to {current_total} (> {args.max_drop_pct:.1f}% drop)",
                file=sys.stderr,
            )
            return 1
        write_progress(
            repo_root,
            args.write_progress,
            locale_stats,
            total_all,
            total_ui,
            total_core,
        )

    print(
        f"OK: validated {len(healthy_locales)} locales "
        f"(sanitized_entries={sanitized_entries}, "
        f"pruned_invalid={invalid_count}, slimmed_empty={slimmed_empty})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
