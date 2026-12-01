"""Filesystem boundaries and process locks used by the build tools."""

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import stat


def _is_link(info):
    return (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def require_path(path: Path, root: Path) -> Path:
    """Return a path contained in root, rejecting links and Windows reparse points."""
    root = Path(os.path.abspath(root))
    path = Path(os.path.abspath(path))
    if not path.is_relative_to(root):
        raise ValueError(f"Path escapes {root}: {path}")
    current = path
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            pass
        else:
            if _is_link(info):
                raise ValueError(f"Linked paths are not allowed: {current}")
        if current == root:
            return path
        current = current.parent


def tree_files(directory: Path, root: Path):
    """Walk a bounded directory, including hidden files, and refuse links and special files."""
    pending = [require_path(directory, root)]
    while pending:
        for entry in pending.pop().iterdir():
            info = entry.lstat()
            if _is_link(info):
                raise ValueError(f"Linked paths are not allowed: {entry}")
            if stat.S_ISDIR(info.st_mode):
                pending.append(entry)
            elif stat.S_ISREG(info.st_mode):
                yield entry
            else:
                raise ValueError(f"Special files are not allowed: {entry}")


def inspect_tree(directory: Path, root: Path):
    for _ in tree_files(directory, root):
        pass


@contextmanager
def exclusive_lock(path: Path):
    """Hold a nonblocking OS file lock until the descriptor closes, including on exit."""
    require_path(path, path.parent)
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise RuntimeError(f"Another process holds {path}") from error
            raise
        yield
