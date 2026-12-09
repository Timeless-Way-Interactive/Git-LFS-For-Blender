# Git LFS for Blender

Check out a tracked `.blend` file exclusively from **File → Git LFS**. Blender displays the lock owner and checks with the Git LFS server before overwriting a tracked, lockable file. Other Git LFS clients see the same lock.

## Install

This extension requires Blender 4.5 or later, Git and Git LFS 3.x on Blender’s `PATH`, and a remote with the Git LFS locking API. Run `git lfs install` and authenticate to the repository with your usual Git credential helper or SSH setup. Enable **Online Access** in Blender’s preferences to use the server.

To build an installable extension ZIP from a checkout, run this command from the repository root.

```sh
blender --command extension build --source-dir git_lfs_for_blender
```

In Blender, choose **Edit → Preferences → Add-ons → Install from Disk** and select the ZIP. TWI Blender bundles the extension and enables it for new preferences.

## Work on a shared file

Your team sets the policy in `.gitattributes`. For example, run `git lfs track --lockable "*.blend"` and commit the resulting rule. If the repository already tracks `.blend` files with LFS, add the `lockable` attribute to the existing rule. The extension uses the worktree containing the save destination and Git LFS’s configured push remote.

1. Sync your worktree and open the file. Under **File → Git LFS**, choose **Check Out** before editing. Use **Refresh Lock Status** to update the owner displayed in the menu.
2. Save, commit, and push while you hold the lock. A file with uncommitted changes cannot be released through the extension.
3. Choose **Release Checkout** after your push completes. Locks stay on the server when you close Blender. A checked-out file can also be released from a Git LFS client.

For a new asset, save it first, add it to Git, and commit and push it so the team can check it out. A save to a new path does not automatically acquire a lock. When the server is unavailable or ownership cannot be verified, save a copy to a new path to keep your work.

## Save protection

The extension verifies the destination of Save, Save As, and Save Copy for existing files tracked with both `filter=lfs` and `lockable`. It uses the working copy’s read-only flag and Blender’s standard writable-file check. Blender can still edit the open scene in memory. This workflow assumes a normal user account and a filesystem that honors write permissions. Git LFS recognizes ownership by the authenticated account, so teammates should use separate accounts.

For enforcement when pushing from any Git client, keep Git LFS’s pre-push hook installed and enable verification for the repository’s LFS endpoint. See the [Git LFS file locking guide](https://github.com/git-lfs/git-lfs/wiki/File-Locking).

## Test

Run the smoke test from a checkout with Git, Git LFS, and Blender installed. It uses a temporary worktree and local lock server with two identities.

```sh
blender -b --factory-startup --online-mode --python-exit-code 1 --python tests/blender_checkout.py
```
