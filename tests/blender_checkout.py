"""Run with blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_checkout.py."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import addon_utils
import bpy


class Locks(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def respond(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/vnd.git-lfs+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        identity, route = self.path.split("/", 2)[1:]
        locks = self.server.locks
        if self.server.offline:
            self.respond(403, {"message": "Lock service unavailable"})
        elif route == "locks/verify":
            ours = [lock for lock in locks.values() if lock["owner"]["name"] == identity]
            theirs = [lock for lock in locks.values() if lock["owner"]["name"] != identity]
            self.respond(200, {"ours": ours, "theirs": theirs})
        elif route == "locks":
            path = request["path"]
            if any(lock["path"] == path for lock in locks.values()):
                self.respond(409, {"message": "Already checked out"})
                return
            lock_id = str(self.server.next_id)
            self.server.next_id += 1
            lock = {
                "id": lock_id, "path": path, "owner": {"name": identity},
                "locked_at": "2026-01-01T00:00:00Z",
            }
            locks[lock_id] = lock
            self.respond(201, {"lock": lock})
        elif route.endswith("/unlock"):
            lock_id = route.split("/")[1]
            lock = locks.get(lock_id)
            if lock is None or lock["owner"]["name"] != identity:
                self.respond(403, {"message": "Lock not owned by this user"})
                return
            del locks[lock_id]
            self.respond(200, {"lock": lock})
        else:
            self.respond(404, {"message": "Unexpected route"})


def git(repo, *args):
    subprocess.run(
        ["git", *args], cwd=repo, check=True, timeout=15,
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
    )


def assert_save_blocked(asset, *, copy=False):
    original = asset.read_bytes()
    asset.chmod(stat.S_IREAD | stat.S_IWRITE)
    try:
        if copy:
            result = bpy.ops.wm.save_as_mainfile(filepath=str(asset), copy=True)
        else:
            result = bpy.ops.wm.save_mainfile()
        assert result == {"CANCELLED"}, result
    except RuntimeError as exc:
        assert "not writable" in str(exc), str(exc)
    finally:
        assert asset.read_bytes() == original
        assert not asset.stat().st_mode & stat.S_IWUSR
        asset.chmod(stat.S_IREAD | stat.S_IWRITE)


def finish_request(addon):
    addon._pending[2].result(timeout=30)
    addon._finish_request()
    return addon._status


def main():
    assert bpy.app.online_access, "Pass --online-mode to Blender."
    if "--bundled" in sys.argv:
        module = "bl_ext.system.git_lfs_for_blender"
        assert addon_utils.check(module) == (True, True), "Extension did not start by default"
        addon = sys.modules[module]
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        addon = addon_utils.enable("git_lfs_for_blender")
        assert addon is not None, "Could not enable the add-on"

    with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Locks) as server:
        server.locks, server.next_id, server.offline = {}, 1, False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            repo = Path(directory) / "worktree"
            repo.mkdir()
            git(repo, "init", "--quiet")
            git(repo, "config", "user.email", "artist@example.invalid")
            git(repo, "config", "user.name", "Artist")
            git(repo, "config", "commit.gpgSign", "false")
            git(repo, "lfs", "install", "--local")
            git(repo, "lfs", "track", "--lockable", "*.blend")
            url = f"http://127.0.0.1:{server.server_port}"
            git(repo, "config", "lfs.url", f"{url}/alice")
            asset = repo / "-asset café.blend"
            second = repo / "linked scene.blend"
            assert bpy.ops.wm.save_as_mainfile(filepath=str(second)) == {"FINISHED"}
            finish_request(addon)
            assert bpy.ops.wm.save_as_mainfile(filepath=str(asset)) == {"FINISHED"}
            finish_request(addon)
            git(repo, "add", ".")
            git(repo, "commit", "--quiet", "-m", "Add the test scenes")

            assert bpy.ops.git_lfs.refresh() == {"FINISHED"}
            assert finish_request(addon).state == "available"
            assert_save_blocked(asset)
            assert bpy.ops.git_lfs.checkout() == {"FINISHED"}
            lock = finish_request(addon)
            assert lock.state == "owned", lock
            assert bpy.ops.wm.save_mainfile() == {"FINISHED"}
            assert addon.git_lfs.run_action(str(asset), "release", True, "stale-id").state == "error"
            bpy.context.scene["edited"] = True
            assert bpy.ops.wm.save_mainfile() == {"FINISHED"}
            dirty = addon.git_lfs.run_action(str(asset), "release", True, lock.lock_id)
            assert dirty.state == "owned" and "Commit and push" in dirty.message, dirty
            git(repo, "add", "--", asset.name)
            git(repo, "commit", "--quiet", "-m", "Edit the asset")

            git(repo, "config", "lfs.url", f"{url}/bob")
            assert bpy.ops.git_lfs.refresh() == {"FINISHED"}
            other = finish_request(addon)
            assert other.state == "other" and "alice" in other.message, other
            assert_save_blocked(asset)
            assert addon.git_lfs.run_action(str(asset), "checkout", True).state == "other"
            assert addon.git_lfs.run_action(str(asset), "release", True, lock.lock_id).state == "error"
            assert_save_blocked(second, copy=True)
            assert bpy.ops.wm.save_as_mainfile(filepath=str(Path(directory) / "recovery.blend"), copy=True) == {
                "FINISHED"
            }

            git(repo, "config", "lfs.url", f"{url}/alice")
            assert bpy.ops.git_lfs.refresh() == {"FINISHED"}
            assert finish_request(addon).state == "owned"
            server.offline = True
            assert_save_blocked(asset)
            server.offline = False
            assert bpy.ops.git_lfs.refresh() == {"FINISHED"}
            assert finish_request(addon).state == "owned"
            assert bpy.ops.git_lfs.release(filepath=str(asset), lock_id=lock.lock_id) == {"FINISHED"}
            assert finish_request(addon).state == "available"
            assert not server.locks and not asset.stat().st_mode & stat.S_IWUSR
            asset.chmod(stat.S_IREAD | stat.S_IWRITE)
        finally:
            server.shutdown()
            thread.join()
    print("Git LFS checkout smoke test passed.")


main()
