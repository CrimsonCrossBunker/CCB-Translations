#!/usr/bin/env python3
"""Upload split PO translations to the 21 Crowdin files with parity checks.

Uses chunked PO uploads, cross-file round-robin LPT scheduling, and Retry-After
backoff to respect Crowdin's concurrency limits without dropping translations.
Reads CROWDIN_PROJECT_ID and CROWDIN_PERSONAL_TOKEN from environment variables
or an optional --creds env file. Never prints or logs API tokens.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import random
import sys
import time
import urllib.error
import urllib.request

from validate_translations import _unescape_po

API_BASE = "https://api.crowdin.com/api/v2"
LEGACY_FILE_ID = 6
LEGACY_FILE_PATH = "/lang/po/cataclysm-dda.pot"
LEGACY_DIRS = ((4, "/lang/po"), (2, "/lang"))
BACKOFF_STEPS = (10, 20, 40, 60, 90, 90, 90, 90)
PARITY_THRESHOLD = 98.0

LOCALE_TO_CROWDIN = {
    "ar": "ar",
    "cs": "cs",
    "da": "da",
    "de": "de",
    "el": "el",
    "es_AR": "es-AR",
    "es_ES": "es-ES",
    "fr": "fr",
    "hu": "hu",
    "id": "id",
    "is": "is",
    "it_IT": "it",
    "ja": "ja",
    "ko": "ko",
    "nb": "nb",
    "nl": "nl",
    "pl": "pl",
    "pt": "pt-PT",
    "pt_BR": "pt-BR",
    "ru": "ru",
    "sr": "sr",
    "tr": "tr",
    "uk_UA": "uk",
    "zh_CN": "zh-CN",
    "zh_TW": "zh-TW",
}


def log(msg: str) -> None:
    print(msg, flush=True)


def load_creds(creds_path: Path | None) -> tuple[str, str]:
    if creds_path is not None:
        env: dict[str, str] = {}
        for line in creds_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
        pid = env.get("CROWDIN_PROJECT_ID", "")
        token = env.get("CROWDIN_PERSONAL_TOKEN", "")
    else:
        pid = os.environ.get("CROWDIN_PROJECT_ID", "")
        token = os.environ.get("CROWDIN_PERSONAL_TOKEN", "")
    if not pid or not token:
        raise SystemExit(
            "ERROR: Missing CROWDIN_PROJECT_ID or CROWDIN_PERSONAL_TOKEN"
        )
    return pid, token


def _retry_delay(attempt: int, retry_after: str | None = None) -> float:
    if retry_after:
        try:
            return max(5.0, min(120.0, float(retry_after.strip())))
        except ValueError:
            pass
    base = BACKOFF_STEPS[min(attempt - 1, len(BACKOFF_STEPS) - 1)]
    return float(base) + random.uniform(0.5, 3.0)


def api_json(
    token: str,
    method: str,
    path: str,
    body: dict | list | None = None,
    retries: int = 8,
    timeout: int = 180,
) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            f"{API_BASE}{path}", data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")[:300]
            ra = err.headers.get("Retry-After") if err.headers else None
            if err.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(_retry_delay(attempt, ra))
                continue
            raise RuntimeError(f"HTTP {err.code} {method} {path}: {detail}")
        except Exception as exc:
            if attempt < retries:
                time.sleep(_retry_delay(attempt))
                continue
            raise RuntimeError(f"{method} {path} failed: {exc}")
    raise RuntimeError(f"Exhausted retries for {method} {path}")


def upload_storage_bytes(
    token: str, filename: str, payload: bytes, retries: int = 8
) -> int:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/octet-stream",
        "Crowdin-API-FileName": filename,
    }
    for attempt in range(1, retries + 1):
        time.sleep(0.3)
        req = urllib.request.Request(
            f"{API_BASE}/storages",
            data=payload,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                return int(body["data"]["id"])
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")[:300]
            ra = err.headers.get("Retry-After") if err.headers else None
            if err.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(_retry_delay(attempt, ra))
                continue
            raise RuntimeError(
                f"Storage HTTP {err.code} {filename}: {detail}"
            )
        except Exception as exc:
            if attempt < retries:
                time.sleep(_retry_delay(attempt))
                continue
            raise RuntimeError(f"Storage upload {filename} failed: {exc}")
    raise RuntimeError(f"Exhausted retries uploading {filename}")


def chunk_po_file(po_path: Path, max_entries: int = 5000) -> list[bytes]:
    text = po_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    header = ""
    entries: list[str] = []
    for raw in text.split("\n\n"):
        block = raw.strip()
        if not block:
            continue
        lines = block.splitlines()
        if not header and 'msgid ""' in lines and 'msgstr ""' in lines:
            header = block
            continue
        if any(ln.startswith("#~") for ln in lines):
            continue
        if any(ln.startswith("msgid ") for ln in lines):
            entries.append(block)
    if not header:
        header = (
            'msgid ""\n'
            'msgstr ""\n'
            '"Content-Type: text/plain; charset=UTF-8\\n"\n'
            '"Content-Transfer-Encoding: 8bit\\n"'
        )
    if not entries:
        return []
    chunks: list[bytes] = []
    for i in range(0, len(entries), max_entries):
        part = [header] + entries[i:i + max_entries]
        chunks.append(("\n\n".join(part) + "\n").encode("utf-8"))
    return chunks


def list_all_files(pid: str, token: str) -> list[dict]:
    resp = api_json(token, "GET", f"/projects/{pid}/files?limit=100")
    return [item["data"] for item in resp.get("data", [])]


def extract_split_files(all_files: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for d in all_files:
        p = d["path"]
        if p.startswith("/sources/") and p.endswith(".pot"):
            rel = p[len("/sources/"):-4] + ".po"
            out[rel] = d
    return out


def fetch_file_progress(pid: str, token: str, file_id: int) -> dict[str, int]:
    resp = api_json(
        token,
        "GET",
        f"/projects/{pid}/files/{file_id}/languages/progress?limit=50",
    )
    out: dict[str, int] = {}
    for item in resp.get("data", []):
        d = item["data"]
        out[d["languageId"]] = int(d["phrases"]["translated"])
    return out


def interleave_jobs(
    jobs: list[tuple[str, str, int, Path, int, int]],
) -> list[tuple[str, str, int, Path, int, int]]:
    by_file: dict[str, list[tuple[str, str, int, Path, int, int]]] = (
        defaultdict(list)
    )
    for job in jobs:
        by_file[job[0]].append(job)
    for rel in by_file:
        by_file[rel].sort(key=lambda j: -j[4])
    ordered_files = sorted(by_file.keys())
    result: list[tuple[str, str, int, Path, int, int]] = []
    idx = 0
    while True:
        added = False
        for rel in ordered_files:
            bucket = by_file[rel]
            if idx < len(bucket):
                result.append(bucket[idx])
                added = True
        if not added:
            break
        idx += 1
    return result


def accepted_export_patterns(rel: str) -> tuple[str, str]:
    parent = Path(rel).parent.as_posix()
    return (
        f"/translations/%locale_with_underscore%/{rel}",
        f"/translations/%locale_with_underscore%/{parent}/%file_name%.po",
    )


def ensure_export_patterns(
    pid: str,
    token: str,
    split_files: dict[str, dict],
    check_only: bool,
) -> None:
    patched = 0
    for rel, info in sorted(split_files.items()):
        accepted = accepted_export_patterns(rel)
        cur_pat = info.get("exportOptions", {}).get("exportPattern")
        if cur_pat in accepted:
            continue
        target_pat = accepted[0]
        if check_only:
            log(
                f"  Would patch exportPattern {rel}: "
                f"{cur_pat!r} -> {target_pat!r}"
            )
            patched += 1
            continue
        api_json(
            token,
            "PATCH",
            f"/projects/{pid}/files/{info['id']}",
            [
                {
                    "op": "replace",
                    "path": "/exportOptions/exportPattern",
                    "value": target_pat,
                }
            ],
        )
        log(f"  Patched exportPattern {rel} -> {target_pat}")
        patched += 1
    if patched == 0:
        log("All 21 split file exportPattern values already valid.")


def count_translated_pair(po_path: Path) -> tuple[int, int]:
    """Return (total_translated, non_equal_translated) for a PO file."""
    text = po_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    total = 0
    non_eq = 0
    for block in text.split("\n\n"):
        lines = [ln for ln in block.splitlines() if ln]
        if not lines or all(ln.startswith("#") for ln in lines):
            continue
        obsolete = False
        fuzzy = False
        is_plural = False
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
                "fuzzy" in line.split()
                or ",fuzzy" in line.replace(" ", "")
            ):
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
                total += 1
                non_eq += 1
        else:
            msgstr = "".join(msgstr_parts)
            if msgstr != "":
                total += 1
                if msgstr != msgid:
                    non_eq += 1
    return total, non_eq


def compute_local_counts(
    translations_dir: Path, split_files: dict[str, dict]
) -> tuple[dict[str, dict[str, int]], dict[str, int], dict[str, int]]:
    per_file_non_eq: dict[str, dict[str, int]] = {}
    pre_non_eq: dict[str, int] = {loc: 0 for loc in LOCALE_TO_CROWDIN}
    pre_all: dict[str, int] = {loc: 0 for loc in LOCALE_TO_CROWDIN}
    for rel in sorted(split_files):
        per_file_non_eq[rel] = {}
        for loc in sorted(LOCALE_TO_CROWDIN):
            po_path = translations_dir / loc / rel
            if not po_path.is_file():
                continue
            total, non_eq = count_translated_pair(po_path)
            per_file_non_eq[rel][loc] = non_eq
            pre_non_eq[loc] += non_eq
            pre_all[loc] += total
    return per_file_non_eq, pre_non_eq, pre_all


def finalize_legacy_cutover(
    pid: str, token: str, all_files: list[dict]
) -> None:
    log("=== Finalizing cutover: removing legacy File ID 6 and dirs ===")
    legacy_file = next(
        (d for d in all_files if int(d["id"]) == LEGACY_FILE_ID), None
    )
    if legacy_file is None:
        log(f"  Legacy file ID {LEGACY_FILE_ID} already absent.")
    elif legacy_file.get("path") != LEGACY_FILE_PATH:
        log(
            f"  Skipping ID {LEGACY_FILE_ID}: unexpected path "
            f"{legacy_file.get('path')!r}"
        )
        return
    else:
        try:
            api_json(
                token, "DELETE", f"/projects/{pid}/files/{LEGACY_FILE_ID}"
            )
            log(f"  Deleted legacy {LEGACY_FILE_PATH} (ID {LEGACY_FILE_ID})")
        except RuntimeError as exc:
            if "HTTP 404" in str(exc):
                log(
                    f"  Legacy file ID {LEGACY_FILE_ID} already absent "
                    "(deleted on prior attempt)."
                )
            else:
                raise

    for dir_id, label in LEGACY_DIRS:
        try:
            api_json(token, "DELETE", f"/projects/{pid}/directories/{dir_id}")
            log(f"  Deleted legacy dir {label} (ID {dir_id})")
        except RuntimeError as exc:
            if "HTTP 404" in str(exc):
                log(f"  Legacy dir {label} (ID {dir_id}) already absent.")
            else:
                log(f"  Legacy dir {label} delete note: {exc}")

    files_after = api_json(token, "GET", f"/projects/{pid}/files?limit=100")[
        "data"
    ]
    prog_after = api_json(
        token, "GET", f"/projects/{pid}/languages/progress?limit=50"
    )["data"]
    total_t = sum(p["data"]["phrases"]["translated"] for p in prog_after)
    zh_cn = next(
        (
            p["data"]["phrases"]
            for p in prog_after
            if p["data"]["languageId"] == "zh-CN"
        ),
        {"translated": 0, "total": 0},
    )
    log(
        f"POST-CUTOVER: files={len(files_after)}, "
        f"total_translated={total_t:,}, "
        f"zh-CN={zh_cn['translated']}/{zh_cn['total']}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--creds", type=Path, default=None)
    parser.add_argument(
        "--translations-dir", type=Path, default=Path("translations")
    )
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--max-entries", type=int, default=5000)
    parser.add_argument(
        "--parity-threshold", type=float, default=PARITY_THRESHOLD
    )
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--cutover-only", action="store_true")
    parser.add_argument("--delta-mode", action="store_true")
    parser.add_argument("--finalize-cutover", action="store_true")
    args = parser.parse_args()

    if args.delta_mode and args.finalize_cutover:
        log("ERROR: --delta-mode cannot be combined with --finalize-cutover")
        return 1
    if args.workers < 1 or args.workers > 10:
        log("ERROR: --workers must be between 1 and 10")
        return 1
    if args.max_entries < 100:
        log("ERROR: --max-entries must be >= 100")
        return 1
    if not args.translations_dir.is_dir():
        log(f"ERROR: missing translations dir {args.translations_dir}")
        return 1

    pid, token = load_creds(args.creds)
    all_files = list_all_files(pid, token)
    split_files = extract_split_files(all_files)
    log(f"Found {len(split_files)} /sources/**/*.pot files on Crowdin.")
    if len(split_files) != 21:
        log(f"ERROR: expected 21 split files, got {len(split_files)}")
        return 1

    ensure_export_patterns(pid, token, split_files, args.check_only)

    log("=== Computing local translated counts from split PO files ===")
    local_non_eq, pre_non_eq, pre_all = compute_local_counts(
        args.translations_dir, split_files
    )
    log(
        f"Local translated total across 25 locales: "
        f"{sum(pre_non_eq.values()):,} non-equal / "
        f"{sum(pre_all.values()):,} all"
    )

    log("=== Checking per-file, per-language Crowdin progress ===")
    live_progress: dict[str, dict[str, int]] = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {
            pool.submit(fetch_file_progress, pid, token, info["id"]): rel
            for rel, info in split_files.items()
        }
        for fut in as_completed(futs):
            rel = futs[fut]
            live_progress[rel] = fut.result()

    before_progress = {
        rel: dict(counts) for rel, counts in live_progress.items()
    }

    raw_jobs: list[tuple[str, str, int, Path, int, int]] = []
    for rel, info in sorted(split_files.items()):
        fid = int(info["id"])
        for loc, cid in sorted(LOCALE_TO_CROWDIN.items()):
            local_c = local_non_eq.get(rel, {}).get(loc, 0)
            if local_c <= 0:
                continue
            remote_c = live_progress.get(rel, {}).get(cid, 0)
            if args.delta_mode or remote_c < local_c:
                po_path = args.translations_dir / loc / rel
                raw_jobs.append((rel, cid, fid, po_path, local_c, remote_c))

    upload_jobs = interleave_jobs(raw_jobs)
    log(
        f"Pairs needing upload: {len(upload_jobs)} "
        f"(workers={args.workers}, max_entries={args.max_entries})"
    )

    if not args.check_only and not args.cutover_only and upload_jobs:

        def do_upload(job: tuple[str, str, int, Path, int, int]) -> str:
            rel, cid, fid, po_path, local_c, remote_c = job
            chunks = chunk_po_file(po_path, max_entries=args.max_entries)
            for idx, payload in enumerate(chunks, 1):
                fname = (
                    po_path.name
                    if len(chunks) == 1
                    else f"{po_path.stem}.part{idx}.po"
                )
                for attempt in range(1, 9):
                    try:
                        sid = upload_storage_bytes(token, fname, payload)
                        api_json(
                            token,
                            "POST",
                            f"/projects/{pid}/translations/{cid}",
                            {
                                "storageId": sid,
                                "fileId": fid,
                                "importEqSuggestions": False,
                                "autoApproveImported": False,
                                "translateHidden": False,
                            },
                            retries=3,
                            timeout=180,
                        )
                        break
                    except Exception:
                        if attempt >= 8:
                            raise
                        time.sleep(_retry_delay(attempt))
            return (
                f"{cid} {rel} ({remote_c} -> local {local_c}, "
                f"{len(chunks)} chunk(s))"
            )

        done = 0
        failed: list[str] = []
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(do_upload, j): j for j in upload_jobs}
            for fut in as_completed(futs):
                done += 1
                try:
                    msg = fut.result()
                    if (
                        done <= 10
                        or done % 10 == 0
                        or done == len(upload_jobs)
                    ):
                        elapsed = time.time() - t0
                        log(
                            f"  [{done}/{len(upload_jobs)} "
                            f"{elapsed:5.0f}s] Uploaded {msg}"
                        )
                except Exception as exc:
                    j = futs[fut]
                    err = f"{j[1]} {j[0]}: {exc}"
                    failed.append(err)
                    log(f"  ERROR [{done}/{len(upload_jobs)}] {err}")
        if failed:
            log(f"ERROR: {len(failed)} uploads failed")
            return 1

        wait_secs = 25 if args.delta_mode else 20
        log(
            f"=== Waiting {wait_secs}s for Crowdin index, "
            "then re-fetching progress ==="
        )
        time.sleep(wait_secs)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {
                pool.submit(fetch_file_progress, pid, token, info["id"]): rel
                for rel, info in split_files.items()
            }
            for fut in as_completed(futs):
                rel = futs[fut]
                live_progress[rel] = fut.result()

    if args.delta_mode:
        log("\n=== DELTA RECOVERY REPORT (21 Crowdin split files) ===")
        sum_before = 0
        sum_after = 0
        sum_delta = 0
        for loc, cid in sorted(LOCALE_TO_CROWDIN.items()):
            before = sum(
                before_progress[rel].get(cid, 0) for rel in split_files
            )
            after = sum(
                live_progress[rel].get(cid, 0) for rel in split_files
            )
            delta = int(pre_non_eq[loc])
            gained = after - before
            sum_before += before
            sum_after += after
            sum_delta += delta
            log(
                f"  {loc:6s} ({cid:5s}): {before:6d} -> {after:6d} "
                f"(+{gained:5d} / delta {delta:5d})"
            )
        log(
            f"TOTAL: {sum_before:,} -> {sum_after:,} "
            f"(+{sum_after - sum_before:,} / delta {sum_delta:,})"
        )
        return 0

    log(
        "\n=== PARITY REPORT "
        "(21 Crowdin split files vs local non-equal PO) ==="
    )
    all_ok = True
    sum_pre = 0
    sum_all = 0
    sum_new = 0
    for loc, cid in sorted(LOCALE_TO_CROWDIN.items()):
        pre = int(pre_non_eq[loc])
        loc_all = int(pre_all[loc])
        new = sum(live_progress[rel].get(cid, 0) for rel in split_files)
        pct = (100.0 * new / pre) if pre else 100.0
        sum_pre += pre
        sum_all += loc_all
        sum_new += new
        flag = "OK" if pct >= args.parity_threshold else "SHORT"
        if pct < args.parity_threshold:
            all_ok = False
        log(
            f"  {loc:6s} ({cid:5s}): {new:6d} / {pre:6d} "
            f"({pct:6.2f}%, all={loc_all:6d})  {flag}"
        )
    overall_pct = (100.0 * sum_new / sum_pre) if sum_pre else 100.0
    log(
        f"TOTAL: {sum_new:,} / {sum_pre:,} ({overall_pct:.2f}%, "
        f"all={sum_all:,})  all_ok={all_ok}"
    )
    if not all_ok:
        if args.finalize_cutover:
            log(
                "REFUSING cutover: one or more locales below "
                f"{args.parity_threshold:.1f}%"
            )
        return 2
    if args.finalize_cutover and not args.check_only:
        finalize_legacy_cutover(pid, token, all_files)
    return 0


if __name__ == "__main__":
    sys.exit(main())
