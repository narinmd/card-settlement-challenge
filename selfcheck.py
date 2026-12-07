#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selfcheck.py for the card settlement challenge.

Run it from your project root before you submit:

  python3 selfcheck.py                         # all checks
  python3 selfcheck.py --zip 09123456789       # all checks, then build 09123456789.zip
  python3 selfcheck.py --no-run --zip 09123456789   # skip running feeds, only package

--zip takes the team leader's registered mobile. The zip is built only when
TEAM.txt is valid and its first line is that same number.

Other options: --root DIR (project root, default: current folder),
--keep (keep the temporary output folders), --no-color.

What it checks: run.sh at the root, CRLF/BOM in scripts, forbidden folders and
files, project size, notes.md / AGENTS.md / CLAUDE.md, TEAM.txt (1 to 3
registered mobiles, one per line, English digits, leader first), tests/cases, then runs
samples/*-feed.json and tests/cases/*/feed.json through "bash run.sh FEED OUTDIR"
and compares result.json the way the grader does (exact keys, integers only,
ordered arrays), and checks index.html (no network resources, data-k/data-v
values equal to result.json, data-account rows, each rejected txId with its
Persian reason label in the same element or up to three levels above it).

Python 3.8+, standard library only. Linux, macOS, Git Bash and WSL.
Exit code: 0 = no errors (warnings allowed), 1 = at least one error, 2 = bad usage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter, namedtuple
from html.parser import HTMLParser

# ============================================================================
# BEGIN verbatim copy of the grader's canon.py (organizer/reference/canon.py),
# from "REASONS = (" up to the "__main__" block.
# KEEP IN SYNC: edit canon.py first, then paste the same lines here again.
# organizer/reference/test_selfcheck_sync.py fails when the two drift apart.
# ============================================================================
REASONS = (
    "duplicate",
    "conflict",
    "unknown_account",
    "invalid_amount",
    "insufficient_funds",
    "unknown_original",
    "refund_exceeds",
    "out_of_window",
)

# Fixed Persian labels for rejected reasons (HTML contract, H4). The student
# doc carries the same table verbatim.
REASON_FA = {
    "duplicate": "تکراری",
    "conflict": "تعارض شناسه",
    "unknown_account": "حساب ناشناس",
    "invalid_amount": "مبلغ نامعتبر",
    "insufficient_funds": "موجودی ناکافی",
    "unknown_original": "خرید مرجع نامعتبر",
    "refund_exceeds": "بیشتر از مانده خرید",
    "out_of_window": "خارج از مهلت",
}

# HTML contract: elements with data-k="<key>" data-v="<integer>".
HTML_KEYS = ("fees.collected", "totals.topup", "totals.purchase", "totals.refund", "rejected.count")
REASON_KEY_PREFIX = "reason."          # data-k="reason.<code>" data-v="<count>"
ACCOUNT_ATTR = "data-account"          # one element per account: data-account="<accountId>"
EMPTY_KEY = "empty"                    # data-k="empty" when txs is empty

TOP_KEYS = ("accounts", "fees", "applied", "rejected", "totals")
ACCOUNT_KEYS = ("accountId", "openingBalance", "balance", "feesPaid")
APPLIED_KEYS = ("txId", "type", "amount", "fee")
REJECTED_KEYS = ("txId", "reason")
FEES_KEYS = ("collected",)
TOTALS_KEYS = ("topup", "purchase", "refund")
TX_TYPES = ("topup", "purchase", "refund")

Mismatch = namedtuple("Mismatch", "kind path expected actual")
# kind is one of: missing_key, extra_key, type, value, length


def load_json(data):
    """Parse JSON text or bytes, stripping a UTF-8 BOM."""
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data).decode("utf-8-sig")
    elif data.startswith("\ufeff"):
        data = data[1:]
    return json.loads(data)


def _kind(x):
    if x is None:
        return "null"
    if isinstance(x, bool):
        return "bool"
    if isinstance(x, int):
        return "int"
    if isinstance(x, float):
        return "float"
    if isinstance(x, str):
        return "str"
    if isinstance(x, list):
        return "array"
    if isinstance(x, dict):
        return "object"
    return type(x).__name__


def canonicalize(obj, accept_int_floats=False, flags=None):
    """Deep copy with object keys sorted and arrays kept in order.

    Integer-valued floats are converted to int only when accept_int_floats is
    True; "float_in_output" is then added to the flags set (if given). Any
    other float, and every bool, is left as is so diff() reports it as a type
    mismatch.
    """
    k = _kind(obj)
    if k == "object":
        return {key: canonicalize(obj[key], accept_int_floats, flags) for key in sorted(obj)}
    if k == "array":
        return [canonicalize(v, accept_int_floats, flags) for v in obj]
    if k == "float" and accept_int_floats and obj == obj and obj not in (float("inf"), float("-inf")) \
            and float(obj).is_integer():
        if flags is not None:
            flags.add("float_in_output")
        return int(obj)
    return obj


def diff(expected, actual, limit=None, path="$"):
    """Strict structural diff. Returns a list of Mismatch, at most limit long."""
    out = []
    _diff(expected, actual, path, out, limit)
    return out


def _full(out, limit):
    return limit is not None and len(out) >= limit


def _diff(e, a, path, out, limit):
    if _full(out, limit):
        return
    ke, ka = _kind(e), _kind(a)
    if ke != ka:
        out.append(Mismatch("type", path, e, a))
        return
    if ke == "object":
        for key in sorted(e):
            if _full(out, limit):
                return
            if key not in a:
                out.append(Mismatch("missing_key", f"{path}.{key}", e[key], None))
            else:
                _diff(e[key], a[key], f"{path}.{key}", out, limit)
        for key in sorted(a):
            if _full(out, limit):
                return
            if key not in e:
                out.append(Mismatch("extra_key", f"{path}.{key}", None, a[key]))
        return
    if ke == "array":
        if len(e) != len(a):
            out.append(Mismatch("length", path, len(e), len(a)))
        for i, (x, y) in enumerate(zip(e, a)):
            if _full(out, limit):
                return
            _diff(x, y, f"{path}[{i}]", out, limit)
        return
    if e != a:
        out.append(Mismatch("value", path, e, a))


def equal(expected, actual):
    """True when diff() finds nothing (exact keys, ints only, ordered arrays)."""
    return not diff(expected, actual, limit=1)


def format_mismatch(m):
    return f"{m.kind} at {m.path}: expected {json.dumps(m.expected, ensure_ascii=False)}, " \
           f"got {json.dumps(m.actual, ensure_ascii=False)}"


def _is_int(x):
    return type(x) is int


def check_schema(result):
    """Shape problems against R15-R17 (exact keys, ints, reason codes)."""
    errs = []
    if not isinstance(result, dict):
        return ["$: result must be a JSON object"]

    def keys(obj, want, path):
        if not isinstance(obj, dict):
            errs.append(f"{path}: must be an object")
            return False
        got = set(obj)
        for k in want:
            if k not in got:
                errs.append(f"{path}: missing key {k!r}")
        for k in sorted(got - set(want)):
            errs.append(f"{path}: extra key {k!r}")
        return True

    def ints(obj, names, path):
        for k in names:
            if k in obj and not _is_int(obj[k]):
                errs.append(f"{path}.{k}: must be an integer, got {json.dumps(obj[k])}")

    keys(result, TOP_KEYS, "$")
    for i, row in enumerate(result.get("accounts", []) if isinstance(result.get("accounts"), list) else []):
        p = f"$.accounts[{i}]"
        if keys(row, ACCOUNT_KEYS, p):
            ints(row, ACCOUNT_KEYS[1:], p)
            if "accountId" in row and not isinstance(row["accountId"], str):
                errs.append(f"{p}.accountId: must be a string")
    for name in ("accounts", "applied", "rejected"):
        if name in result and not isinstance(result[name], list):
            errs.append(f"$.{name}: must be an array")
    for i, row in enumerate(result.get("applied", []) if isinstance(result.get("applied"), list) else []):
        p = f"$.applied[{i}]"
        if keys(row, APPLIED_KEYS, p):
            ints(row, ("amount", "fee"), p)
            if row.get("type") not in TX_TYPES:
                errs.append(f"{p}.type: must be one of {TX_TYPES}")
    for i, row in enumerate(result.get("rejected", []) if isinstance(result.get("rejected"), list) else []):
        p = f"$.rejected[{i}]"
        if keys(row, REJECTED_KEYS, p) and row.get("reason") not in REASONS:
            errs.append(f"{p}.reason: unknown reason {row.get('reason')!r}")
    if "fees" in result and keys(result["fees"], FEES_KEYS, "$.fees"):
        ints(result["fees"], FEES_KEYS, "$.fees")
    if "totals" in result and keys(result["totals"], TOTALS_KEYS, "$.totals"):
        ints(result["totals"], TOTALS_KEYS, "$.totals")
    return errs


def slice_result(result, account_ids, tx_prefix):
    """The per-case slice: the case's account rows plus applied/rejected rows
    whose txId starts with tx_prefix, relative order kept, nothing else."""
    ids = set(account_ids)

    def rows(name, pred):
        val = result.get(name) if isinstance(result, dict) else None
        if not isinstance(val, list):
            return []
        return [r for r in val if isinstance(r, dict) and pred(r)]

    def has_prefix(r):
        t = r.get("txId")
        return isinstance(t, str) and t.startswith(tx_prefix)

    return {
        "accounts": rows("accounts", lambda r: r.get("accountId") in ids),
        "applied": rows("applied", has_prefix),
        "rejected": rows("rejected", has_prefix),
    }


def _multiset(rows):
    return Counter(json.dumps(r, sort_keys=True) for r in rows)


def score_slice(expected, actual, account_ids, tx_prefix):
    """1.0 if the slices are equal, 0.5 if every list matches as a multiset but
    at least one is in the wrong order, else 0.0. Extra keys inside rows are
    dropped before comparing (the grader flags them separately)."""
    es = slice_result(expected, account_ids, tx_prefix)
    as_ = slice_result(actual, account_ids, tx_prefix)
    keysets = {"accounts": ACCOUNT_KEYS, "applied": APPLIED_KEYS, "rejected": REJECTED_KEYS}
    for name, ks in keysets.items():
        as_[name] = [{k: r[k] for k in r if k in ks} for r in as_[name]]
    if equal(es, as_):
        return 1.0
    for name in keysets:
        # json.dumps keeps types apart: 1 -> "1", 1.0 -> "1.0", true -> "true"
        if _multiset(es[name]) != _multiset(as_[name]):
            return 0.0
    return 0.5


# ---- text normalization for the HTML check ---------------------------------
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_digits(text):
    """Persian/Arabic digits -> ASCII and remove the separators , \u066c \u066b.
    Collapsing spaces inside numbers is left to the caller."""
    return text.translate(_DIGITS).replace(",", "").replace("\u066c", "").replace("\u066b", "")


def normalize_fa(text):
    """For label matching: ي->ی, ك->ک, drop ZWNJ/ZWJ, collapse whitespace."""
    t = text.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")
    t = t.replace("\u200c", "").replace("\u200d", "")
    return " ".join(t.split())
# ============================================================================
# END copy of canon.py
# ============================================================================

MAX_ZIP_MB = 10
WARN_MB = 8
FIRST_TIMEOUT = 120
LATER_TIMEOUT = 30
TEST_SH_TIMEOUT = 120
MIN_CASES, MAX_CASES = 3, 20
MAX_CASE_TXS, MAX_CASE_BYTES = 200, 100 * 1024
NOTES_MAX_LINES = 40
TEAM_FILE = "TEAM.txt"
MAX_TEAM = 3
NOTES_HEADINGS = ("چطور درستی را چک کردم", "یک تصمیم و دلیلش", "چه چیزی ناقص مانده")
AGENT_LOG_MAX = 5 * 1024 * 1024
OUTPUT_CAP = 64 * 1024

# Folders that must not be in the zip (build outputs, dependencies, envs).
FORBIDDEN_DIRS = ("node_modules", "venv", ".venv", "target", "bin", "obj", "dist", "build")
# Caches and OS junk: silently left out of the zip.
JUNK_DIRS = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle",
             "__MACOSX", ".selfcheck", ".idea", ".vscode")
JUNK_FILES = (".DS_Store", "Thumbs.db", "desktop.ini")
ENV_OK_SUFFIXES = (".example", ".sample", ".template")
# Note: [0-9], not \d, because \d also matches Persian digits in Python.
MOBILE_RE = re.compile(r"^09[0-9]{9}$")
SUBMISSION_ZIP_RE = re.compile(r"^09[0-9]{9}\.zip(\.part)?$", re.IGNORECASE)
SCRIPT_NAMES = ("Makefile", "gradlew", "mvnw")
SECRET_RES = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
)
EMPTY_CASE = "empty"
SHUFFLE_TZ = "Pacific/Kiritimati"

KIND_FA = {
    "missing_key": "این کلید در خروجی نیست",
    "extra_key": "کلید اضافه",
    "type": "نوع مقدار فرق دارد",
    "value": "مقدار فرق دارد",
    "length": "تعداد عضوها فرق دارد",
}


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------
class Report:
    def __init__(self, color):
        self.color = color
        self.errors = 0
        self.warnings = 0

    def _c(self, code, text):
        return "\033[%sm%s\033[0m" % (code, text) if self.color else text

    def section(self, title):
        print()
        print(self._c("1", "== " + title))

    def ok(self, msg):
        print(self._c("32", "[ OK ] ") + msg)

    def warn(self, msg):
        self.warnings += 1
        print(self._c("33", "[WARN] ") + msg)

    def fail(self, msg):
        self.errors += 1
        print(self._c("31", "[FAIL] ") + msg)

    def info(self, msg):
        print("       " + msg)

    def lines(self, items, limit=5):
        items = list(items)
        for x in items[:limit]:
            print("         - " + x)
        if len(items) > limit:
            print("         - ... و %d مورد دیگر" % (len(items) - limit))


def short(value, n=80):
    s = json.dumps(value, ensure_ascii=False)
    return s if len(s) <= n else s[: n - 3] + "..."


def fmt_mismatch(m):
    if m.kind == "missing_key":
        return "%s: %s (انتظار %s)" % (m.path, KIND_FA[m.kind], short(m.expected))
    if m.kind == "extra_key":
        return "%s: %s (در خروجی %s)" % (m.path, KIND_FA[m.kind], short(m.actual))
    return "%s: %s (انتظار %s، خروجی %s)" % (m.path, KIND_FA[m.kind], short(m.expected), short(m.actual))


def tail(text, n=12):
    rows = [r for r in text.replace("\r", "").split("\n") if r.strip()]
    return rows[-n:]


def mb(n):
    return "%.1f" % (n / (1024 * 1024))


def posix(path):
    """Paths handed to bash: forward slashes also on native Windows Python."""
    return os.path.abspath(path).replace("\\", "/")


# ---------------------------------------------------------------------------
# project scan
# ---------------------------------------------------------------------------
def is_env_file(name):
    if name != ".env" and not name.startswith(".env."):
        return False
    return not name.endswith(ENV_OK_SUFFIXES)


class Scan:
    """One walk over the project: what goes into the zip and what does not."""

    def __init__(self, root):
        self.root = root
        self.files = []          # (rel, full, size) that go into the zip
        self.forbidden = []      # rel dirs left out (dependencies / build output / venv)
        self.junk = []           # rel dirs/files left out silently
        self.env_files = []      # rel .env files left out
        self.symlinks = []       # rel symlinks left out
        self.old_zips = []       # earlier <mobile>.zip files left out
        self._walk()

    def _walk(self):
        root = self.root
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            rel_dir = os.path.relpath(dirpath, root)
            rel_dir = "" if rel_dir == "." else rel_dir
            keep = []
            for d in sorted(dirnames):
                full = os.path.join(dirpath, d)
                rel = os.path.join(rel_dir, d)
                if os.path.islink(full):
                    self.symlinks.append(rel)
                elif d in FORBIDDEN_DIRS or os.path.isfile(os.path.join(full, "pyvenv.cfg")):
                    self.forbidden.append(rel)
                elif d in JUNK_DIRS:
                    self.junk.append(rel)
                else:
                    keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                full = os.path.join(dirpath, f)
                rel = os.path.join(rel_dir, f)
                if os.path.islink(full):
                    self.symlinks.append(rel)
                elif f in JUNK_FILES:
                    self.junk.append(rel)
                elif is_env_file(f):
                    self.env_files.append(rel)
                elif SUBMISSION_ZIP_RE.match(f):
                    self.old_zips.append(rel)
                else:
                    try:
                        size = os.path.getsize(full)
                    except OSError:
                        continue
                    self.files.append((rel, full, size))

    def total(self):
        return sum(s for _, _, s in self.files)

    def under(self, prefix):
        prefix = prefix.rstrip("/\\") + os.sep
        return [(r, f, s) for r, f, s in self.files if r.startswith(prefix)]


def snapshot(root):
    """rel path -> (size, mtime) for change detection; skips .git and big trees."""
    snap = {}
    skip = set(FORBIDDEN_DIRS) | {".git"} | set(JUNK_DIRS) - {"__pycache__"}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for f in filenames:
            full = os.path.join(dirpath, f)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            snap[os.path.relpath(full, root)] = (st.st_size, st.st_mtime_ns)
    return snap


# ---------------------------------------------------------------------------
# checks: structure
# ---------------------------------------------------------------------------
def check_entry(root, scan, rep):
    """Returns (kind, cwd) to run, or None."""
    rep.section("نقطه شروع (run.sh)")
    if os.path.isfile(os.path.join(root, "run.sh")):
        rep.ok("run.sh در ریشه پروژه هست.")
        return ("bash", root), True
    nested = [r for r, _, _ in scan.files
              if os.path.basename(r) == "run.sh" and r.count(os.sep) <= 2]
    if nested:
        rep.fail("run.sh در ریشه پروژه نیست. پیدا شد در: %s" % nested[0])
        rep.info("run.sh باید کنار پوشه‌های پروژه باشد، نه داخل یک پوشه. داور آن را جابه‌جا می‌کند ولی امتیاز کم می‌شود.")
        return ("bash", os.path.join(root, os.path.dirname(nested[0]))), False
    mk = os.path.join(root, "Makefile")
    if os.path.isfile(mk):
        try:
            text = open(mk, encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        if re.search(r"^run\s*:", text, re.M):
            rep.warn("run.sh نیست و Makefile (هدف run) استفاده می‌شود. run.sh روش اصلی است.")
            return ("make", root), True
    if os.path.isfile(os.path.join(root, "run.ps1")):
        rep.warn("run.sh نیست و run.ps1 استفاده می‌شود. run.sh روش اصلی است.")
        return ("pwsh", root), True
    rep.fail("run.sh در ریشه پروژه نیست. داور بدون آن هیچ ورودی‌ای را اجرا نمی‌کند.")
    return None, False


def is_script(rel, full):
    name = os.path.basename(rel)
    if name.endswith(".sh") or name in SCRIPT_NAMES:
        return True
    try:
        with open(full, "rb") as f:
            head = f.read(5)
    except OSError:
        return False
    return head.startswith(b"#!") or head.startswith(b"\xef\xbb\xbf#!")


def check_line_endings(scan, rep):
    rep.section("پایان خط و BOM در اسکریپت‌ها")
    bad = 0
    for rel, full, size in scan.files:
        if size > 2 * 1024 * 1024 or rel.split(os.sep)[0] == ".git" or not is_script(rel, full):
            continue
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if data.startswith(b"\xef\xbb\xbf"):
            bad += 1
            rep.fail("%s با BOM شروع می‌شود. آن را بدون BOM (UTF-8 ساده) ذخیره کنید." % rel)
        if b"\r\n" in data:
            bad += 1
            rep.fail("%s پایان خط ویندوزی (CRLF) دارد. آن را به LF تبدیل کنید، مثلا با: sed -i 's/\\r$//' %s"
                     % (rel, rel.replace(os.sep, "/")))
    if not bad:
        rep.ok("اسکریپت‌ها CRLF یا BOM ندارند.")


def check_hygiene(scan, rep):
    rep.section("پوشه‌ها و فایل‌های ممنوع، حجم")
    if scan.forbidden:
        rep.warn("این پوشه‌ها نباید در zip باشند و موقع ساخت zip کنار گذاشته می‌شوند:")
        rep.lines(scan.forbidden, 10)
        rep.info("اگر run.sh به چیزی داخل این پوشه‌ها نیاز دارد، آن را در setup.sh بسازید.")
    if scan.env_files:
        rep.warn("فایل .env نباید در zip باشد (ممکن است کلید یا رمز داشته باشد). کنار گذاشته می‌شود:")
        rep.lines(scan.env_files)
    if scan.symlinks:
        rep.warn("لینک نمادین (symlink) در zip پذیرفته نمی‌شود و کنار گذاشته می‌شود:")
        rep.lines(scan.symlinks)
    secrets = []
    for rel, full, size in scan.files:
        if size > 1024 * 1024 or rel.split(os.sep)[0] == ".git":
            continue
        try:
            with open(full, "rb") as f:
                text = f.read().decode("utf-8", "ignore")
        except OSError:
            continue
        if any(p.search(text) for p in SECRET_RES):
            secrets.append(rel)
    if secrets:
        rep.warn("این فایل‌ها چیزی شبیه کلید API دارند. کلید را پاک کنید و آن را باطل کنید:")
        rep.lines(secrets)
    alog = scan.under("agent-log")
    if alog and sum(s for _, _, s in alog) > AGENT_LOG_MAX:
        rep.warn("پوشه agent-log بیشتر از 5 مگابایت است. فقط بخش مهمش را نگه دارید.")
    total = scan.total()
    if total > WARN_MB * 1024 * 1024:
        rep.warn("حجم فایل‌هایی که در zip می‌روند %s مگابایت است. سقف zip %d مگابایت است. فایل‌های بزرگ و غیرضروری را حذف کنید."
                 % (mb(total), MAX_ZIP_MB))
    else:
        rep.ok("حجم فایل‌هایی که در zip می‌روند: %s مگابایت." % mb(total))
    if not (scan.forbidden or scan.env_files or scan.symlinks or secrets):
        rep.ok("پوشه یا فایل ممنوعی پیدا نشد.")


def check_docs(root, rep):
    rep.section("notes.md و AGENTS.md / CLAUDE.md")
    names = os.listdir(root)
    lower = {n.lower(): n for n in names}
    agent = [n for n in ("AGENTS.md", "CLAUDE.md") if n in names]
    if agent:
        rep.ok("%s هست." % " و ".join(agent))
    elif "agents.md" in lower or "claude.md" in lower:
        rep.warn("نام فایل باید دقیقا AGENTS.md یا CLAUDE.md باشد. پیدا شد: %s"
                 % (lower.get("agents.md") or lower.get("claude.md")))
    else:
        rep.fail("AGENTS.md یا CLAUDE.md در ریشه پروژه نیست. یکی از این دو لازم است.")
    path = os.path.join(root, "notes.md")
    if not os.path.isfile(path):
        rep.fail("notes.md در ریشه پروژه نیست.")
        return
    try:
        text = open(path, encoding="utf-8-sig").read()
    except (OSError, UnicodeDecodeError):
        rep.fail("notes.md با UTF-8 خوانده نشد.")
        return
    rows = text.replace("\r", "").rstrip("\n").split("\n")
    problems = 0
    if len(rows) > NOTES_MAX_LINES:
        problems += 1
        rep.warn("notes.md %d خط است. حداکثر %d خط." % (len(rows), NOTES_MAX_LINES))
    norm_rows = [normalize_fa(r) for r in rows]
    for h in NOTES_HEADINGS:
        if not any(normalize_fa(h) in r for r in norm_rows):
            problems += 1
            rep.warn("عنوان این بخش در notes.md پیدا نشد: %s" % h)
    if not problems:
        rep.ok("notes.md هست و هر سه بخش را دارد.")


def check_team(root, rep, leader=None):
    """TEAM.txt at the project root: 1 to 3 registered mobiles, one per line,
    English digits, leader first. leader: the --zip number, if given.
    Returns the member list, or None when the file is missing or invalid."""
    rep.section("TEAM.txt")
    path = os.path.join(root, TEAM_FILE)
    if not os.path.isfile(path):
        near = [n for n in sorted(os.listdir(root))
                if n.lower() in ("team.txt", "team", "team.txt.txt", "team.md", "team.text")]
        if near:
            rep.fail("اسم فایل باید دقیقا TEAM.txt باشد (با حروف بزرگ و پسوند .txt). پیدا شد: %s" % near[0])
        else:
            rep.fail("TEAM.txt در ریشه پروژه نیست. حتی تیم یک‌نفره هم آن را لازم دارد.")
        rep.info("در هر خط شماره موبایل ثبت‌نامی یکی از اعضا را با رقم انگلیسی بنویسید، اول شماره سرگروه.")
        return None
    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        rep.fail("TEAM.txt با UTF-8 خوانده نشد.")
        return None
    members, problems = [], []
    for n, raw in enumerate(text.replace("\r", "").split("\n"), 1):
        line = raw.strip()
        if not line:
            continue
        if MOBILE_RE.match(line):
            members.append(line)
            continue
        fixed = re.sub(r"[\s\-()]", "", line.translate(_FA_DIGITS))
        if MOBILE_RE.match(fixed):
            problems.append("خط %d: شماره را با رقم انگلیسی و بدون فاصله یا خط تیره بنویسید: %s" % (n, fixed))
        else:
            problems.append("خط %d شماره موبایل نیست: %s. در هر خط فقط یک شماره بنویسید: 11 رقم انگلیسی که با 09 شروع شود."
                            % (n, short(line, 40)))
    if not members and not problems:
        problems.append("TEAM.txt خالی است.")
    if len(members) > MAX_TEAM:
        problems.append("تیم حداکثر %d نفر است، ولی TEAM.txt %d شماره دارد." % (MAX_TEAM, len(members)))
    dups = sorted(m for m, c in Counter(members).items() if c > 1)
    if dups:
        problems.append("این شماره بیش از یک بار آمده: %s" % ", ".join(dups))
    if leader is not None and members and members[0] != leader:
        problems.append("خط اول TEAM.txt (%s) باید شماره سرگروه باشد، همان شماره‌ای که به --zip دادید (%s)."
                        % (members[0], leader))
    if problems:
        rep.fail("TEAM.txt درست نیست:")
        rep.lines(problems, 8)
        return None
    rep.ok("TEAM.txt: تیم %d نفره، سرگروه %s." % (len(members), members[0]))
    if leader is None:
        rep.info("zip را با شماره سرگروه بسازید: python3 selfcheck.py --zip %s" % members[0])
    return members


# ---------------------------------------------------------------------------
# feeds
# ---------------------------------------------------------------------------
Case = namedtuple("Case", "name kind feed expected env note")
# kind: sample | fixture | shuffle | empty;  feed/expected are parsed objects


def read_json_file(path):
    with open(path, "rb") as f:
        return load_json(f.read())


def find_samples(root, script_dir):
    for d in (os.path.join(root, "samples"), os.path.join(script_dir, "samples")):
        if os.path.isdir(d) and any(n.endswith("-feed.json") for n in os.listdir(d)):
            return d
    return None


def load_samples(sdir, rep):
    cases = []
    for name in sorted(os.listdir(sdir)):
        if not name.endswith("-feed.json"):
            continue
        base = name[: -len("-feed.json")]
        exp_path = os.path.join(sdir, base + "-expected.json")
        try:
            feed = read_json_file(os.path.join(sdir, name))
            exp = read_json_file(exp_path)
        except (OSError, ValueError) as e:
            rep.fail("نمونه %s خوانده نشد: %s" % (base, e))
            continue
        cases.append(Case("samples/" + base, "sample", feed, exp, None, None))
    return cases


def validate_fixture(name, feed, exp, feed_bytes):
    """Problems that make a fixture invalid for the grader (before running)."""
    probs = []
    if feed_bytes > MAX_CASE_BYTES:
        probs.append("feed.json بیشتر از 100 کیلوبایت است")
    if not isinstance(feed, dict) or not isinstance(feed.get("txs"), list) \
            or not isinstance(feed.get("accounts"), list):
        probs.append("feed.json باید شیئی با accounts و txs باشد")
        return probs
    if len(feed["txs"]) > MAX_CASE_TXS:
        probs.append("بیشتر از %d تراکنش دارد (%d)" % (MAX_CASE_TXS, len(feed["txs"])))
    if exp is None:
        return probs
    errs = check_schema(exp)
    if errs:
        probs.append("expected.json قالب درستی ندارد: " + errs[0])
        return probs
    if len(exp["applied"]) + len(exp["rejected"]) != len(feed["txs"]):
        probs.append("در expected.json تعداد applied + rejected با تعداد txs برابر نیست")
    ids = sorted(a.get("accountId") for a in feed["accounts"] if isinstance(a, dict)
                 and isinstance(a.get("accountId"), str))
    if [a["accountId"] for a in exp["accounts"]] != ids:
        probs.append("در expected.json حساب‌ها باید همه حساب‌های ورودی باشند، مرتب‌شده با accountId")
    return probs


def load_fixtures(root, rep):
    rep.section("آزمون‌های خودتان (tests/cases)")
    base = os.path.join(root, "tests", "cases")
    if not os.path.isdir(base):
        rep.fail("پوشه tests/cases نیست. دست‌کم %d آزمون لازم است: tests/cases/<نام>/feed.json و expected.json"
                 % MIN_CASES)
        return []
    dirs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    if len(dirs) < MIN_CASES:
        rep.fail("%d آزمون پیدا شد. دست‌کم %d آزمون لازم است." % (len(dirs), MIN_CASES))
    elif len(dirs) > MAX_CASES:
        rep.fail("%d آزمون پیدا شد. حداکثر %d آزمون خوانده می‌شود." % (len(dirs), MAX_CASES))
    else:
        rep.ok("%d آزمون پیدا شد." % len(dirs))
    cases = []
    for d in dirs[:MAX_CASES]:
        fp = os.path.join(base, d, "feed.json")
        ep = os.path.join(base, d, "expected.json")
        label = "tests/cases/" + d
        if not os.path.isfile(fp):
            rep.fail("%s: feed.json نیست." % label)
            continue
        try:
            feed = read_json_file(fp)
        except (OSError, ValueError) as e:
            rep.fail("%s: feed.json خوانده نشد: %s" % (label, e))
            continue
        exp = None
        if not os.path.isfile(ep):
            rep.fail("%s: expected.json نیست." % label)
        else:
            try:
                exp = read_json_file(ep)
            except (OSError, ValueError) as e:
                rep.fail("%s: expected.json خوانده نشد: %s" % (label, e))
        probs = validate_fixture(label, feed, exp, os.path.getsize(fp))
        if probs:
            rep.fail("%s نامعتبر است:" % label)
            rep.lines(probs)
            if exp is not None and any(p.startswith("expected.json قالب") for p in probs):
                exp = None
        cases.append(Case(label, "fixture", feed, exp, None, None))
    return cases


def empty_expected(feed):
    accounts = sorted((a for a in feed.get("accounts", []) if isinstance(a, dict)),
                      key=lambda a: a.get("accountId", ""))
    return {
        "accounts": [{"accountId": a["accountId"], "openingBalance": a["openingBalance"],
                      "balance": a["openingBalance"], "feesPaid": 0} for a in accounts],
        "fees": {"collected": 0},
        "applied": [],
        "rejected": [],
        "totals": {"topup": 0, "purchase": 0, "refund": 0},
    }


def derived_cases(samples):
    """A reversed-rows + other-TZ copy of one sample, and an empty-txs feed."""
    out = []
    if not samples:
        return out
    pick = next((c for c in samples if c.name.endswith("rules-tour")), samples[-1])
    feed = dict(pick.feed)
    feed["txs"] = list(reversed(pick.feed.get("txs", [])))
    out.append(Case(pick.name + " (ردیف‌ها برعکس، TZ=%s)" % SHUFFLE_TZ, "shuffle", feed,
                    pick.expected, {"TZ": SHUFFLE_TZ}, None))
    efeed = {k: v for k, v in samples[0].feed.items() if k != "txs"}
    efeed["txs"] = []
    out.append(Case("ورودی بدون تراکنش (txs خالی)", EMPTY_CASE, efeed, empty_expected(efeed), None, None))
    return out


# ---------------------------------------------------------------------------
# running
# ---------------------------------------------------------------------------
RunResult = namedtuple("RunResult", "status code output secs")
# status: ok | timeout | notfound


def run_cmd(cmd, cwd, timeout, env_extra=None):
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if sys.platform != "darwin":
        env["LANG"] = "C.UTF-8"
    if env_extra:
        env.update(env_extra)
    kw = {}
    if os.name == "posix":
        kw["start_new_session"] = True
    elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    t0 = time.monotonic()
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    except OSError as e:
        return RunResult("notfound", None, str(e), 0.0)
    status = "ok"
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        status = "timeout"
        try:
            if os.name == "posix":
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except OSError:
            pass
        try:
            out, _ = p.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out = b""
    secs = time.monotonic() - t0
    text = (out or b"")[-OUTPUT_CAP:].decode("utf-8", "replace")
    return RunResult(status, p.returncode, text, secs)


def entry_cmd(kind, feed, outdir):
    f, o = posix(feed), posix(outdir)
    if kind == "bash":
        return ["bash", "run.sh", f, o]
    if kind == "make":
        return ["make", "-s", "run", "FEED=" + f, "OUT=" + o]
    return ["pwsh", "-File", "run.ps1", f, o]


def outdir_digest(outdir):
    """Hash of everything in outdir except result.json (the page and its assets)."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(outdir):
        dirnames.sort()
        for f in sorted(filenames):
            full = os.path.join(dirpath, f)
            rel = os.path.relpath(full, outdir)
            if rel == "result.json":
                continue
            h.update(rel.encode("utf-8", "replace") + b"\0")
            try:
                with open(full, "rb") as fh:
                    h.update(fh.read())
            except OSError:
                pass
    return h.hexdigest()


def compare_result(case, outdir, rep):
    """Returns the parsed result (or None) after printing the comparison."""
    path = os.path.join(outdir, "result.json")
    if not os.path.isfile(path):
        rep.fail("%s: فایل result.json در outdir ساخته نشد." % case.name)
        return None
    with open(path, "rb") as f:
        raw = f.read()
    try:
        actual = load_json(raw)
    except ValueError as e:
        rep.fail("%s: result.json یک JSON معتبر نیست: %s" % (case.name, e))
        return None
    if raw.startswith(b"\xef\xbb\xbf"):
        rep.warn("%s: result.json با BOM شروع می‌شود. داور آن را می‌پذیرد ولی بهتر است بدون BOM بنویسید." % case.name)
    if case.expected is None:
        errs = check_schema(actual)
        if errs:
            rep.fail("%s: قالب result.json درست نیست:" % case.name)
            rep.lines(errs)
        else:
            rep.warn("%s: اجرا شد ولی expected معتبری برای مقایسه نیست." % case.name)
        return actual
    ms = diff(canonicalize(case.expected), canonicalize(actual))
    if not ms:
        return actual
    rep.fail("%s: خروجی با expected فرق دارد (%d اختلاف):" % (case.name, len(ms)))
    rep.lines([fmt_mismatch(m) for m in ms], 6)
    hints = []
    if any(m.kind == "type" and isinstance(m.actual, float) for m in ms):
        hints.append("همه عددها باید صحیح باشند، مثلا 1500 نه 1500.0.")
    if any(m.kind == "extra_key" for m in ms):
        hints.append("کلید اضافه مجاز نیست. فقط کلیدهای گفته‌شده در صورت مسئله را بنویسید.")
    if case.kind == "fixture":
        hints.append("این آزمون خودتان است: یا کد اشتباه است یا expected.json.")
    if case.kind == "shuffle":
        hints.append("خروجی نباید به ترتیب ردیف‌های فایل یا منطقه زمانی سیستم بستگی داشته باشد. ترتیب پردازش فقط از لحظه at و بعد txId می‌آید.")
    for h in hints:
        rep.info(h)
    return actual


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------
RESOURCE_ATTRS = {
    "img": ("src", "srcset"), "source": ("src", "srcset"), "iframe": ("src",),
    "video": ("src", "poster"), "audio": ("src",), "embed": ("src",), "object": ("data",),
    "input": ("src",), "track": ("src",), "image": ("href", "xlink:href"), "use": ("href", "xlink:href"),
}
LINK_LOAD_RELS = ("stylesheet", "preload", "modulepreload", "icon", "shortcut", "prefetch",
                  "preconnect", "dns-prefetch", "manifest", "apple-touch-icon")
CSS_URL_RE = re.compile(r"url\(\s*['\"]?\s*(?:https?:)?//", re.I)
CSS_IMPORT_RE = re.compile(r"@import\s+(?:url\()?\s*['\"]?\s*(?:https?:)?//", re.I)
JS_IMPORT_RE = re.compile(r"\bimport\s*(?:\(\s*|[^'\";]*?\bfrom\s*)['\"](?:https?:)?//", re.I)
JS_FETCH_RE = re.compile(r"\bfetch\s*\(|\bXMLHttpRequest\b")


def is_external(url):
    u = (url or "").strip().lower()
    return u.startswith(("http://", "https://", "//"))


def srcset_urls(value):
    return [part.strip().split(" ")[0] for part in (value or "").split(",") if part.strip()]


class PageScan(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.keys = []           # (data-k, data-v)
        self.accounts = []       # data-account values
        self.external = []       # "<tag attr=url>"
        self.local_refs = []     # relative asset paths (script src, stylesheet href, img src)
        self.scripts = 0
        self.text = []
        self.css = []
        self.js = []
        self._raw = None

    def handle_starttag(self, tag, attrs):
        a = {}
        for k, v in attrs:
            a[k.lower()] = v if v is not None else ""
        if "data-k" in a:
            self.keys.append((a["data-k"].strip(), a.get("data-v")))
        if "data-account" in a:
            self.accounts.append(a["data-account"])
        if a.get("style"):
            self.css.append(a["style"])
        if tag == "script":
            self.scripts += 1
            self._raw = "script"
            src = a.get("src")
            if src:
                self._ref(tag, "src", src)
        elif tag == "style":
            self._raw = "style"
        elif tag == "link":
            rels = (a.get("rel") or "").lower().split()
            href = a.get("href")
            if href and any(r in LINK_LOAD_RELS for r in rels):
                self._ref(tag, "href", href)
        for attr in RESOURCE_ATTRS.get(tag, ()):
            val = a.get(attr)
            if not val:
                continue
            urls = srcset_urls(val) if attr == "srcset" else [val]
            for u in urls:
                self._ref(tag, attr, u, local=(tag == "img" and attr == "src"))

    def _ref(self, tag, attr, url, local=True):
        u = url.strip()
        if is_external(u):
            self.external.append("<%s %s=%s>" % (tag, attr, u))
        elif local and not u.lower().startswith(("data:", "blob:", "#", "about:", "javascript:")):
            self.local_refs.append(u)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in ("script", "style"):
            self._raw = None

    def handle_endtag(self, tag):
        if tag == self._raw:
            self._raw = None

    def handle_data(self, data):
        if self._raw == "script":
            self.js.append(data)
        elif self._raw == "style":
            self.css.append(data)
        else:
            self.text.append(data)


def css_problems(text, where):
    out = []
    if CSS_URL_RE.search(text) or CSS_IMPORT_RE.search(text):
        out.append("%s: CSS از اینترنت چیزی بار می‌کند (url(http...) یا @import)" % where)
    return out


def js_problems(text, where):
    fails, warns = [], []
    if JS_IMPORT_RE.search(text):
        fails.append("%s: import از اینترنت" % where)
    if JS_FETCH_RE.search(text):
        warns.append("%s: fetch یا XMLHttpRequest دارد. صفحه با دوبار کلیک (file://) باز می‌شود و fetch فایل محلی آنجا کار نمی‌کند. داده را داخل صفحه یا یک فایل .js کنار آن بگذارید."
                     % where)
    return fails, warns


# ---- rejected rows: the same lookup as the grader (html_check.py) ----------
# The grader finds the innermost element whose rendered text holds the txId as
# a token, then looks for the Persian label in that element or up to three
# ancestors. This static version runs on the raw HTML (no JavaScript).
ID_BOUNDARY = r"A-Za-z0-9_\-"
VOID_TAGS = frozenset(("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                       "param", "source", "track", "wbr"))
TEXT_SKIP_TAGS = frozenset(("script", "style", "template", "noscript", "head", "title", "meta", "link"))
STOP_TAGS = frozenset(("#root", "html", "body"))
# A new <li> closes an open <li> in the same list, and so on (HTML implied end tags).
IMPLIED_END = {
    "li": (("li",), ("ul", "ol")),
    "td": (("td", "th"), ("tr", "table")),
    "th": (("td", "th"), ("tr", "table")),
    "tr": (("tr",), ("table", "tbody", "thead", "tfoot")),
    "p": (("p",), ()),
    "dt": (("dt", "dd"), ("dl",)),
    "dd": (("dt", "dd"), ("dl",)),
    "option": (("option",), ("select",)),
}
TREE_MAX_NODES = 20000
TREE_MAX_DEPTH = 200


def has_token(text, tok):
    """tok appears in text with no id character ([A-Za-z0-9_-]) right before or after it."""
    pat = r"(?<![%s])%s(?![%s])" % (ID_BOUNDARY, re.escape(tok), ID_BOUNDARY)
    return re.search(pat, text) is not None


class _Node(object):
    __slots__ = ("tag", "parent", "items", "text")

    def __init__(self, tag, parent):
        self.tag = tag
        self.parent = parent
        self.items = []      # str or _Node, in document order
        self.text = ""


class TreeScan(HTMLParser):
    """A small element tree with text, enough to repeat the grader's lookup."""

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.root = _Node("#root", None)
        self.stack = [self.root]
        self.nodes = []
        self.too_big = False

    def _add(self, tag):
        node = _Node(tag, self.stack[-1])
        self.stack[-1].items.append(node)
        self.nodes.append(node)
        if len(self.nodes) > TREE_MAX_NODES or len(self.stack) > TREE_MAX_DEPTH:
            self.too_big = True
        return node

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in IMPLIED_END:
            same, stop = IMPLIED_END[tag]
            for i in range(len(self.stack) - 1, 0, -1):
                t = self.stack[i].tag
                if t in same:
                    del self.stack[i:]
                    break
                if t in stop:
                    break
        node = self._add(tag)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self._add(tag.lower())

    def handle_endtag(self, tag):
        tag = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].items.append(data)

    def finish(self):
        """Fill node.text bottom-up (children before parents)."""
        for node in reversed(self.nodes):
            parts = []
            for it in node.items:
                if isinstance(it, str):
                    parts.append(it)
                elif it.tag not in TEXT_SKIP_TAGS:
                    parts.append(it.text)
            node.text = " ".join(parts)


def unlabeled_rejected(html, pairs):
    """pairs: [(txId, Persian label)]. Returns the pairs the grader would not
    find, or None when the page is too big or deep to check here."""
    tree = TreeScan()
    try:
        tree.feed(html)
        tree.close()
    except Exception:  # html.parser is lenient, but be safe
        return None
    if tree.too_big:
        return None
    tree.finish()
    nodes = [n for n in tree.nodes if n.tag not in TEXT_SKIP_TAGS and n.tag not in STOP_TAGS]
    bad = []
    for tx, label in pairs:
        holders = [n for n in nodes if tx in n.text and has_token(n.text, tx)]
        hold = set(id(n) for n in holders)
        leaves = [n for n in holders
                  if not any(isinstance(c, _Node) and id(c) in hold for c in n.items)]
        want = normalize_fa(label)
        found = False
        for leaf in leaves:
            el = leaf
            for _ in range(4):
                if el is None or el.tag in STOP_TAGS:
                    break
                if want in normalize_fa(el.text):
                    found = True
                    break
                el = el.parent
            if found:
                break
        if not found:
            bad.append((tx, label))
    return bad


class HtmlState:
    """Shared across feeds: print the long JS explanation once."""

    def __init__(self):
        self.js_note_shown = False


def check_html(case, outdir, result, rep, state):
    page = os.path.join(outdir, "index.html")
    if not os.path.isfile(page):
        rep.fail("%s: فایل index.html در outdir ساخته نشد." % case.name)
        return
    try:
        with open(page, "rb") as f:
            html = f.read().decode("utf-8-sig", "replace")
    except OSError as e:
        rep.fail("%s: index.html خوانده نشد: %s" % (case.name, e))
        return
    scan = PageScan()
    try:
        scan.feed(html)
        scan.close()
    except Exception as e:  # html.parser is lenient, but be safe
        rep.fail("%s: index.html خوانده نشد: %s" % (case.name, e))
        return
    fails, warns = [], []
    for ext in scan.external:
        fails.append("منبع بیرونی در صفحه: %s" % ext)
    out_abs = os.path.abspath(outdir)
    for ref in scan.local_refs:
        clean = ref.split("#")[0].split("?")[0]
        if clean.lower().startswith("file:") or os.path.isabs(clean) or re.match(r"^[A-Za-z]:[\\/]", clean):
            fails.append("مسیر مطلق در صفحه: %s. همه فایل‌ها باید داخل outdir و با مسیر نسبی باشند." % ref)
            continue
        target = os.path.abspath(os.path.join(outdir, clean))
        if not (target == out_abs or target.startswith(out_abs + os.sep)):
            fails.append("صفحه به فایلی بیرون از outdir اشاره می‌کند: %s" % ref)
        elif not os.path.exists(target):
            fails.append("صفحه به %s اشاره می‌کند ولی این فایل در outdir نیست." % ref)
    fails += css_problems("\n".join(scan.css), "index.html")
    f2, w2 = js_problems("\n".join(scan.js), "index.html")
    fails += f2
    warns += w2
    for dirpath, _, filenames in os.walk(outdir):
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, outdir).replace(os.sep, "/")
            low = fn.lower()
            if not low.endswith((".css", ".js", ".mjs")):
                continue
            try:
                with open(full, "rb") as fh:
                    text = fh.read().decode("utf-8", "replace")
            except OSError:
                continue
            if low.endswith(".css"):
                fails += css_problems(text, rel)
            else:
                f2, w2 = js_problems(text, rel)
                fails += f2
                warns += w2

    # --- machine-readable values -------------------------------------------
    dynamic = scan.scripts > 0
    unverified = []
    keymap = {}
    for k, v in scan.keys:
        keymap.setdefault(k, []).append(v)

    def need_key(k, want):
        vals = keymap.get(k)
        if not vals:
            if dynamic and not scan.keys:
                return  # reported once as unverified
            fails.append('عنصری با data-k="%s" نیست.' % k)
            return
        distinct = sorted(set(str(v) for v in vals))
        for v in distinct:
            if v == "None" or not re.match(r"^-?[0-9]+$", v.strip()):
                fails.append('data-k="%s": مقدار data-v باید عدد صحیح با رقم انگلیسی باشد، نه %s.' % (k, v))
                return
        if len(distinct) > 1:
            fails.append('data-k="%s" چند بار با مقدارهای مختلف آمده: %s' % (k, ", ".join(distinct)))
            return
        if want is not None and int(distinct[0]) != want:
            fails.append('data-k="%s" مقدار %s دارد ولی در result.json مقدار %d است.' % (k, distinct[0], want))

    res_ok = isinstance(result, dict) and not check_schema(result)
    if dynamic and not scan.keys:
        unverified.append("data-k")
    if not case.feed.get("txs"):
        if EMPTY_KEY not in keymap and not (dynamic and not scan.keys):
            fails.append('عنصری با data-k="empty" نیست. وقتی txs خالی است صفحه باید پیام خالی بودن را نشان دهد.')
        if res_ok:
            for k in HTML_KEYS:
                if k in keymap:
                    need_key(k, 0)
    elif res_ok:
        if EMPTY_KEY in keymap:
            warns.append('data-k="empty" فقط وقتی txs خالی است باید در صفحه باشد.')
        want = {
            "fees.collected": result["fees"]["collected"],
            "totals.topup": result["totals"]["topup"],
            "totals.purchase": result["totals"]["purchase"],
            "totals.refund": result["totals"]["refund"],
            "rejected.count": len(result["rejected"]),
        }
        for k in HTML_KEYS:
            need_key(k, want[k])
        counts = Counter(r["reason"] for r in result["rejected"])
        for code in REASONS:
            key = REASON_KEY_PREFIX + code
            if counts.get(code):
                need_key(key, counts[code])
            elif key in keymap:
                need_key(key, 0)
        for k in keymap:
            if k.startswith(REASON_KEY_PREFIX) and k[len(REASON_KEY_PREFIX):] not in REASONS:
                warns.append('data-k="%s": چنین دلیلی وجود ندارد.' % k)
        # accounts
        ids = [a["accountId"] for a in result["accounts"]]
        if dynamic and not scan.accounts and ids:
            unverified.append("data-account")
        else:
            missing = [i for i in ids if i not in scan.accounts]
            if missing:
                fails.append("این حساب‌ها عنصری با data-account ندارند: %s" % ", ".join(missing[:5]))
            extra = sorted(set(scan.accounts) - set(ids))
            if extra:
                warns.append("data-account برای حساب‌هایی که در result.json نیستند: %s" % ", ".join(extra[:5]))
        # rejected rows: each txId (as a whole token, so T-2 inside T-20 does
        # not count) with its fixed Persian label next to it, as the grader reads it
        text = " ".join(scan.text)
        ntext = normalize_fa(text)
        rej_ids = [r["txId"] for r in result["rejected"]]
        if rej_ids:
            shown = [t for t in rej_ids if has_token(text, t)]
            if dynamic and not shown:
                unverified.append("ردیف‌های رد شده")
            else:
                missing = []
                for t in rej_ids:
                    if t not in missing and not has_token(text, t):
                        missing.append(t)
                if missing:
                    fails.append("این شناسه‌های رد شده در صفحه دیده نمی‌شوند: %s" % ", ".join(missing[:5]))
                absent = [code for code in sorted(counts) if normalize_fa(REASON_FA[code]) not in ntext]
                for code in absent:
                    fails.append("برچسب فارسی %s (برای %s) در صفحه نیست." % (REASON_FA[code], code))
                pairs = []
                for r in result["rejected"]:
                    pr = (r["txId"], REASON_FA[r["reason"]])
                    if pr not in pairs and r["txId"] not in missing and r["reason"] not in absent:
                        pairs.append(pr)
                bad = unlabeled_rejected(html, pairs) if pairs else []
                if bad is None:
                    warns.append("صفحه بزرگ‌تر یا تودرتوتر از آن است که selfcheck جای برچسب ردشده‌ها را بررسی کند.")
                elif bad:
                    fails.append("برچسب دلیل کنار این شناسه‌های رد شده نیست: %s. برچسب باید در همان عنصری باشد که txId در آن است یا حداکثر سه سطح بالاتر، مثلا در همان <tr> یا <li>."
                                 % "، ".join("%s (%s)" % p for p in bad[:5]))

    if fails:
        rep.fail("%s: index.html مشکل دارد:" % case.name)
        rep.lines(fails, 8)
    for m in warns:
        rep.warn("%s: %s" % (case.name, m))
    if unverified:
        rep.warn("%s: این بخش‌ها در HTML خام نیستند و احتمالا با جاوااسکریپت ساخته می‌شوند: %s"
                 % (case.name, "، ".join(unverified)))
        if not state.js_note_shown:
            state.js_note_shown = True
            rep.info("selfcheck جاوااسکریپت را اجرا نمی‌کند. داور صفحه را در مرورگر باز می‌کند و بعد از بارگذاری data-k ها را می‌خواند.")
            rep.info("خودتان index.html را در مرورگر باز کنید و در DevTools (Elements) ببینید data-k و data-v درست‌اند.")


# ---------------------------------------------------------------------------
# run all feeds
# ---------------------------------------------------------------------------
def run_cases(entry, cases, rep, keep):
    rep.section("اجرای ورودی‌ها با run.sh")
    kind, cwd = entry
    if kind == "bash" and not shutil.which("bash"):
        rep.fail("دستور bash پیدا نشد. selfcheck را در Git Bash یا WSL اجرا کنید.")
        return
    if kind == "make" and not shutil.which("make"):
        rep.fail("دستور make پیدا نشد.")
        return
    if kind == "pwsh" and not shutil.which("pwsh"):
        rep.fail("دستور pwsh پیدا نشد.")
        return
    work = tempfile.mkdtemp(prefix="selfcheck-")
    state = HtmlState()
    digests = {}
    first = True
    any_fail = False
    for i, case in enumerate(cases):
        cdir = os.path.join(work, "%02d" % i)
        indir = os.path.join(cdir, "in")
        outdir = os.path.join(cdir, "out")
        os.makedirs(indir)
        os.makedirs(outdir)
        feed_path = os.path.join(indir, "feed.json")
        with open(feed_path, "w", encoding="utf-8") as f:
            json.dump(case.feed, f, ensure_ascii=False, indent=2)
        timeout = FIRST_TIMEOUT if first else LATER_TIMEOUT
        first = False
        errors_before = rep.errors
        r = run_cmd(entry_cmd(kind, feed_path, outdir), cwd, timeout, case.env)
        if r.status == "notfound":
            rep.fail("%s: اجرا نشد: %s" % (case.name, r.output))
            continue
        if r.status == "timeout":
            rep.fail("%s: بیشتر از %d ثانیه طول کشید و متوقف شد." % (case.name, timeout))
            rep.lines(tail(r.output), 12)
            continue
        if r.code != 0:
            rep.fail("%s: run.sh با کد خروج %s تمام شد. آخر خروجی:" % (case.name, r.code))
            rep.lines(tail(r.output), 12)
            compare_result(case, outdir, rep)
            continue
        result = compare_result(case, outdir, rep)
        check_html(case, outdir, result, rep, state)
        if case.kind in ("sample", "fixture") and result is not None:
            d = outdir_digest(outdir)
            if os.path.isfile(os.path.join(outdir, "index.html")):
                rj = json.dumps(result, sort_keys=True)
                other = digests.get(d)
                if other and other[1] != rj:
                    rep.fail("%s: صفحه دقیقا مثل صفحه %s است، با اینکه نتیجه‌ها فرق دارند. عددهای صفحه باید از همان اجرا بیایند."
                             % (case.name, other[0]))
                digests.setdefault(d, (case.name, rj))
        if rep.errors == errors_before and case.expected is not None:
            rep.ok("%s: result.json و index.html درست‌اند (%.1f ثانیه)." % (case.name, r.secs))
        if r.secs > LATER_TIMEOUT and not (i == 0):
            rep.warn("%s: %.1f ثانیه طول کشید. داور برای هر ورودی (جز اولی) 30 ثانیه صبر می‌کند." % (case.name, r.secs))
        if rep.errors != errors_before:
            any_fail = True
    if keep or any_fail:
        rep.info("خروجی‌های این اجرا اینجا مانده‌اند: %s" % work)
        if not keep:
            rep.info("(هر ورودی یک پوشه دارد: in/feed.json و out/result.json و out/index.html)")
    else:
        shutil.rmtree(work, ignore_errors=True)


def run_test_sh(root, rep):
    path = os.path.join(root, "test.sh")
    if not os.path.isfile(path):
        return
    rep.section("test.sh")
    r = run_cmd(["bash", "test.sh"], root, TEST_SH_TIMEOUT)
    if r.status == "timeout":
        rep.fail("test.sh بیشتر از %d ثانیه طول کشید." % TEST_SH_TIMEOUT)
    elif r.status != "ok" or r.code != 0:
        rep.fail("test.sh با کد خروج %s تمام شد. آخر خروجی:" % r.code)
        rep.lines(tail(r.output), 12)
    else:
        rep.ok("test.sh سبز است (%.1f ثانیه)." % r.secs)


# ---------------------------------------------------------------------------
# zip
# ---------------------------------------------------------------------------
_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def normalize_mobile(raw, rep):
    s = raw.strip()
    t = s.translate(_FA_DIGITS)
    if t != s:
        rep.warn("شماره را با رقم فارسی یا عربی نوشتید. نام فایل با رقم انگلیسی ساخته می‌شود.")
    u = re.sub(r"[\s\-()]", "", t)
    if u.lower().endswith(".zip"):
        u = u[:-4]
    if u.startswith("+98"):
        u = "0" + u[3:]
    elif u.startswith("0098"):
        u = "0" + u[4:]
    elif u.startswith("98") and len(u) == 12:
        u = "0" + u[2:]
    elif u.startswith("9") and len(u) == 10:
        u = "0" + u
    if u != t and MOBILE_RE.match(u):
        rep.warn("شماره به این شکل نوشته شد: %s" % u)
    return u


def build_zip(root, scan, mobile, rep):
    rep.section("ساخت zip")
    dest = os.path.join(root, mobile + ".zip")
    part = dest + ".part"
    if scan.old_zips:
        rep.info("این zip های قبلی داخل zip جدید نمی‌روند: %s" % ", ".join(scan.old_zips))
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            for rel, full, _ in scan.files:
                arc = rel.replace(os.sep, "/")
                zi = zipfile.ZipInfo.from_file(full, arcname=arc, strict_timestamps=False)
                zi.compress_type = zipfile.ZIP_DEFLATED
                with open(full, "rb") as src, z.open(zi, "w") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
        os.replace(part, dest)
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        rep.fail("ساخت zip ممکن نشد: %s" % e)
        try:
            os.remove(part)
        except OSError:
            pass
        return None
    with zipfile.ZipFile(dest) as z:
        bad = z.testzip()
        names = z.namelist()
    size = os.path.getsize(dest)
    if bad:
        rep.fail("zip ساخته شد ولی فایل %s در آن خراب است." % bad)
    if "run.sh" not in names:
        rep.warn("run.sh در ریشه zip نیست.")
    if TEAM_FILE not in names:
        rep.fail("TEAM.txt در ریشه zip نیست.")
    if size > MAX_ZIP_MB * 1024 * 1024:
        rep.fail("حجم zip %s مگابایت است. سقف %d مگابایت است و سایت آن را نمی‌پذیرد." % (mb(size), MAX_ZIP_MB))
    rep.ok("ساخته شد: %s" % dest)
    rep.info("حجم نهایی: %s مگابایت، %d فایل." % (mb(size), len(names)))
    rep.info("همین فایل را بدون تغییر نام آپلود کنید.")
    return dest


# ---------------------------------------------------------------------------
def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="selfcheck for the card settlement challenge")
    ap.add_argument("--zip", metavar="MOBILE",
                    help="team leader's mobile: build <MOBILE>.zip after the checks, e.g. 09123456789")
    ap.add_argument("--root", default=".", help="project root (default: current folder)")
    ap.add_argument("--no-run", action="store_true", help="skip running feeds and test.sh")
    ap.add_argument("--keep", action="store_true", help="keep the temporary output folders")
    ap.add_argument("--no-color", action="store_true", help="plain output")
    args = ap.parse_args(argv)

    color = sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ
    rep = Report(color)
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print("پوشه پیدا نشد: %s" % root)
        return 2
    script_dir = os.path.dirname(os.path.abspath(__file__))
    print("selfcheck: بررسی پروژه در %s" % root)

    mobile = None
    if args.zip is not None:
        mobile = normalize_mobile(args.zip, rep)
        if not MOBILE_RE.match(mobile):
            rep.fail("شماره موبایل درست نیست: %s. باید 11 رقم انگلیسی باشد و با 09 شروع شود، مثل 09123456789."
                     % args.zip)
            print()
            print("zip ساخته نشد.")
            return 1

    scan = Scan(root)
    entry, entry_at_root = check_entry(root, scan, rep)
    check_line_endings(scan, rep)
    check_hygiene(scan, rep)
    check_docs(root, rep)
    team = check_team(root, rep, mobile)
    if os.path.isfile(os.path.join(root, "setup.sh")):
        rep.info("setup.sh هست. selfcheck آن را اجرا نمی‌کند. اگر چیزی باید نصب یا کامپایل شود، پیش از selfcheck خودتان bash setup.sh را اجرا کنید.")

    sdir = find_samples(root, script_dir)
    samples = []
    if sdir is None:
        rep.section("نمونه‌ها")
        rep.warn("پوشه samples پیدا نشد. آن را از بسته چالش کنار selfcheck.py یا در ریشه پروژه بگذارید.")
    else:
        samples = load_samples(sdir, rep)
    fixtures = load_fixtures(root, rep)

    if args.no_run:
        rep.section("اجرای ورودی‌ها با run.sh")
        rep.warn("با --no-run هیچ ورودی‌ای اجرا نشد.")
    elif entry is not None:
        before = snapshot(root)
        cases = samples + fixtures + derived_cases(samples)
        run_cases(entry, cases, rep, args.keep)
        run_test_sh(root, rep)
        after = snapshot(root)
        changed = sorted(p for p in after if before.get(p) != after[p])
        if changed:
            rep.warn("اجرای برنامه این فایل‌ها را داخل پوشه پروژه ساخت یا تغییر داد:")
            rep.lines(changed)
            rep.info("داور پروژه را فقط‌خواندنی اجرا می‌کند. فقط در outdir یا /tmp بنویسید.")

    built = None
    if mobile is not None:
        if entry is None or not entry_at_root:
            rep.section("ساخت zip")
            rep.fail("zip ساخته نشد چون run.sh در ریشه پروژه نیست.")
        elif team is None:
            rep.section("ساخت zip")
            rep.fail("zip ساخته نشد چون TEAM.txt درست نیست. بخش TEAM.txt را در بالا ببینید.")
        else:
            built = build_zip(root, Scan(root), mobile, rep)

    print()
    if rep.errors:
        print(rep._c("31", "نتیجه: %d خطا، %d هشدار." % (rep.errors, rep.warnings)))
        if built:
            print("zip ساخته شد ولی خطاها هنوز هست. اگر وقت دارید درستشان کنید و دوباره zip بسازید.")
    else:
        print(rep._c("32", "نتیجه: خطایی پیدا نشد، %d هشدار." % rep.warnings))
    print("قبول شدن selfcheck یعنی قالب و نمونه‌ها درست‌اند. آزمون‌های پنهان همه قواعد را می‌سنجند.")
    return 1 if rep.errors else 0


if __name__ == "__main__":
    sys.exit(main())
