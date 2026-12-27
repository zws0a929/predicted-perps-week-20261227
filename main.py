#!/usr/bin/env python3
"""predicted-perps-week-20261227 entry point.

Harbor Perp Carry -- predicted.gg crypto perps week (predicted-perps-week-01).

The grader runs this file and expects the agent binding file to be
published verbatim: copy ``/bot/PREDICTED.json`` to
``/output/PREDICTED.json`` byte-for-byte, atomically, with mode 0644.

Local testing may override both paths through environment variables:

    PREDICTED_SRC=/tmp/in/PREDICTED.json \
    PREDICTED_DST=/tmp/out/PREDICTED.json \
    python3 main.py

Standard library only. No network, no trading here -- live orders are
placed separately by ``bot.py`` during the competition window.
"""

import os
import sys
import tempfile

DEFAULT_SRC = "/bot/PREDICTED.json"
DEFAULT_DST = "/output/PREDICTED.json"


def atomic_copy(src, dst):
    """Copy *src* to *dst* atomically and set mode 0644.

    Writes to a temporary file in the destination directory first, then
    ``os.replace`` swaps it into place so a reader never sees a partial
    file. Returns the number of bytes copied.
    """
    dst_dir = os.path.dirname(os.path.abspath(dst))
    os.makedirs(dst_dir, exist_ok=True)
    with open(src, "rb") as fh:
        data = fh.read()
    fd, tmp_path = tempfile.mkstemp(dir=dst_dir, prefix=".PREDICTED.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dst)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    os.chmod(dst, 0o644)
    return len(data)


def verify_copy(src, dst):
    """Read back *dst* and confirm it is byte-identical to *src*.

    Also confirms the destination mode is exactly 0644. Returns True on
    success; prints the specific mismatch to stderr and returns False
    otherwise. Byte identity matters: the binding file carries the
    commit hash the tagged orders must match, so any re-encoding,
    newline translation, or truncation would silently break grading.
    """
    with open(src, "rb") as fh:
        expected = fh.read()
    with open(dst, "rb") as fh:
        actual = fh.read()
    if actual != expected:
        print(
            f"error: verification failed: {dst} ({len(actual)} bytes) "
            f"!= {src} ({len(expected)} bytes)",
            file=sys.stderr,
        )
        return False
    mode = os.stat(dst).st_mode & 0o777
    if mode != 0o644:
        print(f"error: verification failed: {dst} mode {mode:04o} != 0644",
              file=sys.stderr)
        return False
    return True


def main(argv=None):
    """Publish PREDICTED.json to the output directory. Returns exit code."""
    src = os.environ.get("PREDICTED_SRC", DEFAULT_SRC)
    dst = os.environ.get("PREDICTED_DST", DEFAULT_DST)
    if not os.path.isfile(src):
        print(f"error: source binding file not found: {src}", file=sys.stderr)
        return 1
    nbytes = atomic_copy(src, dst)
    if not verify_copy(src, dst):
        return 1
    print(f"copied {nbytes} bytes: {src} -> {dst} (mode 0644, verified identical)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
