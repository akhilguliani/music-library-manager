"""Suppress C-level stderr noise from audio decoders (fd 2 redirection)."""

from __future__ import annotations

import contextlib
import os


@contextlib.contextmanager
def suppress_stderr():
    """Suppress C-level stderr output (e.g. mpg123 decoder warnings).

    Redirects file descriptor 2 to /dev/null temporarily. This is
    necessary because libraries like mpg123 write warnings about
    corrupted MPEG headers directly to stderr at the C level, bypassing
    Python's sys.stderr.

    Uses try/finally to guarantee fd cleanup even if the body raises.
    Tracks devnull fd separately to prevent leaks if os.dup() fails
    after os.open() succeeds.
    """
    old_stderr = None
    devnull = None
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        old_stderr = os.dup(2)
        os.dup2(devnull, 2)
        os.close(devnull)
        devnull = None  # fd2 now points to /dev/null; devnull fd is closed
    except OSError:
        # If redirection setup fails, clean up and run without suppression
        if devnull is not None:
            os.close(devnull)
        if old_stderr is not None:
            os.close(old_stderr)
        old_stderr = None
    try:
        yield
    finally:
        if old_stderr is not None:
            os.dup2(old_stderr, 2)
            os.close(old_stderr)
