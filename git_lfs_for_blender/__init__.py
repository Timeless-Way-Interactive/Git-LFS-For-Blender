"""Blender UI and save integration for Git LFS file locking."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import bpy
from bpy.app.handlers import persistent
from bpy.props import StringProperty

from .git_lfs import Status, guard_save, run_action


_executor = None
_pending = None
_status = None
_status_path = ""


def _set_status(filepath, status):
    global _status, _status_path
    _status_path, _status = filepath, status


def _finish_request():
    global _pending
    if _pending is None:
        return None
    filepath, action, future = _pending
    if not future.done():
        return 0.2
    _pending = None
    if bpy.data.filepath == filepath:
        status = future.result()
        _set_status(filepath, status)
        if action != "refresh" or status.state == "error":
            print(f"Git LFS: {status.message}", flush=True)
    else:
        _refresh_current_file()
        if _pending is not None:
            return 0.2
    return None


def _request(action="refresh", expected_id=""):
    global _pending
    if _pending is not None:
        return False
    filepath = bpy.data.filepath
    if not filepath:
        _set_status(filepath, Status("unmanaged", "Save the file before checking it out."))
        return False
    future = _executor.submit(run_action, filepath, action, bpy.app.online_access, expected_id)
    _pending = filepath, action, future
    if not bpy.app.timers.is_registered(_finish_request):
        bpy.app.timers.register(_finish_request, first_interval=0.2, persistent=True)
    return True


def _refresh_current_file():
    _set_status("", None)
    _request()


@persistent
def _load_post(_filepath):
    _refresh_current_file()


@persistent
def _save_pre(filepath):
    # A release started here must finish before we check the server and write.
    if _pending is not None:
        pending_path, action, future = _pending
        if filepath and action == "release" and Path(pending_path).resolve() == Path(filepath).resolve():
            future.result()

    status = guard_save(filepath, bpy.app.online_access)
    if status.state not in {"owned", "unmanaged"}:
        print(f"Git LFS: {status.message}", flush=True)
    if bpy.data.filepath == filepath:
        _set_status(filepath, status)


@persistent
def _save_post(_filepath):
    if bpy.data.filepath != _status_path:
        _refresh_current_file()


class GITLFS_OT_refresh(bpy.types.Operator):
    bl_idname = "git_lfs.refresh"
    bl_label = "Refresh Lock Status"
    bl_description = "Verify who holds the current file's lock"

    @classmethod
    def poll(cls, _context):
        return bool(bpy.data.filepath) and _pending is None

    def execute(self, _context):
        _request()
        return {"FINISHED"}


class GITLFS_OT_checkout(bpy.types.Operator):
    bl_idname = "git_lfs.checkout"
    bl_label = "Check Out"
    bl_description = "Acquire an exclusive Git LFS lock for the current Blender file"

    @classmethod
    def poll(cls, _context):
        return (
            _pending is None and _status is not None and _status.state == "available"
            and _status_path == bpy.data.filepath
        )

    def execute(self, _context):
        _request("checkout")
        return {"FINISHED"}


class GITLFS_OT_release(bpy.types.Operator):
    bl_idname = "git_lfs.release"
    bl_label = "Release Checkout"
    bl_description = "Release your Git LFS lock after pushing the file"

    filepath: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    lock_id: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, _context):
        return (
            _pending is None and _status is not None and _status.state == "owned"
            and _status_path == bpy.data.filepath
        )

    def invoke(self, context, _event):
        if bpy.data.is_dirty:
            self.report({"WARNING"}, "Save, commit, and push your changes before releasing checkout.")
            return {"CANCELLED"}
        self.filepath = bpy.data.filepath
        self.lock_id = _status.lock_id
        return context.window_manager.invoke_confirm(
            self, _event, message="Release the lock after committing and pushing your changes."
        )

    def execute(self, _context):
        if self.filepath != bpy.data.filepath or self.lock_id != _status.lock_id:
            self.report({"WARNING"}, "The file or lock changed. Refresh lock status.")
            return {"CANCELLED"}
        if bpy.data.is_dirty:
            self.report({"WARNING"}, "Save, commit, and push your changes before releasing checkout.")
            return {"CANCELLED"}
        _request("release", self.lock_id)
        return {"FINISHED"}


class GITLFS_MT_file(bpy.types.Menu):
    bl_idname = "GITLFS_MT_file"
    bl_label = "Git LFS"

    def draw(self, _context):
        layout = self.layout
        if _pending is not None:
            layout.label(text="Contacting Git LFS…", icon="TIME")
        elif _status is not None and _status_path == bpy.data.filepath:
            icon = {
                "owned": "UNLOCKED",
                "available": "LOCKED",
                "other": "LOCKED",
                "error": "ERROR",
            }.get(_status.state, "INFO")
            layout.label(text=_status.message, icon=icon)
        else:
            layout.label(text="Refresh to check lock status.", icon="INFO")
        layout.separator()
        layout.operator(GITLFS_OT_checkout.bl_idname)
        layout.operator(GITLFS_OT_release.bl_idname)
        layout.operator(GITLFS_OT_refresh.bl_idname)


def _draw_file_menu(self, _context):
    self.layout.menu(GITLFS_MT_file.bl_idname)


_classes = (GITLFS_OT_refresh, GITLFS_OT_checkout, GITLFS_OT_release, GITLFS_MT_file)
_handlers = (("load_post", _load_post), ("save_pre", _save_pre), ("save_post", _save_post))


def register():
    global _executor
    for cls in _classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file.append(_draw_file_menu)
    for name, handler in _handlers:
        getattr(bpy.app.handlers, name).append(handler)
    _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="git-lfs")
    # Blender restricts bpy.data during register(). Refresh after startup returns.
    bpy.app.timers.register(_refresh_current_file)


def unregister():
    global _executor, _pending
    for timer in (_refresh_current_file, _finish_request):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    _executor.shutdown(wait=False, cancel_futures=True)
    _executor, _pending = None, None
    _set_status("", None)
    for name, handler in _handlers:
        getattr(bpy.app.handlers, name).remove(handler)
    bpy.types.TOPBAR_MT_file.remove(_draw_file_menu)
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
