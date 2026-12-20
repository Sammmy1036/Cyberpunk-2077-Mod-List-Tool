"""Framework log discovery, reading and error extraction."""
from __future__ import annotations

import glob
import hashlib
import os
import re
import threading

LOG_FILES = {
    "ArchiveXL":           ("red4ext/plugins/ArchiveXL/ArchiveXL.log", "red4ext/plugins/ArchiveXL/ArchiveXL-*.log"),
    "Codeware":            ("red4ext/plugins/Codeware/Codeware.log", "red4ext/plugins/Codeware/Codeware-*.log"),
    "Cyber Engine Tweaks": ("bin/x64/plugins/cyber_engine_tweaks/cyber_engine_tweaks.log", None),
    "Input Loader":        ("red4ext/logs/input_loader.log", "red4ext/logs/input_loader-*.log"),
    "Mod Settings":        ("red4ext/logs/mod_settings.log", "red4ext/logs/mod_settings-*.log"),
    "RED4ext":             ("red4ext/logs/red4ext.log", "red4ext/logs/red4ext-*.log"),
    "Redscript":           ("r6/logs/redscript_rCURRENT.log", "r6/logs/redscript_r*.log"),
    "TweakXL":             ("red4ext/plugins/TweakXL/TweakXL.log", "red4ext/plugins/TweakXL/TweakXL-*.log"),
}

# Tagged severities used by spdlog-based frameworks ([error]) and redscript (ERROR -)
_ERR = re.compile(r"\[(?:error|critical|fatal)\]|^\s*(?:\[[^\]]*\]\s*)*(?:ERROR|CRITICAL|FATAL)\b|"
                  r"\bunhandled exception\b|\bfailed to (?:load|compile|initialize|find|open|resolve)\b", re.I)
_WARN = re.compile(r"\[warn(?:ing)?\]|^\s*(?:\[[^\]]*\]\s*)*WARN(?:ING)?\b", re.I)
_WARN_FALSE = re.compile(r"warningVolume|warningLevel|warningSetting", re.I)


def _p(game_dir: str, rel: str) -> str:
    return os.path.join(game_dir, *rel.split("/"))


def resolve(game_dir: str, name: str) -> str | None:
    """Current log file for a framework (falls back to the newest rotated log)."""
    main, pattern = LOG_FILES[name]
    path = _p(game_dir, main)
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    if pattern:
        files = glob.glob(_p(game_dir, pattern))
        if files:
            return max(files, key=os.path.getmtime)
    return path if os.path.isfile(path) else None


def available(game_dir: str) -> dict[str, str]:
    out = {}
    for name in LOG_FILES:
        p = resolve(game_dir, name) if game_dir else None
        if p:
            out[name] = p
    return out


def read_text(path: str, limit: int | None = None) -> str:
    with open(path, "rb") as f:
        raw = f.read() if limit is None else f.read(limit)
    for enc in ("utf-8-sig", "utf-16"):
        try:
            if enc == "utf-16" and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                continue
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1252", errors="replace")


def classify(line: str) -> str | None:
    if _ERR.search(line):
        return "error"
    if _WARN.search(line) and not _WARN_FALSE.search(line):
        return "warning"
    return None


# spdlog logs (ArchiveXL, TweakXL, Codeware, RED4ext): "[timestamp] [thread id] [level] ..."
_THREAD = re.compile(r"^\s*\[[^\]]*\]\s*\[(\d+)\]")


# A line that starts a new unit of work in a thread: issues before it don't carry over.
_BLOCK_START = re.compile(r"\]\s*(?:\[\w+\]\s*)?(?:Loading|Patching|Merging|Initializing)\b", re.I)


class ThreadContext:
    """Per-thread context for log lines that don't name their mod.

    * ArchiveXL writes some errors right after 'Loading "Foo.xl"...' without naming the mod
      ('Line #725: Streaming node index ...'): the hint is the same thread's previous line.
    * Summary warnings ('No patches have been applied ...', 'Some patches have not been applied')
      come after the errors that caused them, possibly with other mods' 'Applying changes from'
      lines in between: the hint is the last error/warning in the same block (since the thread's
      last 'Loading' / 'Patching' line), not the line just above."""

    def __init__(self):
        self._prev: dict[str, str] = {}
        self._issue: dict[str, str] = {}

    def feed(self, line: str) -> str | None:
        """Hint for ``line``, then remember ``line``."""
        m = _THREAD.match(line)
        if not m:
            return None
        tid, text = m.group(1), line.strip()
        if _BLOCK_START.search(text):
            self._issue.pop(tid, None)
        hint = self._issue.get(tid) or self._prev.get(tid)
        self._prev[tid] = text
        if classify(text):
            self._issue[tid] = text
        return hint


def extract_issues(path: str) -> dict:
    """Error and warning lines, each with a context hint (see ThreadContext) or None."""
    errors, warnings, error_hints, warning_hints = [], [], [], []
    try:
        ctx = ThreadContext()
        for line in read_text(path).splitlines():
            hint = ctx.feed(line)
            kind = classify(line)
            if kind == "error":
                errors.append(line.strip())
                error_hints.append(hint)
            elif kind == "warning":
                warnings.append(line.strip())
                warning_hints.append(hint)
    except OSError as e:
        errors.append(f"Could not read log: {e}")
        error_hints.append(None)
    return {"errors": errors, "warnings": warnings, "error_hints": error_hints, "warning_hints": warning_hints}


def trim_debug_log(path: str, max_age_hours: float = 24.0, now: float | None = None) -> None:
    """Drop entries older than ``max_age_hours`` from the tool's own debug log (and its rotated
    copies), so it only shows recent problems. Lines that don't start with a timestamp
    (tracebacks) stay with the entry above them."""
    import time
    from datetime import datetime
    cutoff = (now or time.time()) - max_age_hours * 3600
    for i, p in enumerate([path] + [f"{path}.{n}" for n in (1, 2, 3)]):
        if not os.path.isfile(p):
            continue
        try:
            if os.path.getmtime(p) < cutoff:
                os.remove(p) if i else open(p, "w").close()
                continue
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except OSError:
            continue
        out, keep = [], True
        for ln in lines:
            try:
                keep = datetime.strptime(ln[:19], "%Y-%m-%d %H:%M:%S").timestamp() >= cutoff
            except ValueError:
                pass   # continuation line: same fate as its entry
            if keep:
                out.append(ln)
        if len(out) != len(lines):
            try:
                with open(p, "w", encoding="utf-8") as f:
                    f.writelines(out)
            except OSError:
                pass


def live_stat(path: str) -> os.stat_result:
    """Size and modified time of a log the game may still be writing.

    On Windows, os.stat() on a path can return the size/time stored in the folder entry, which
    isn't updated while another process (the game) keeps the file open for writing. fstat() on
    an open handle asks the file itself, so it sees new lines as soon as they're written."""
    try:
        with open(path, "rb") as f:
            return os.fstat(f.fileno())
    except OSError:
        return os.stat(path)


class IssueCache:
    """Re-parses a log only when its mtime/size changes, so polling is cheap."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[tuple, dict]] = {}
        self.signature = ""   # changes whenever any log file is created, grows or is replaced

    def issues(self, game_dir: str) -> dict[str, dict]:
        out, sigs = {}, []
        for name, path in available(game_dir).items():
            try:
                st = live_stat(path)   # current even while the game still has the file open
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
            sigs.append(f"{name}|{path}|{sig[0]}|{sig[1]}")
            with self._lock:
                hit = self._cache.get(path)
            if not hit or hit[0] != sig:
                hit = (sig, extract_issues(path))
                with self._lock:
                    self._cache[path] = hit
            out[name] = {"path": path, **hit[1]}
        self.signature = hashlib.sha1("\n".join(sorted(sigs)).encode()).hexdigest()[:16]
        return out
