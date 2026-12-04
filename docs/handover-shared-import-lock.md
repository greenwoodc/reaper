# Handover: take the shared beets import lock, and two config changes to know about

**From:** the homelab session in `~/Code/ubuntwo` (server `ubuntwo`), 4 Dec 2026
**For:** an agent working in `~/Code/reaper`
**Replies to:** `2026-12-04-reaper-shared-beets-docker.md` (the "SQLite contention" risk)

This is a code task in the Reaper repo. Work on a branch and open a PR. **Do not change anything on the server**; read-only ssh to `chris@ubuntwo` is fine. The user deploys.

## 1. The shared import lock (do this)

The Nicotine watcher is being rewritten (ubuntwo plan `docs/superpowers/plans/2026-12-04-import-pipeline-hardening.md`). Before every `beet import`, it takes an exclusive lock on a shared file. Reaper must take the same lock, so the two never write `/opt/beets/library.db` at the same time.

**The contract.** Treat it as fixed; agree any change with the ubuntwo session first.
- **File:** `/opt/beets/import.lock`. It's inside the `/opt/beets` bind mount Reaper already has, at the same path.
  - The watcher's installer creates it (`chris:chris`, mode 0664, uid/gid 1000, which matches Reaper's PUID/PGID).
  - If it's missing, create it (`os.open(path, os.O_RDWR | os.O_CREAT, 0o664)`). Don't fail because it's missing.
- **Kind:** an exclusive `flock(2)`: `fcntl.flock(fd, fcntl.LOCK_EX)`.
  - Not `fcntl.lockf` or POSIX record locks: they don't interact with `flock` on Linux.
  - `flock` works across the container's bind mount, because both processes share the host kernel.
- **Scope:** hold it from just before the library pre-check (`find_library_duplicates`, `core/beets_import.py:249`) until `beet import` returns (`run_beet`, line 274).
  - The pre-check deletes downloads based on what the library contains, so the library mustn't change between the check and the import.
  - Don't hold it while downloading.
- **Waiting:** poll with `LOCK_EX | LOCK_NB` every few seconds, for up to **30 minutes**.
  - On timeout, don't import. Leave the downloads in `incoming/reaper`, and report a clear error in the job output and the UI, such as "another import holds /opt/beets/import.lock".
  - The watcher behaves the same way: it waits 30 minutes, then alerts.
- **Release:** close the fd. Always, including on exceptions (`try/finally`, or a context manager).

**Tests to add** (next to `tests/test_run_import.py`, using the injectable `run_beet` that's already there):
- `run_import` takes the lock before the pre-check and releases it after `run_beet`. Prove it by having a fake `run_beet` check, with `LOCK_NB` from another fd, that the lock is held.
- While the test holds the lock, `run_import` with a short timeout (make it a parameter) doesn't call `run_beet`, keeps the downloads, and returns or raises a "lock held" error that the UI shows.
- The lock is released when `run_beet` raises.
- A missing lock file is created.

## 2. Two shared-config changes that affect Reaper (know these)

`/opt/beets/config.yaml` is managed in the ubuntwo repo (`tools/beets/config.yaml`). Since 16:40 on 4 Dec it has:
- **`quiet_fallback: asis`.** Your handover listed `skip`, but it's now `asis`.
  - A singleton with no confident MusicBrainz match is **imported as-is** (`Non-Album/$artist/$title`), not left in `incoming/reaper`.
  - So the "no confident MusicBrainz match" leftover reason in `run_import` won't fire under the shared config any more. That's fine, but check that the UI wording and the tests don't assume it always can.
  - It's only "not imported" now if beets errors, or if the file is a skipped duplicate (logged as `duplicate-keep`, which you already handle).
- **`move: yes` is also the default for `beet modify`, `update` and `mbsync`.**
  - Anyone running those inside the container (`docker compose exec reaper-backend beet ...`) moves files unless they pass `-M`.
  - Not an issue for Reaper's code, which only runs `beet import`. Worth a line in the README section on running beets by hand.

Your existing checks still pass against the live config: `duplicate_action: skip`, `move` and `write` set to `yes`, `musicbrainz` in plugins, and the library exists. The config also now uses the built-in `inline` plugin (`item_fields: multidisc`); your container's beets 2.14.1 already lists it.

## 3. Optional: an ntfy alert when a Reaper import fails

The watcher alerts through `/usr/local/bin/notify.sh`, which posts to `https://ntfy.sh/<topic>`, with the topic stored in `/etc/ntfy-topic`. Neither file is mounted in the container.

If you add alerts:
- Read the topic from Reaper's `.env` (for example `REAPER_NTFY_TOPIC`). Leave alerts off when it's empty.
- POST with headers `Title`, `Priority: high` and `Tags: rotating_light`.
- Send only on import failure or lock timeout, not on success, and not on duplicates (those are expected).
- Ask the user for the topic value; don't copy it from the server into the repo.

## Acceptance
- [ ] Lock taken around the pre-check and import, released on every path, and created if it's missing. Tests as above.
- [ ] A lock timeout leaves the downloads in place and is shown in the UI.
- [ ] Nothing assumes `quiet_fallback: skip`, and the tests still pass with `asis`.
- [ ] README: the lock (what it is, and that manual `beet import` runs should take it with `flock /opt/beets/import.lock beet import ...`) and the `-M` note.
- [ ] A branch and a PR. Don't deploy: the user deploys after the watcher's side is installed, though either side can go first, since the lock is created on demand.
