"""Text files and console output, the same on every platform.

Sellbird reads and writes its files as UTF-8. Windows' default is the locale
code page (cp1252), so files saved there by an older Sellbird, or edited in a
Windows tool, may not be UTF-8: those are still read, with a warning.
"""

import locale
import logging
import os
import stat
import sys
import tempfile
from pathlib import Path

logger = logging.getLogger("sellbird.textio")


def read_user_text(path) -> str:
    """A file a person or an older Sellbird may have saved (sellbird.yaml, .env,
    skills, prompts): UTF-8, with or without a BOM, else the locale's code
    page. Line endings come back as \n, as text-mode reads give them.
    Raises what reading the file raises (FileNotFoundError...)."""
    data = Path(path).read_bytes()
    try:
        return _newlines(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        # The system code page (cp1252 on most Windows), even in Python's
        # UTF-8 mode, where getpreferredencoding() would say utf-8.
        encoding = locale.getencoding()
        logger.warning(
            f"{path} isn't saved as UTF-8; read it as {encoding}. Re-save it as "
            "UTF-8 to keep characters like ★ or — intact.")
        return _newlines(data.decode(encoding, errors="replace"))


def _newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def utf8_stdio(*streams):
    """Write output as UTF-8. On Windows, output going to a file or pipe (the
    dashboard's log of `sellbird run`) uses the locale code page, where "⚠" or
    "→" in a message would crash print(). stderr keeps backslash escapes, so
    odd bytes stay diagnosable."""
    for stream in streams or (sys.stdout, sys.stderr):
        errors = "backslashreplace" if stream is sys.stderr else "replace"
        try:
            stream.reconfigure(encoding="utf-8", errors=errors)
        except (AttributeError, ValueError, OSError):
            pass  # not a reconfigurable text stream (tests, embedded use)


def write_private_text(path, text: str) -> None:
    """Atomically write a secret file, private from creation on POSIX.

    Never follow or overwrite a symlink or special file. On Windows, the
    parent directory's ACL must restrict other users; POSIX bits aren't ACLs.
    This prevents accidental cleartext exposure via permissive file modes;
    it does not encrypt the contents or protect against the same OS user.
    """
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise OSError("Refusing to replace a linked or non-regular secret file")
    if info is not None and os.name != "nt" and info.st_uid != os.getuid():
        raise OSError("Refusing to replace another user's secret file")
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            if os.name != "nt":
                os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass
