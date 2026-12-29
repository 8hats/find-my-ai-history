import contextlib
import io
import json
import os
from pathlib import Path, PureWindowsPath, PurePosixPath
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import history as h


class History(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "Мои файлы"
        self.roots = h.roots(self.home, {})
        self.dest = self.home / "Private disk"
        self.dest.mkdir(parents=True)
        for root in self.roots.values():
            root.mkdir(parents=True)
        self.settings = self.home / ".claude/settings.json"
        self.settings.write_text('{"cleanupPeriodDays":12}')
        self.files = []
        for name, root in self.roots.items():
            meta = dict(cwd="C:/Мой проект", timestamp="2026-01-02T12:00:00Z")
            if name == "Claude Code":
                record = dict(meta, sessionId="a", type="user", message={"content":"Hidden Banana"})
            else:
                record = dict(type="session_meta", payload=dict(meta, id=name))
            path = root / "子 dir" / "test.jsonl"
            path.parent.mkdir()
            path.write_text(json.dumps(record) + '\n' + json.dumps(
                {"type":"response_item", "payload":{"text":"Hidden Banana"}}) + '\n')
            self.files.append(path)
        for mock in [patch.object(Path, "home", return_value=self.home),
                     patch.dict(os.environ, {"CODEX_HOME":"", "CLAUDE_CONFIG_DIR":""})]:
            mock.start()
            self.addCleanup(mock.stop)

    @staticmethod
    def digest(path):
        with path.open("rb") as stream:
            digest = h.hashlib.sha256()
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
            return digest.digest()

    def snapshot(self):
        return {p: (p.lstat().st_mtime_ns, self.digest(p) if p.is_file() else None)
                for root in (self.home/".claude", self.home/".codex")
                for p in root.rglob("*") if not p.is_symlink()}

    def command(self, *args, code=0):
        before = self.snapshot()
        output = io.StringIO()
        network = []
        def deny(event, values):
            if event.startswith("socket."):
                network.append(event)
                raise AssertionError("network access")
        active = True
        sys.addaudithook(lambda event, vals: deny(event, vals) if active else None)
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                self.assertEqual(h.main(list(map(str, args))), code, output.getvalue())
        finally:
            active = False
            self.assertFalse(network)
            self.assertEqual(before, self.snapshot())
        return output.getvalue()

    def test_platforms(self):
        for cls, directory in [(PureWindowsPath, r"C:\Users\名 字"),
                               (PurePosixPath, "/Users/名 字"), (PurePosixPath, "/home/名 字")]:
            home = cls(directory)
            sources = h.roots(home, {})
            self.assertEqual(list(sources.values()), [home/".claude/projects",
                home/".codex/sessions", home/".codex/archived_sessions"])

    def test_all_commands(self):
        out = self.command()
        self.assertIn("Found 3", out)
        self.assertIn("cleanupPeriodDays = 12", out)
        self.assertIn("2026-01-02", out)
        self.assertNotIn("Hidden", out)
        out = self.command("search", "BANANA")
        self.assertIn("Matching 3", out)
        self.assertNotIn("Hidden", out)
        self.assertIn("Hidden Banana", self.command("search", "banana", "--excerpts"))
        self.assertIn("Matching 0", self.command("search", "orange"))
        self.assertIn("Would copy", self.command("save", self.dest, "--dry-run"))
        self.assertFalse(list(self.dest.iterdir()))
        self.assertIn("SHA-256 3 files", self.command("save", self.dest))
        self.assertCountEqual([p.read_bytes() for p in self.dest.rglob("*.jsonl")],
                              [p.read_bytes() for p in self.files])

    def test_bad_files(self):
        root = self.roots["Codex"]
        for n, data in enumerate([b'', b'{}', b'\xff', self.files[1].read_bytes()+b'{"secret":',
                                  b'{"type":"unknown"}']):
            (root/f"{n}.jsonl").write_bytes(data)
        out = self.command("find")
        self.assertIn("4 dated sessions", out)
        self.assertIn("4 unrecognised", out)
        self.assertNotIn("secret", out)
        self.assertIn("Matching 4", self.command("search", "banana"))
        self.assertIn("5 copied, not recognised", self.command("save", self.dest))
        for path in root.glob("*.jsonl"):
            self.assertEqual(path.read_bytes(), next(self.dest.rglob(path.name)).read_bytes())

    def test_empty(self):
        for p in self.files:
            p.unlink()
        self.assertIn("Found 0", self.command())

    def test_denied(self):
        original = h.regular
        def guarded(path):
            if path == self.files[1]:
                raise PermissionError(13, "Permission denied")
            return original(path)
        with patch.object(h, "regular", guarded):
            self.assertIn("Permission denied", self.command())
            self.command("save", self.dest, "--dry-run", code=1)
            self.incomplete(self.command("save", self.dest, code=1), self.files[1])

    def test_destinations(self):
        self.command("save", self.files[1].parent, code=1)
        with patch.object(h.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            self.command("save", self.dest, code=1)
        with patch.object(h.dt, "datetime", wraps=h.dt.datetime) as clock:
            clock.now.return_value = SimpleNamespace(strftime=lambda fmt: "fixed")
            (self.dest/"fixed").mkdir()
            self.assertIn("already exists", self.command("save", self.dest, code=1))

    def test_links(self):
        try:
            (self.roots["Codex"]/"outside").symlink_to(self.dest, target_is_directory=True)
            (self.dest/"alias").symlink_to(self.roots["Codex"], target_is_directory=True)
            (self.roots["Codex"]/"link.jsonl").symlink_to(self.files[2])
        except OSError as e:
            self.skipTest(str(e))
        self.assertIn("Unavailable 2", self.command())
        self.command("save", self.dest/"alias", code=1)
        self.incomplete(self.command("save", self.dest, code=1), self.roots["Codex"]/"link.jsonl")

    def test_interrupted(self):
        with patch.object(h, "copy_checked", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.command("save", self.dest)
        self.assertTrue(list(self.dest.rglob("INCOMPLETE")))

    def test_checksum(self):
        original = h.hash_prefix
        def corrupt(stream, length, output=None):
            value = original(stream, length, output)
            if self.dest in Path(stream.name).parents:
                return b"wrong"
            return value
        with patch.object(h, "hash_prefix", corrupt):
            out = self.command("save", self.dest, code=1)
        self.assertIn("checksum mismatch", out)
        self.incomplete(out, self.files[0])

    def incomplete(self, out, path):
        self.assertIn("Incomplete backup", out)
        self.assertNotIn("Saved and checked", out)
        self.assertIn(str(path), out)
        self.assertIn(str(path), next(self.dest.rglob("INCOMPLETE")).read_text(encoding="utf-8"))

    def test_private_totals(self):
        out = self.command("--totals", "save", self.dest, "--dry-run")
        for private in ["Мои файлы", "Мой проект", "Hidden", "test.jsonl"]:
            self.assertNotIn(private, out)

    def test_mutation_between_scan_and_copy(self):
        original = h.copy_checked
        def stale(session, path):
            if session.path == self.files[0]:
                session.size += 1
            original(session, path)
        with patch.object(h, "copy_checked", stale):
            out = self.command("save", self.dest, code=1)
        self.assertIn("source shrank", out)
        self.incomplete(out, self.files[0])

    def test_grouping(self):
        first = self.files[0]
        second = first.with_name("two.jsonl")
        second.write_bytes(first.read_bytes().replace(b"01-02", b"01-31"))
        self.assertIn("2026-01 2 sessions 2026-01-02 to 2026-01-31", self.command())

    def test_malformed_date_private(self):
        path = self.files[0]
        path.write_bytes(path.read_bytes().replace(b"2026-01-02", b"Personal"))
        out = self.command()
        self.assertIn("1 damaged or unknown", out)
        self.assertNotIn("Personal", out)

    def test_compressed(self):
        path = self.roots["Codex archive"] / "old.jsonl.zst"
        path.write_bytes(b"\x28\xb5\x2f\xfdHidden Banana")
        self.assertIn("1 compressed", self.command())
        out = self.command("search", "banana")
        self.assertIn("Could not search 1 compressed", out)
        self.assertIn("Matching 3", out)
        self.assertIn("1 copied, not recognised", self.command("save", self.dest))
        self.assertEqual(next(self.dest.rglob("*.zst")).read_bytes(), path.read_bytes())

    def test_overlong(self):
        path = self.files[0]
        with path.open("ab") as stream:
            stream.write(b"x" * 3000 + b'\n{"type":"user","text":"Later"}\n')
        with patch.object(h, "MAX_LINE", 512), patch.object(h, "CHUNK", 80):
            out = self.command("search", "Later")
            self.assertIn("1 over-long", out)
            self.assertIn("Matching 1", out)
            self.assertIn("1 copied, not recognised", self.command("save", self.dest))
        self.assertEqual(next(self.dest.rglob("Claude Code/*/*.jsonl")).read_bytes(), path.read_bytes())

    def test_growing(self):
        original = h.scan
        def earlier(*args):
            for s in original(*args):
                if s.path == self.files[0]:
                    s.size -= 4
                    s.digest = h.hashlib.sha256(s.path.read_bytes()[:-4]).digest()
                yield s
        with patch.object(h, "scan", earlier):
            self.assertIn("1 still open", self.command("save", self.dest))
        copy = next(self.dest.rglob("Claude Code/*/*.jsonl"))
        self.assertEqual(copy.read_bytes(), self.files[0].read_bytes()[:-4])
        self.assertFalse(list(self.dest.rglob("INCOMPLETE")))

    def test_changed_prefix(self):
        original = h.copy_checked
        def changed(session, target):
            if session.path == self.files[0]:
                session.digest = bytes(32)
            original(session, target)
        with patch.object(h, "copy_checked", changed):
            out = self.command("save", self.dest, code=1)
        self.incomplete(out, self.files[0])
        self.assertIn("source changed", out)

    def test_size_and_summary(self):
        self.assertEqual("1.30 GB", h.size(1300000000))
        self.assertEqual("130.00 MB", h.size(130000000))
        self.assertIn("3 dated sessions from 02 Jan 2026", self.command().splitlines()[-1])

    def test_large_file(self):
        path = self.files[1].with_name("large.jsonl")
        with path.open("wb") as stream:
            stream.write(self.files[1].read_bytes())
            stream.seek(129 << 20)
            stream.write(b'\n{"type":"event_msg","text":"aftergap"}\n')
        self.assertIn("4 dated sessions", self.command())
        self.assertIn("Matching 1", self.command("search", "aftergap"))
        self.assertIn("SHA-256 4 files", self.command("save", self.dest))
        self.assertEqual(self.digest(path), self.digest(next(self.dest.rglob(path.name))))

    def test_no_space_summary(self):
        with patch.object(h.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            out = self.command("--totals", "save", self.dest, "--dry-run", code=1)
            self.assertIn("Insufficient space", out.splitlines()[-1])
            self.assertFalse(list(self.dest.iterdir()))

    def test_genuine_append_after_inventory(self):
        def unexpected(path, err):
            self.fail(str(err))
        sessions = list(h.scan(self.roots, "", unexpected, saving=True))
        session = next(s for s in sessions if s.path == self.files[0])
        before = session.path.read_bytes()
        with session.path.open("ab") as writer:
            writer.write(b"new bytes")
        snapshot = self.snapshot()
        target = self.dest / "open.jsonl"
        h.copy_checked(session, target)
        self.assertTrue(session.grew)
        self.assertEqual(before, target.read_bytes())
        self.assertEqual(snapshot, self.snapshot())

    def test_only_unreadable(self):
        with patch.object(h, "regular", side_effect=PermissionError(13, "Permission denied")):
            out = self.command("save", self.dest, code=1)
        self.assertIn("3 missing or unverified", out)
        for path in self.files:
            self.incomplete(out, path)

    def test_interruption_list(self):
        original = h.copy_checked
        completed = []
        def stop(session, target):
            if completed:
                raise KeyboardInterrupt
            original(session, target)
            completed.append(session.path)
        with patch.object(h, "copy_checked", stop):
            with self.assertRaises(KeyboardInterrupt):
                self.command("save", self.dest)
        log = next(self.dest.rglob("INCOMPLETE")).read_text(encoding="utf-8")
        for path in self.files:
            self.assertEqual(str(path) in log, path not in completed)

    def test_plain_zst(self):
        path = self.roots["Codex"] / "session.zst"
        path.write_bytes(b"compressed fixture")
        self.assertIn("1 compressed", self.command())
        self.command("save", self.dest)
        self.assertEqual(path.read_bytes(), next(self.dest.rglob("*.zst")).read_bytes())
