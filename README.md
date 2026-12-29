# Find and save your AI agents’ history

Missing a chat after an update? Check what Claude Code and Codex still have on this computer, including archived Codex sessions.

Save `history.py`, open a terminal in its folder and run this with Python 3.9 or newer. On Windows use `py -3` instead of `python3`. Tested on Linux only.

```sh
python3 history.py
```

The last line tells you how much history was found. Above it you’ll see project folders, months, sizes and file counts. Separate child sessions count separately. No messages appear.

- **Search** — Add `search invoice` to the command. Add `--excerpts` only to show private text. Search reports compressed files and damaged or very long lines it couldn’t check.
- **Save** — Close the apps if possible. Add `save "/path/to/private disk" --dry-run` using an existing folder. Check the space needed. Remove `--dry-run` to create a dated folder and verify each copy with SHA-256.
- **Check the result** — “copied, not recognised” means the file was preserved even though the tool couldn’t read all its contents. This includes compressed files. For a growing file, only bytes present at scan time are saved. If you see `INCOMPLETE`, open it for the missing or unverified paths and retry.

**Keep it private.** The tool works offline and leaves originals alone. Copies are unencrypted and may contain everything typed or pasted, including client details. Use only a trusted private disk. Paths can also identify clients.

It cannot restore the app list, recover deleted files or read cloud chats. Claude Cowork is not supported yet.

Next step — use the free [8Hats Checkup](https://8hats.ai/checkup?utm_source=github&utm_medium=referral&utm_campaign=history_tool&utm_content=readme_checkup) to review how you work with AI agents.
