#!/usr/bin/env python3
"""Guarded rclone wrapper for Drive-backed CFS reads and writes.

Every read-modify-write of an existing CFS file on Google Drive goes through
the Drive API (the rclone CLI), never through a FUSE mount such as ~/gdrive:
a mount can serve a stale listing or a body cut to a stale size.

Subcommands print one JSON line on success. A guard failure exits 2 with
REFUSED: on stderr; a guard that fails before the upload leaves the remote
untouched. Exit 3 with CONFLICT: means another writer got in the way and
everything is left as it is (never rolled back over): after our upload the
remote held its content, a --create left a same-name twin, or append ran out
of retries (its lines are not in the log).

  read REMOTE LOCAL [--state STATE]   rclone cat into LOCAL; STATE records
                                      id/size/md5/modtime for a later write
  write LOCAL REMOTE (--base STATE | --expect-md5 MD5 | --create)
                                      validate, compare-and-swap, copyto,
                                      verify; roll back only our own bad upload
  append FRAGMENT REMOTE [--create] [--settle S]
                                      read via the API, append, guarded write;
                                      re-read and retry on a concurrent change;
                                      after S seconds check ours is still there
                                      (refuse, not re-append, if the name is gone)
  moveto SRC DST                      rename one object; refuse if DST exists
  trash REMOTE [--id ID]              move one object to Drive trash and
                                      confirm it in the trash listing
  restore REMOTE_DIR --id ID [--name NEW]
                                      bring a trashed object back under its name
                                      (strips .cfs-trash-<ID>) or NEW; refuses,
                                      moving nothing, if that name is taken
  lsjson REMOTE_DIR                   authoritative listing; refuse on
                                      same-name duplicates

Never reads credentials: rclone owns authentication. Set CFS_DRIVE_RCLONE to
use another rclone binary (the tests do).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import random
import subprocess  # noqa: S404 - rclone is the API client; argv lists only
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

RCLONE = os.environ.get("CFS_DRIVE_RCLONE", "rclone")
NOT_FOUND = ("directory not found", "object not found", "file not found")
TEXT_SUFFIXES = (".md", ".log", ".yaml", ".yml", ".txt", ".json", ".csv")
# append retries: the wait before retry k (k = 1..N) is drawn from [cap/2, cap] with
# cap = min(BACKOFF_CAP, BACKOFF_BASE * 2 ** (k - 1)) ("equal jitter"), so writers that
# collided once spread out instead of colliding again in lockstep. With the default
# 10 retries the waits add up to 18.75-37.5 s; see README § append for the full budget.
APPEND_RETRIES = 10
BACKOFF_BASE = 0.5
BACKOFF_CAP = 5.0


class Refused(Exception):
    """A guard failed; the message says which and what state was left."""


class Changed(Refused):
    """The remote changed before our upload; nothing was written (retryable)."""


class Conflict(Refused):
    """After our upload the remote held another writer's content; left as is.

    `uploaded` holds the exact bytes of our upload and `upload_ok` whether rclone
    reported that upload as done (exit 0), so `append` can tell whether its own
    upload landed before someone else appended to it.
    """

    def __init__(
        self, msg: str, uploaded: bytes | None = None, upload_ok: bool = False
    ):
        super().__init__(msg)
        self.uploaded = uploaded
        self.upload_ok = upload_ok


def run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [RCLONE, *args], check=False, capture_output=True, text=True
    )
    if check and proc.returncode != 0:
        raise Refused(
            f"rclone {args[0]} failed (exit {proc.returncode}): {proc.stderr.strip()[-500:]}"
        )
    return proc


def split(remote: str) -> tuple[str, str]:
    """'gdrive:a/b/c.md' -> ('gdrive:a/b', 'c.md')."""
    if ":" not in remote:
        raise Refused(f"{remote} is not a remote path (expected <remote>:<path>)")
    head, _, path = remote.partition(":")
    path = path.rstrip("/")
    parent, name = posixpath.split(path)
    if not name:
        raise Refused(f"{remote} has no file name")
    return f"{head}:{parent}", name


def list_dir(remote_dir: str, trashed: bool = False) -> list[dict]:
    """All objects directly in a directory, duplicates included. Missing dir -> []."""
    args = ["lsjson", remote_dir, "--hash", "--no-mimetype"]
    if trashed:
        args.append("--drive-trashed-only")
    proc = run(args, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or "") + (proc.stdout or "")
        if any(s in err for s in NOT_FOUND):
            return []
        raise Refused(f"rclone lsjson {remote_dir} failed: {err.strip()[-500:]}")
    return json.loads(proc.stdout or "[]")


def objects(remote: str, trashed: bool = False) -> list[dict]:
    """Every object (file or folder) named exactly like REMOTE in its parent."""
    parent, name = split(remote)
    return [r for r in list_dir(parent, trashed) if r.get("Name") == name]


def one_file(rows: list[dict], remote: str) -> dict | None:
    if not rows:
        return None
    if len(rows) > 1:
        ids = [r.get("ID") for r in rows]
        raise Refused(
            f"{remote} has {len(rows)} same-name objects {ids}; resolve the duplicate first"
        )
    if rows[0].get("IsDir"):
        raise Refused(f"{remote} is a folder")
    return rows[0]


def md5_of(row: dict) -> str | None:
    return (row.get("Hashes") or {}).get("md5")


def state_of(row: dict | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.get("ID"),
        "size": row["Size"],
        "md5": md5_of(row),
        "modtime": row.get("ModTime"),
    }


def md5_bytes(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()  # noqa: S324 - Drive's content checksum


def emit(obj: dict) -> int:
    print(json.dumps({"ok": True, **obj}))
    return 0


def validate_body(local: str, data: bytes, binary: bool, text: bool = False) -> None:
    """All content checks run before anything is uploaded."""
    if not data:
        raise Refused(f"{local} is empty")
    if binary:
        return
    if not text and not local.endswith(TEXT_SUFFIXES):
        raise Refused(
            f"{local}: not a known text type; pass --text (a text file without a "
            "known suffix, e.g. a script) or --binary (skip text checks)"
        )
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Refused(f"{local} is not valid UTF-8 ({e})") from e
    if not data.endswith(b"\n"):
        raise Refused(f"{local} does not end with a newline")
    if b"\x00" in data:
        raise Refused(f"{local} contains NUL bytes")


def cat(remote: str) -> bytes:
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [RCLONE, "cat", remote], check=False, capture_output=True
    )
    if proc.returncode != 0:
        raise Refused(
            f"rclone cat {remote} failed: {proc.stderr.decode(errors='replace').strip()[-500:]}"
        )
    return proc.stdout


def cmd_read(remote: str, local: str, state_path: str | None) -> int:
    before = one_file(objects(remote), remote)
    if before is None:
        raise Refused(f"{remote} does not exist")
    data = cat(remote)
    after = one_file(objects(remote), remote)
    st = state_of(before)
    if state_of(after) != st:
        raise Refused(
            f"{remote} changed while reading ({st} -> {state_of(after)}); read again"
        )
    if len(data) != st["size"] or (st["md5"] and md5_bytes(data) != st["md5"]):
        raise Refused(
            f"{remote}: downloaded {len(data)} B md5 {md5_bytes(data)} != listed {st['size']} B {st['md5']}"
        )
    Path(local).write_bytes(data)
    st = {"remote": remote, **st}
    if state_path:
        Path(state_path).write_text(json.dumps(st, indent=2) + "\n")
    return emit({"read": remote, "local": local, **st})


def parse_time(value: str | None) -> float | None:
    """RFC 3339 from rclone (up to 9 fraction digits, Z or offset) -> epoch."""
    if not value:
        return None
    v = value.replace("Z", "+00:00")
    head, sep, frac = v.partition(".")
    if sep:
        n = 0
        while n < len(frac) and frac[n].isdigit():
            n += 1
        digits, tz = frac[:n], frac[n:]  # only the fraction; keep the zone
        v = f"{head}.{digits[:6].ljust(6, '0')}{tz}"
    try:
        return datetime.fromisoformat(v).timestamp()
    except ValueError:
        return None


def own_upload(
    remote: str, row: dict, data: bytes, mtime: float, cur_id: str | None
) -> bool:
    """True only if REMOTE still holds this run's own (possibly short) upload.

    Ours means: same ID as before (when there was one), the modtime rclone set
    from our upload file, and a body that is our bytes or a prefix of them.
    Another writer's upload fails at least one of these.
    """
    if row.get("IsDir") or row["Size"] > len(data):
        return False
    if cur_id and row.get("ID") and row.get("ID") != cur_id:
        return False
    t = parse_time(row.get("ModTime"))
    if t is None or abs(t - mtime) > 1.0:
        return False
    body = cat(remote)
    if md5_of(row) and md5_bytes(body) != md5_of(row):
        return False  # changed again while we looked
    return data.startswith(body)


def save_preimage(remote: str, cur: dict, pre: bytes, preimage_dir: str | None) -> Path:
    """Always keep the replaced body: in DIR if given, else in a temp folder."""
    d = (
        Path(preimage_dir)
        if preimage_dir
        else Path(tempfile.mkdtemp(prefix="cfs-drive-pre-"))
    )
    d.mkdir(parents=True, exist_ok=True)
    path = (
        d
        / f"{time.strftime('%Y%m%dT%H%M%S')}__{cur.get('ID') or 'noid'}__{split(remote)[1]}"
    )
    path.write_bytes(pre)
    return path


def copyto(src: str, dst: str) -> subprocess.CompletedProcess:
    # --ignore-times: upload even when size and modtime happen to match
    return run(["copyto", src, dst, "--ignore-times"], check=False)


def write_core(
    data: bytes,
    upload: str,
    mtime: float,
    remote: str,
    label: str,
    base: dict | None,
    create: bool,
    allow_shrink: bool,
    preimage_dir: str | None,
) -> dict:
    """Guarded upload of DATA (already validated, stored at UPLOAD with MTIME)."""
    want = {"size": len(data), "md5": md5_bytes(data)}
    cur = one_file(objects(remote), remote)
    if create:
        if cur is not None:
            raise Changed(
                f"--create but {remote} already exists (id {cur.get('ID')}); read it and pass --base"
            )
    else:
        if base is None:
            raise Refused("pass --base STATE (from `read`), --expect-md5, or --create")
        if cur is None:
            raise Refused(f"{remote} does not exist any more (expected {base})")
        now = state_of(cur)
        for k in ("id", "md5", "size", "modtime"):
            if base.get(k) is not None and base[k] != now[k]:
                raise Changed(
                    f"{remote} changed since it was read: {k} {base[k]} -> {now[k]}; re-read and redo the edit"
                )
        if not now["md5"]:
            raise Refused(f"{remote} has no md5 (Google-native file?); not supported")
        if want["size"] < now["size"] and not allow_shrink:
            raise Refused(
                f"{label} ({want['size']} B) is smaller than {remote} ({now['size']} B); "
                "a shrinking edit needs --allow-shrink (truncation guard)"
            )
        if want["md5"] == now["md5"]:
            return {"remote": remote, "id": now["id"], "unchanged": True, **want}

    pre_path = None
    pre_md5 = None
    if cur is not None:
        pre = cat(remote)
        pre_md5 = md5_bytes(pre)
        if pre_md5 != md5_of(cur):
            raise Changed(
                f"{remote}: pre-image md5 {pre_md5} != listed {md5_of(cur)}; nothing written"
            )
        pre_path = save_preimage(remote, cur, pre, preimage_dir)
        # last check, immediately before the upload
        if state_of(one_file(objects(remote), remote)) != state_of(cur):
            raise Changed(
                f"{remote} changed during the write preparation; nothing written"
            )

    up = copyto(upload, remote)
    after = objects(remote)
    problem = None
    if up.returncode != 0:
        problem = f"copyto failed (exit {up.returncode}): {up.stderr.strip()[-300:]}"
    elif len(after) != 1:
        problem = f"{len(after)} objects after copyto: {[r.get('ID') for r in after]}"
    else:
        got = state_of(after[0])
        if got["size"] != want["size"] or got["md5"] != want["md5"]:
            problem = f"uploaded {got['size']} B {got['md5']} != intended {want['size']} B {want['md5']}"
        elif cur is not None and got["id"] != cur.get("ID"):
            problem = f"id changed {cur.get('ID')} -> {got['id']}"
    if problem is None:
        return {
            "remote": remote,
            "id": after[0].get("ID"),
            "preimage": str(pre_path) if pre_path else None,
            "preimage_md5": pre_md5,
            **want,
        }

    keep = (
        f"pre-image kept at {pre_path} (md5 {pre_md5})"
        if pre_path
        else "new file, no pre-image"
    )
    ok_up = up.returncode == 0
    if len(after) > 1 and create:
        raise Conflict(
            f"{remote}: --create, but after the upload the name has {len(after)} objects "
            f"{[r.get('ID') for r in after]}: another writer created it at the same time. "
            "Nothing removed; merge the twins (read both by ID) and trash one with `trash --id`",
            uploaded=data,
            upload_ok=ok_up,
        )
    if len(after) > 1:
        raise Refused(f"{remote}: {problem}; NOT rolled back (duplicate names); {keep}")
    if not after:
        raise Refused(f"{remote}: {problem}; the name is gone; NOT rolled back; {keep}")
    row = after[0]
    if cur is not None and md5_of(row) == pre_md5:
        raise Refused(
            f"{remote}: {problem}; remote still holds the pre-image; nothing to roll back"
        )
    if not own_upload(remote, row, data, mtime, cur.get("ID") if cur else None):
        raise Conflict(
            f"{remote}: {problem}; the remote now holds {row['Size']} B {md5_of(row)} "
            f"(modtime {row.get('ModTime')}), which is neither this upload nor the pre-image: "
            f"another writer's edit. NOT rolled back; {keep}; re-read and redo the edit",
            uploaded=data,
            upload_ok=ok_up,
        )
    if cur is None or pre_path is None:
        raise Refused(
            f"{remote}: {problem}; it holds our own bad upload of a new file; fix by hand"
        )
    # Compare-and-swap before the rollback too: only replace our own upload.
    if state_of(one_file(objects(remote), remote)) != state_of(row):
        raise Conflict(
            f"{remote}: {problem}; changed again before rollback; NOT rolled back; {keep}",
            uploaded=data,
            upload_ok=ok_up,
        )
    rb = copyto(str(pre_path), remote)
    chk = objects(remote)
    ok = rb.returncode == 0 and len(chk) == 1 and md5_of(chk[0]) == pre_md5
    raise Refused(
        f"{remote}: {problem}; our own bad upload was rolled back to pre-image {pre_path}: "
        f"{'verified' if ok else 'FAILED, fix by hand'}"
    )


def cmd_write(
    local: str,
    remote: str,
    base: dict | None,
    create: bool,
    binary: bool,
    text: bool,
    allow_shrink: bool,
    preimage_dir: str | None,
) -> int:
    data = Path(local).read_bytes()
    validate_body(local, data, binary, text)
    mtime = Path(local).stat().st_mtime
    return emit(
        write_core(
            data, local, mtime, remote, local, base, create, allow_shrink, preimage_dir
        )
    )


def read_state(remote: str) -> tuple[bytes, dict] | None:
    """Consistent API read: (body, state), or None when the name is absent."""
    before = one_file(objects(remote), remote)
    if before is None:
        return None
    data = cat(remote)
    st = state_of(before)
    if state_of(one_file(objects(remote), remote)) != st or len(data) != st["size"]:
        raise Changed(f"{remote} changed while reading")
    if st["md5"] and md5_bytes(data) != st["md5"]:
        raise Changed(f"{remote}: download md5 differs from the listing")
    return data, st


def still_mine(remote: str, new: bytes, mtime: float, wait: float) -> bool:
    """After WAIT seconds, does the log still hold our upload?

    It must start with the exact bytes we uploaded. If it is exactly those bytes,
    the modtime must also be the one we set (to the millisecond): another writer
    that appended a byte-identical line to the same base and uploaded after us
    leaves the same bytes but its own modtime, and our line would be lost.
    """
    if wait > 0:
        time.sleep(wait)
    for _ in range(5):
        try:
            now = read_state(remote)
            break
        except Changed:
            time.sleep(0.5)
    else:
        return (
            True  # still busy: later writers build on what they read; theirs check too
        )
    if now is None:
        # The name is gone (renamed, moved or trashed) after our upload. Our lines
        # were uploaded and may be in the renamed file: appending again would write
        # them twice, and with --create would start a new file holding only them.
        raise Refused(
            f"{remote} is gone at the settle re-read, {wait:g} s after our upload "
            "(renamed, moved or trashed?). Not appending again: our lines were "
            "uploaded and are probably in the renamed file, check it"
        )
    if not now[0].startswith(new):
        return False
    if len(now[0]) > len(new):
        return True  # someone appended after our upload
    t = parse_time(now[1]["modtime"])
    if t is None or abs(t - mtime) > 120:
        # A concurrent writer uploads within seconds of us; a modtime this far off
        # means we cannot judge identity. Appending again could duplicate the lines.
        raise Refused(
            f"{remote} holds exactly our upload, but its modtime {now[1]['modtime']} "
            f"is not near ours ({mtime}); cannot tell whether it is ours. "
            "Not appending again: the lines are probably in the log, check it"
        )
    return abs(t - mtime) < 0.002


def check_growth(remote: str, seen: int, size: int) -> int:
    if size < seen:
        raise Refused(
            f"{remote} shrank from {seen} B to {size} B between reads; "
            "not appending (possible truncation)"
        )
    return size


def backoff(retry: int, rng: random.Random | None = None) -> float:
    """Seconds to wait before retry number RETRY (1-based): equal jitter, capped."""
    cap = min(BACKOFF_CAP, BACKOFF_BASE * 2 ** (retry - 1))
    return cap / 2 + (rng or random).uniform(0, cap / 2)


def cmd_append(
    fragment: str,
    remote: str,
    create: bool,
    text: bool,
    retries: int,
    preimage_dir: str | None,
    settle: float = 0.0,
) -> int:
    frag = Path(fragment).read_bytes()
    # the fragment must be clean text; the type check uses the remote's name
    validate_body(split(remote)[1], frag, False, text)
    work = Path(tempfile.mkdtemp(prefix="cfs-drive-append-"))
    try:
        first = one_file(objects(remote), remote)
        seen = first["Size"] if first else 0  # a log must never get shorter
        last = ""
        got = None
        body = b""
        for attempt in range(1, retries + 2):
            if attempt > 1:
                time.sleep(backoff(attempt - 1))
            try:
                got = read_state(remote)
                if got is None:
                    if not create:
                        raise Refused(
                            f"{remote} does not exist; pass --create to start it"
                        )
                    body, base, new = b"", None, frag
                else:
                    body, base = got
                    seen = check_growth(remote, seen, len(body))
                    if body and not body.endswith(b"\n"):
                        raise Refused(
                            f"{remote} does not end with a newline (possible truncation); "
                            "not appending: check it first"
                        )
                    new = body + frag
                up = work / split(remote)[1]
                up.write_bytes(new)
                mtime = round(time.time(), 3)  # Drive keeps modtimes to the millisecond
                os.utime(up, (mtime, mtime))
                res = write_core(
                    new,
                    str(up),
                    mtime,
                    remote,
                    fragment,
                    base,
                    base is None,
                    False,
                    preimage_dir,
                )
                if not still_mine(remote, new, mtime, settle):
                    # Our upload was overwritten after our post-write check by a writer
                    # that read the log before our upload: append again on top of theirs.
                    last = f"{remote}: our upload was overwritten within {settle:g} s"
                    continue
                return emit({**res, "appended": len(frag), "attempts": attempt})
            except Changed as e:
                # Nothing was uploaded: re-read and append again. Never treat matching
                # text from another writer as ours.
                last = str(e)
                continue
            except Conflict as e:
                if base is None:
                    raise  # --create made a same-name twin: someone must merge them
                last = str(e)
                # Our own upload may have landed and been appended to since. Count it only
                # if rclone confirmed our upload and the log now starts with exactly the
                # bytes we uploaded (our CAS'd base plus our fragment), then grew.
                try:
                    now = read_state(remote)
                except Changed:
                    now = None
                if now is not None:
                    seen = check_growth(remote, seen, len(now[0]))
                mine = e.uploaded
                if (
                    now is not None
                    and e.upload_ok
                    and mine is not None
                    and len(now[0]) > len(mine)
                    and now[0].startswith(mine)
                ):
                    return emit(
                        {
                            "remote": remote,
                            "id": now[1]["id"],
                            "appended": len(frag),
                            "attempts": attempt,
                            "note": "our upload landed; later appends followed",
                            **now[1],
                        }
                    )
                continue
        raise Conflict(
            f"{remote}: append not done after {retries + 1} attempts because other "
            f"writers kept changing it; the lines are NOT in the log; last: {last}"
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cmd_moveto(src: str, dst: str) -> int:
    before = one_file(objects(src), src)
    if before is None:
        raise Refused(f"{src} does not exist")
    existing = objects(dst)
    if existing:
        raise Refused(
            f"{dst} already exists ({[r.get('ID') for r in existing]}); merge or trash it first"
        )
    st = state_of(before)
    run(["moveto", src, dst])
    left = objects(src)
    if left:
        raise Refused(
            f"{src} still has {len(left)} object(s) after moveto: {[x.get('ID') for x in left]}"
        )
    after = one_file(objects(dst), dst)
    if after is None:
        raise Refused(f"{dst} missing after moveto (source id {st['id']})")
    got = state_of(after)
    if got["id"] != st["id"] or got["size"] != st["size"] or got["md5"] != st["md5"]:
        raise Refused(f"{dst} is {got}, expected {st}")
    return emit({"src": src, "dst": dst, **st})


def remote_type(remote: str) -> str:
    name = remote.partition(":")[0]
    if name == "" or name.startswith(":"):
        return "local" if remote.startswith(":local") else "unknown"
    for line in run(["listremotes", "--long"]).stdout.splitlines():
        r, _, t = line.partition(":")
        if r.strip() == name:
            return t.strip()
    raise Refused(f"no rclone remote named {name}")


def cmd_trash(remote: str, want_id: str | None) -> int:
    rtype = remote_type(remote)
    on_drive = rtype == "drive"
    if not on_drive and os.environ.get("CFS_DRIVE_ALLOW_NON_DRIVE") != "1":
        raise Refused(
            f"{remote} is on a {rtype} remote; trash is Drive-only (no trash elsewhere)"
        )
    rows = objects(remote)
    if not rows:
        raise Refused(f"{remote} does not exist")
    if any(r.get("IsDir") for r in rows):
        raise Refused(f"{remote} is a folder; not trashing folders")
    ids = [r.get("ID") for r in rows]
    if want_id is not None and want_id not in ids:
        raise Refused(f"id {want_id} is not an object at {remote} (found {ids})")
    if len(rows) > 1 and want_id is None:
        raise Refused(
            f"{remote} has {len(rows)} same-name objects {ids}; pass --id to pick one"
        )
    target = next(r for r in rows if want_id is None or r.get("ID") == want_id)
    st = state_of(target)
    parent, name = split(remote)
    path = remote
    if len(rows) > 1:
        # Give the chosen object a unique name by ID (rclone backend moveid), then trash that path.
        path = f"{parent}/{name}.cfs-trash-{st['id']}"
        if objects(path):
            raise Refused(f"{path} already exists")
        run(["backend", "moveid", remote.partition(":")[0] + ":", st["id"], path])
        moved = one_file(objects(path), path)
        if moved is None or moved.get("ID") != st["id"]:
            raise Refused(
                f"moveid of {st['id']} to {path} not confirmed; nothing trashed"
            )
    run(["deletefile", "--drive-use-trash", path] if on_drive else ["deletefile", path])
    remaining = [r.get("ID") for r in objects(path)] + [
        r.get("ID") for r in objects(remote)
    ]
    if st["id"] is not None and st["id"] in remaining:
        raise Refused(f"{st['id']} still listed after deletefile")
    if len(rows) > 1 and len(objects(remote)) != len(rows) - 1:
        raise Refused(f"{remote}: expected {len(rows) - 1} object(s) left")
    in_trash = None
    if on_drive:
        tr = [r for r in list_dir(parent, trashed=True) if r.get("ID") == st["id"]]
        in_trash = bool(tr)
        if not in_trash:
            raise Refused(
                f"{st['id']} gone from {parent} but not in its trash listing; check Drive trash"
            )
    return emit({"trashed": remote, "trashed_as": path, "in_trash": in_trash, **st})


TRASH_SUFFIX = ".cfs-trash-"


def cmd_restore(remote_dir: str, want_id: str, name: str | None) -> int:
    """Bring one trashed object back into REMOTE_DIR under a free name.

    The target is NAME if given, else the trashed name with a `trash --id`
    suffix (`<name>.cfs-trash-<ID>`) stripped. Before anything moves, an API
    listing must show the target name free; otherwise refuse and leave the
    object in trash. `rclone backend untrash` restores everything trashed in a
    folder (filters are ignored), so the object is moved by ID into an empty
    `.cfs-restore-<ID>` folder, untrashed there and moved back by ID; the empty
    temp folder is then deleted for good. Also renames an object that was
    already restored by hand (e.g. from the Drive web UI).
    """
    remote_dir = remote_dir.rstrip("/")
    if name is not None and ("/" in name or not name.strip() or name in (".", "..")):
        raise Refused(f"--name {name!r} must be a plain file name")
    if remote_type(remote_dir) != "drive":
        raise Refused(f"{remote_dir} is not a Drive remote; restore is Drive-only")
    root = remote_dir.partition(":")[0] + ":"
    live = [r for r in list_dir(remote_dir) if r.get("ID") == want_id]
    trashed = [r for r in list_dir(remote_dir, trashed=True) if r.get("ID") == want_id]
    if live and live[0].get("IsDir") or trashed and trashed[0].get("IsDir"):
        raise Refused(f"{want_id} is a folder; restore folders by hand")
    if not live and not trashed:
        raise Refused(f"{want_id} is neither in {remote_dir} nor in its trash listing")
    row = (live or trashed)[0]
    st = state_of(row)
    cur_name = row["Name"]
    target = name or cur_name
    sfx = f"{TRASH_SUFFIX}{want_id}"
    if name is None and cur_name.endswith(sfx):
        target = cur_name[: -len(sfx)]
    dst = f"{remote_dir}/{target}"

    def taken() -> list:
        return [r.get("ID") for r in objects(dst) if r.get("ID") != want_id]

    clash = taken()
    if clash:
        where = "in trash" if not live else f"as {remote_dir}/{cur_name}"
        raise Refused(
            f"{dst} is taken by {clash}; nothing moved, {want_id} stays {where}. "
            "Restore under another name with --name NEW, or merge by hand"
        )
    untrashed = False
    if live:
        if cur_name != target:
            run(["backend", "moveid", root, want_id, dst])
    else:
        tmp = f"{remote_dir}/.cfs-restore-{want_id}"
        if list_dir(tmp) or list_dir(tmp, trashed=True):
            raise Refused(
                f"{tmp} exists and is not empty; nothing moved; clean it up first"
            )
        run(["mkdir", tmp])
        run(["backend", "moveid", root, want_id, f"{tmp}/{cur_name}"])
        inside = list_dir(tmp, trashed=True)
        if [r.get("ID") for r in inside] != [want_id] or list_dir(tmp):
            run(["backend", "moveid", root, want_id, f"{remote_dir}/{cur_name}"])
            raise Refused(
                f"{tmp} held {[r.get('ID') for r in inside]}, expected only {want_id}; "
                f"not untrashing; {want_id} moved back (still trashed); check {tmp} by hand"
            )
        res = json.loads(run(["backend", "untrash", tmp]).stdout or "{}")
        if res.get("Untrashed") != 1 or res.get("Errors"):
            raise Refused(f"untrash in {tmp} returned {res}; check by hand")
        untrashed = True
        late = taken()
        if late:
            # The name was taken while we worked: put the object back in trash, where it was.
            run(["deletefile", "--drive-use-trash", f"{tmp}/{cur_name}"])
            run(["backend", "moveid", root, want_id, f"{remote_dir}/{cur_name}"])
            remove_empty_tmp(tmp)
            raise Refused(
                f"{dst} was taken by {late} during the restore; {want_id} is back in trash; "
                "use --name NEW"
            )
        run(["backend", "moveid", root, want_id, dst])
        remove_empty_tmp(tmp)
    got = [r for r in objects(dst) if r.get("ID") == want_id]
    if len(got) != 1 or md5_of(got[0]) != st["md5"] or got[0]["Size"] != st["size"]:
        raise Refused(f"{want_id} not confirmed at {dst} after restore ({got})")
    others = [r.get("ID") for r in objects(dst) if r.get("ID") != want_id]
    if others:
        raise Conflict(f"{dst} also holds {others} after the restore: merge by hand")
    return emit({"restored": dst, "untrashed": untrashed, "from_name": cur_name, **st})


def remove_empty_tmp(tmp: str) -> None:
    """Delete our temp folder for good, only after the API shows it empty.

    It is empty and was made by this run, so a permanent delete loses nothing;
    a trashed copy would come back with any later untrash of the parent folder.
    """
    if list_dir(tmp) or list_dir(tmp, trashed=True):
        raise Refused(f"{tmp} is not empty; left in place")
    run(["rmdir", "--drive-use-trash=false", tmp])
    if objects(tmp):
        raise Refused(f"{tmp} still listed after rmdir")


def cmd_lsjson(remote_dir: str) -> int:
    rows = list_dir(remote_dir)
    print(json.dumps(rows, indent=2))
    names = [r["Name"] for r in rows]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise Refused(f"duplicate names: {dupes}")
    return 0


def load_base(args: argparse.Namespace) -> dict | None:
    if args.base:
        return json.loads(Path(args.base).read_text())
    if args.expect_md5:
        return {"md5": args.expect_md5}
    return None


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("read", help="rclone cat REMOTE to LOCAL and record its state")
    r.add_argument("remote")
    r.add_argument("local")
    r.add_argument(
        "--state", help="write id/size/md5/modtime JSON here, for write --base"
    )
    w = sub.add_parser("write", help="guarded rclone copyto LOCAL REMOTE")
    w.add_argument("local")
    w.add_argument("remote")
    g = w.add_mutually_exclusive_group(required=True)
    g.add_argument(
        "--base", help="state JSON from `read`: refuse if REMOTE changed since"
    )
    g.add_argument(
        "--expect-md5", help="refuse unless REMOTE's current md5 equals this"
    )
    g.add_argument("--create", action="store_true", help="REMOTE must not exist yet")
    w.add_argument(
        "--allow-shrink", action="store_true", help="allow the new body to be smaller"
    )
    kind = w.add_mutually_exclusive_group()
    kind.add_argument(
        "--binary",
        action="store_true",
        help="skip text checks (UTF-8, trailing newline)",
    )
    kind.add_argument(
        "--text",
        action="store_true",
        help="run the text checks on a file without a known text suffix (e.g. a script)",
    )
    w.add_argument(
        "--preimage-dir",
        help="save the replaced body here (default: a temp folder; always kept for rollback)",
    )
    ap = sub.add_parser(
        "append",
        help="append FRAGMENT to REMOTE via the API (logs); retries on conflict",
    )
    ap.add_argument(
        "fragment", help="local file with the lines to append (ends with a newline)"
    )
    ap.add_argument("remote")
    ap.add_argument(
        "--create", action="store_true", help="start REMOTE if it does not exist"
    )
    ap.add_argument(
        "--text", action="store_true", help="REMOTE has no known text suffix"
    )
    ap.add_argument(
        "--retries",
        type=int,
        default=APPEND_RETRIES,
        help=f"re-read and retry this many times (default {APPEND_RETRIES}; "
        "randomized backoff between tries)",
    )
    ap.add_argument("--preimage-dir", help="save each replaced body here")
    ap.add_argument(
        "--settle",
        type=float,
        default=3.0,
        help="seconds to wait, then check our lines are still there (0 = off)",
    )
    m = sub.add_parser("moveto", help="rclone moveto SRC DST; refuse if DST exists")
    m.add_argument("src")
    m.add_argument("dst")
    t = sub.add_parser("trash", help="move one object to Drive trash and confirm it")
    t.add_argument("remote")
    t.add_argument(
        "--id", help="Drive ID to trash; required when the name is duplicated"
    )
    rs = sub.add_parser(
        "restore", help="untrash one object by ID and give it back its name"
    )
    rs.add_argument("remote_dir", help="the folder the object was trashed from")
    rs.add_argument("--id", required=True)
    rs.add_argument(
        "--name",
        help="restore under this NEW name (default: the trashed name minus .cfs-trash-<ID>)",
    )
    ls = sub.add_parser(
        "lsjson", help="list a folder via the API; refuse on duplicate names"
    )
    ls.add_argument("remote_dir")
    a = p.parse_args(argv)
    try:
        if a.cmd == "read":
            return cmd_read(a.remote, a.local, a.state)
        if a.cmd == "write":
            return cmd_write(
                a.local,
                a.remote,
                load_base(a),
                a.create,
                a.binary,
                a.text,
                a.allow_shrink,
                a.preimage_dir,
            )
        if a.cmd == "append":
            return cmd_append(
                a.fragment,
                a.remote,
                a.create,
                a.text,
                a.retries,
                a.preimage_dir,
                a.settle,
            )
        if a.cmd == "restore":
            return cmd_restore(a.remote_dir, a.id, a.name)
        if a.cmd == "moveto":
            return cmd_moveto(a.src, a.dst)
        if a.cmd == "trash":
            return cmd_trash(a.remote, a.id)
        if a.cmd == "lsjson":
            return cmd_lsjson(a.remote_dir)
    except Conflict as e:
        print(f"CONFLICT: {e}", file=sys.stderr)
        return 3
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
