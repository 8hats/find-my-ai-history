"""Find and save local AI session files. Python 3.9+."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass

CHUNK = 1 << 20
MAX_LINE = 8 << 20
ERRORS = (OSError, ValueError, OverflowError, RecursionError, RuntimeError)


class Problem(ValueError):
    pass


def roots(home, env):
    claude = type(home)(env.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    codex = type(home)(env.get("CODEX_HOME") or home / ".codex")
    return {"Claude Code": claude / "projects", "Codex": codex / "sessions",
            "Codex archive": codex / "archived_sessions"}


def plain(path):
    # Check ancestors first, including Windows junctions.
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise Problem("link or reparse point")
    return path


def regular(path):
    info = plain(path).lstat()
    if not stat.S_ISREG(info.st_mode):
        raise Problem("not a regular file")
    return info


def label(value):
    return ascii(value) if not value.isprintable() else value


def cleanup(path):
    value = "30 (default)"
    try:
        if regular(path).st_size > 1 << 20:
            raise Problem()
        settings = json.loads(path.read_bytes())
        if not isinstance(settings, dict):
            raise Problem()
        if "cleanupPeriodDays" in settings:
            value = settings["cleanupPeriodDays"]
            if type(value) is not int or value < 1:
                value = "invalid"
    except FileNotFoundError:
        pass
    except ERRORS:
        value = "unknown (cannot read user settings)"
    print(f"Claude Code may delete old terminal sessions. User cleanupPeriodDays = {value}. "
          "Project or managed settings may differ.")


@dataclass
class Session:
    product: str
    path: Path
    size: int
    identity: tuple
    project: str = ""
    day: str = ""
    match: str = None
    bad: int = 0
    long: int = 0
    grew: bool = False
    digest: bytes = None

    @property
    def compressed(self):
        return self.path.name.lower().endswith(".zst")

    @property
    def recognised(self):
        return self.day and not (self.bad or self.long)


def strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, (list, dict)):
        for child in obj.values() if isinstance(obj, dict) else obj:
            yield from strings(child)


def metadata(session, record):
    if session.product == "Claude Code":
        if record["type"] not in ("user", "assistant"):
            return
        if not isinstance(record.get("message"), dict):
            raise Problem("unknown message")
        meta, key = record, "sessionId"
    else:
        if record["type"] != "session_meta":
            return
        meta, key = record.get("payload"), "id"
    if not isinstance(meta, dict) or not isinstance(meta.get(key), str) or not meta[key]:
        raise Problem("unknown session")
    project = meta.get("cwd")
    stamp = meta.get("timestamp") or record.get("timestamp")
    if not isinstance(project, str) or not project or not isinstance(stamp, str):
        raise Problem("missing project or date")
    session.day = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).date().isoformat()
    session.project = project


def inspect(session, stream, word):
    remaining = session.size
    while remaining:
        line = stream.readline(min(remaining, MAX_LINE + 1))
        if not line:
            raise Problem("source shrank")
        remaining -= len(line)
        if len(line) > MAX_LINE:
            session.long += 1
            while remaining and not line.endswith(b"\n"):
                line = stream.readline(min(remaining, CHUNK))
                if not line:
                    raise Problem("source shrank")
                remaining -= len(line)
            continue
        try:
            record = json.loads(line.decode("utf-8"))
            if not isinstance(record, dict) or not isinstance(record.get("type"), str):
                raise Problem("unknown record")
            if not session.day:
                metadata(session, record)
            if word and session.match is None:
                for value in strings(record):
                    pos = value.casefold().find(word)
                    if pos >= 0:
                        session.match = value[max(0, pos-35):pos+65]
                        break
        except (ValueError, OverflowError, RecursionError):
            session.bad += 1


def scan(sources, word, skip, saving=False, dry_run=False):
    for product, root in sources.items():
        todo = [root]
        while todo:
            path = todo.pop()
            try:
                info = plain(path).lstat()
                if stat.S_ISDIR(info.st_mode):
                    todo.extend(path.iterdir())
                elif path == root:
                    raise Problem("expected a directory")
                elif path.name.lower().endswith((".jsonl", ".zst")):
                    info = regular(path)
                    session = Session(product, path, info.st_size,
                                      (info.st_dev, info.st_ino, info.st_mtime_ns))
                    with path.open("rb") as stream:
                        if saving and not dry_run:
                            session.digest = hash_prefix(stream, session.size)
                        elif not saving and not session.compressed:
                            inspect(session, stream, word)
                    yield session
            except ERRORS as err:
                if path == root and isinstance(err, FileNotFoundError):
                    continue
                skip(path, err)


def size(count):
    for unit, scale in (("GB", 10**9), ("MB", 10**6), ("KB", 1000)):
        if count >= scale:
            return f"{count / scale:.2f} {unit}"
    return f"{count} bytes"


def listing(rows, word, args, failures):
    groups = defaultdict(list)
    compressed = unknown = bad = long = 0
    found = []
    for s in rows:
        compressed += s.compressed
        unknown += not s.day and not s.compressed
        bad += s.bad
        long += s.long
        if not args.totals:
            if s.bad or s.long:
                print(label(str(s.path)), "Skipped lines", s.bad, "damaged or unknown,", s.long, "over-long")
            if not s.day:
                print("Compressed" if s.compressed else "Not recognised", s.product,
                      label(str(s.path)), size(s.size))
        if not s.day or (word and s.match is None):
            continue
        found.append(s)
        if not args.totals:
            if word:
                print(s.day, s.product, label(s.project), label(str(s.path)),
                      label(s.match) if args.excerpts else "")
            else:
                groups[s.product, s.project, s.day[:7]].append(s)
    for (product, project, month), items in sorted(groups.items()):
        days = [s.day for s in items]
        print(product, label(project), month, len(days), "sessions", min(days), "to",
              max(days), size(sum(s.size for s in items)))
    print("Could not search" if word else "Without dates", compressed, "compressed files,",
          unknown, "unrecognised file." if unknown == 1 else "unrecognised files.",
          "Skipped lines", bad, "damaged or unknown,", long, "over-long.")
    days = [s.day for s in found]
    if word:
        print("Matching", len(found), "sessions.", len(failures), "unavailable paths.")
    elif days:
        first, last = (dt.date.fromisoformat(d).strftime("%d %b %Y") for d in (min(days), max(days)))
        unit = "file" if compressed + unknown == 1 else "files"
        print(f"Your history is on this computer. {len(found)} dated sessions from {first} to {last}, "
              f"plus {compressed + unknown} undated {unit}. Unavailable paths: {len(failures)}.")
    else:
        print(f"No dated sessions found. {len(rows)} possible session files. Unavailable paths: {len(failures)}.")


def check_source(session):
    info = regular(session.path)
    device, inode, modified = session.identity
    if (info.st_dev, info.st_ino) != (device, inode):
        raise Problem("source replaced")
    if info.st_size < session.size:
        raise Problem("source shrank")
    if info.st_size == session.size and info.st_mtime_ns != modified:
        raise Problem("source changed")
    session.grew = info.st_size > session.size


def hash_prefix(stream, length, output=None):
    digest = hashlib.sha256()
    while length:
        block = stream.read(min(length, CHUNK))
        if not block:
            raise Problem("file shorter than expected")
        if output is not None:
            output.write(block)
        digest.update(block)
        length -= len(block)
    return digest.digest()


def copy_checked(session, target):
    check_source(session)
    with session.path.open("rb") as src, target.open("xb") as dst:
        expected = hash_prefix(src, session.size, dst)
    if expected != session.digest:
        raise Problem("source changed after scan")
    with target.open("rb") as saved:
        if hash_prefix(saved, session.size) != expected or saved.read(1):
            raise Problem("checksum mismatch")
        if not session.compressed:
            saved.seek(0)
            inspect(session, saved, "")
    check_source(session)
    with session.path.open("rb") as src:
        if hash_prefix(src, session.size) != expected:
            raise Problem("source changed while copying")
    check_source(session)


def destination(args, sources):
    requested = args.destination.expanduser().absolute()
    if any(requested == r.absolute() or r.absolute() in requested.parents for r in sources.values()):
        raise Problem("Destination inside a source folder")
    base = requested.resolve(strict=True)
    if not base.is_dir():
        raise Problem("Choose an existing destination folder")
    for root in sources.values():
        try:
            info = plain(root).lstat()
        except FileNotFoundError:
            continue
        except Problem:
            raise Problem("Cannot verify destination safety with a linked source root")
        if any(os.path.samestat(info, parent.stat()) for parent in (base, *base.parents)):
            raise Problem("Destination inside a source folder")
    folder = base / dt.datetime.now().strftime("ai-history-%Y%m%d-%H%M%S")
    if os.path.lexists(folder):
        raise Problem("Backup folder already exists")
    return folder


def mark(marker, failures, pending):
    # Keep the previous conservative list if writing an updated one fails.
    update = marker.with_name("INCOMPLETE.pending")
    with update.open("x", encoding="utf-8", errors="backslashreplace") as log:
        print("INCOMPLETE. Do not rely on this folder. Missing or unverified paths:", file=log)
        for path, reason in failures:
            print(label(str(path)), reason, file=log)
        for session in pending:
            print(label(str(session.path)), "unverified", file=log)
    update.replace(marker)


def backup(args, sources, rows, skip, failures):
    print("Copies can contain everything typed or pasted, including client details. "
          "Use only a trusted private disk.")
    try:
        folder = destination(args, sources)
        need = sum(s.size for s in rows)
        free = shutil.disk_usage(folder.parent).free
        if not args.totals:
            print("Destination", label(str(folder)))
            if args.dry_run:
                for s in rows:
                    print("Would copy", label(str(s.path)), size(s.size))
        print("Files need", size(need), "Available", size(free))
        if free < need:
            print("Insufficient space. No files written. Choose a larger trusted disk.")
            return 1
        if args.dry_run:
            print(f"Dry run. {len(rows)} files selected, {len(failures)} unavailable paths. No files written.")
            return int(bool(failures))
        if not rows and not failures:
            print("No session files found. No backup created.")
            return 0
        folder.mkdir(mode=0o700)
        marker = folder / "INCOMPLETE"
        marker.touch(exist_ok=False)
        mark(marker, failures, rows)
        pending = 0
        unrecognised = growing = 0
        try:
            for s in rows:
                target = folder / s.product / s.path.relative_to(sources[s.product])
                try:
                    plain(target.parent).mkdir(parents=True, exist_ok=True)
                    copy_checked(s, target)
                    if not s.recognised:
                        unrecognised += 1
                        if not args.totals:
                            print("copied, not recognised", label(str(s.path)))
                    if s.grew:
                        growing += 1
                        if not args.totals:
                            print("Session still open. Copied the first", s.size, "bytes of", label(str(s.path)))
                except ERRORS as err:
                    skip(s.path, err)
                pending += 1
        finally:
            if failures or pending < len(rows):
                mark(marker, failures, rows[pending:])
        if failures:
            print(f"Incomplete backup. {len(failures)} missing or unverified paths. See INCOMPLETE.")
            return 1
        marker.unlink()
        print(f"Saved and checked by SHA-256 {len(rows)} files ({size(need)}). "
              f"{unrecognised} copied, not recognised. {growing} still open, copied up to scan time.")
        return 0
    except ERRORS as err:
        skip(args.destination, err)
        print("Backup failed.", failures[-1][1], "Treat any output as incomplete.", file=sys.stderr)
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--totals", action="store_true", help="hide paths and individual results")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("find")
    search = commands.add_parser("search")
    search.add_argument("word")
    search.add_argument("--excerpts", action="store_true")
    save = commands.add_parser("save")
    save.add_argument("destination", type=Path)
    save.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    sources = roots(Path.home(), os.environ)
    if not args.totals:
        print("Claude Cowork is not supported yet.")
        print("Codex can lose project groupings (#59895) or hide part of a chat (#42311) "
              "while files remain on disk. This checks files only. It cannot restore the app list.")
        cleanup(sources["Claude Code"].parent / "settings.json")
        for name, path in sources.items():
            print(name, label(str(path)))
    skipped = Counter()
    failures = []

    def skip(path, err):
        reason = (err.strerror or "I/O error") if isinstance(err, OSError) else (
            str(err) if type(err) is Problem else "invalid or damaged data")
        skipped[reason] += 1
        failures.append((path, reason))
        if not args.totals:
            print("Skipped", label(str(path)), reason, file=sys.stderr)

    word = getattr(args, "word", "").casefold()
    if args.command == "search" and not word:
        parser.error("Enter a search word")
    rows = list(scan(sources, word, skip, args.command == "save", getattr(args, "dry_run", False)))
    total = sum(s.size for s in rows)
    print("Found", len(rows), "session files,", size(total), dict(Counter(s.product for s in rows)),
          "Unavailable", len(failures), dict(skipped))
    if args.totals:
        print("Bytes", total, "Compressed", sum(s.compressed for s in rows))
    if args.command == "save":
        return backup(args, sources, rows, skip, failures)
    listing(rows, word, args, failures)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Interrupted. Treat any new folder as incomplete. Check INCOMPLETE for paths.", file=sys.stderr)
        sys.exit(130)
