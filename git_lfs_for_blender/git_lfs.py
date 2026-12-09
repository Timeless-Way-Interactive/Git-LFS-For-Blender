"""Git LFS operations. This module can run outside Blender."""

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path


_lfs_commands = threading.Lock()


class LockError(Exception):
    pass


@dataclass(frozen=True)
class Status:
    state: str
    message: str
    lock_id: str = ""


def git(directory, *args, timeout=5, missing_repo_ok=False):
    env = dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    if sys.platform == "darwin":
        # GUI apps may have none of the Homebrew paths from the user's shell.
        env["PATH"] = os.pathsep.join((env.get("PATH", os.defpath), "/opt/homebrew/bin", "/usr/local/bin"))
    executable = shutil.which("git", path=env.get("PATH"))
    if not executable:
        raise LockError("Git was not found on PATH. Install Git and restart Blender.")
    # An editor launched from a Git command may inherit another worktree's index or config.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX"):
        env.pop(name, None)
    try:
        result = subprocess.run(
            [executable, *args],
            cwd=directory,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise LockError("Git timed out. Check the connection and refresh lock status.") from exc
    except OSError as exc:
        raise LockError(f"Could not run Git: {exc}") from exc
    if result.returncode:
        if missing_repo_ok and "not a git repository" in result.stderr.lower():
            return None
        detail = result.stderr.strip().splitlines()
        raise LockError(detail[0] if detail else f"Git exited with status {result.returncode}.")
    return result.stdout


@dataclass(frozen=True)
class Asset:
    path: Path
    root: Path
    relative_path: str

    def lfs(self, *args):
        # Git LFS updates its local lock cache even when verifying status.
        with _lfs_commands:
            return git(self.root, "lfs", *args, timeout=15)

    def status(self):
        try:
            locks = json.loads(self.lfs("locks", "--verify", "--json"))
            ours, theirs = locks["ours"], locks["theirs"]
            ours = [] if ours is None else ours
            theirs = [] if theirs is None else theirs
            if not isinstance(ours, list) or not isinstance(theirs, list):
                raise ValueError("expected lists")
            for lock in ours:
                if lock["path"] == self.relative_path:
                    return Status("owned", "Checked out by you.", str(lock["id"]))
            for lock in theirs:
                if lock["path"] == self.relative_path:
                    owner = (lock.get("owner") or {}).get("name") or "another user"
                    return Status("other", f"Checked out by {owner}.")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise LockError("Git LFS returned invalid lock data.") from exc
        return Status("available", "Available to check out.")

    def set_writable(self, writable):
        mode = self.path.stat().st_mode
        if not stat.S_ISREG(mode):
            raise LockError("The save destination is no longer a regular file.")
        write_bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
        new_mode = mode | stat.S_IWUSR if writable else mode & ~write_bits
        if new_mode != mode:
            self.path.chmod(stat.S_IMODE(new_mode))


def find_asset(filepath):
    if not filepath:
        return Status("unmanaged", "Save the file before checking it out.")
    path = Path(filepath).resolve()
    if not path.is_file():
        return Status("unmanaged", "Only existing Blender files can be checked out.")
    root = git(path.parent, "rev-parse", "--show-toplevel", missing_repo_ok=True)
    if root is None:
        return Status("unmanaged", "This file is outside a Git worktree.")
    root = Path(root.removesuffix("\n")).resolve()
    pathspec = path.relative_to(root).as_posix()
    indexed = git(root, "--literal-pathspecs", "ls-files", "-z", "--", pathspec)
    if not indexed:
        return Status("unmanaged", "Add and commit this file before checking it out.")
    # ls-files supplies the index spelling used by the server, including on Windows.
    relative_path = indexed.split("\0", 1)[0]
    attrs = git(root, "check-attr", "-z", "filter", "lockable", "--", relative_path).split("\0")
    if attrs[2::3] != ["lfs", "set"]:
        return Status("unmanaged", "Git attributes must set filter=lfs and lockable for this file.")
    return Asset(path, root, relative_path)


def run_action(filepath, action, online, expected_id=""):
    try:
        asset = find_asset(filepath)
        if isinstance(asset, Status):
            return asset
        if not online:
            raise LockError("Enable Online Access in Blender to use Git LFS locking.")
        status = asset.status()
        if action == "checkout":
            if status.state == "other":
                return status
            if status.state == "available":
                # The server arbitrates simultaneous checkouts. A leading ./ protects dash names.
                asset.lfs("lock", "--json", "--", f"./{asset.relative_path}")
                status = asset.status()
                if status.state != "owned":
                    raise LockError("Checkout could not be verified. Refresh lock status.")
            asset.set_writable(True)
        elif action == "release":
            if status.state != "owned" or status.lock_id != expected_id:
                raise LockError("The lock changed. Refresh lock status before releasing it.")
            changes = git(
                asset.root, "--literal-pathspecs", "status", "--porcelain=v1",
                "--", asset.relative_path,
            )
            if changes:
                return Status("owned", "Commit and push this file before releasing it.", status.lock_id)
            asset.lfs("unlock", "--json", f"--id={status.lock_id}")
            asset.set_writable(False)
            return Status("available", "Checkout released.")
        return status
    except (LockError, OSError, ValueError) as exc:
        return Status("error", str(exc))


def guard_save(filepath, online):
    """Set the destination's write flag before Blender checks it."""
    try:
        asset = find_asset(filepath)
        if isinstance(asset, Status):
            return asset
    except (LockError, OSError, ValueError) as exc:
        return Status("error", str(exc))

    try:
        if not online:
            raise LockError("Enable Online Access in Blender to verify this checkout.")
        status = asset.status()
    except LockError as exc:
        status = Status("error", str(exc))

    try:
        asset.set_writable(status.state == "owned")
    except (LockError, OSError) as exc:
        return Status("error", f"Could not update the file's write permission: {exc}")
    return status
