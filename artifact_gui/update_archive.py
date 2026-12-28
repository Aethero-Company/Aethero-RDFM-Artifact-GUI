"""
Update Archive - Writes the .tar.gz payloads that are unpacked on the ECM

The container importer rejects a whole update if its archive contains links,
special files, duplicate names or unsafe paths. The multifile installer has
similar limits and no rollback. Everything is therefore checked here, before
the archive is written.
"""

import io
import stat
import tarfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from typing import BinaryIO

CheckCancelled = Callable[[], None]


class BuildError(Exception):
    """A problem that stops an artifact from being built, worded for the user"""


class BuildCancelled(Exception):  # noqa: N818
    """The user cancelled the build"""


def never_cancelled() -> None:
    """Default cancellation check for callers that cannot be cancelled"""


class CancellableReader:
    """Wraps a file so that every read first checks for cancellation"""

    def __init__(self, source: BinaryIO, check_cancelled: CheckCancelled) -> None:
        self.source = source
        self.check_cancelled = check_cancelled

    def read(self, size: int = -1) -> bytes:
        self.check_cancelled()
        return self.source.read(size)


class UpdateArchive:
    """Collects the contents of an update, then writes them as a .tar.gz"""

    def __init__(self) -> None:
        # Archive name -> file to read, literal content, or None for a directory
        self._entries: dict[str, Path | bytes | None] = {}

    def add_bytes(self, name: str, content: bytes) -> None:
        """Add a file with the given content"""
        self._put(name, content)

    def add(self, name: str, source: Path) -> None:
        """Add a file, or a directory with everything in it.

        Links are followed and stored as the files they point to.

        Args:
            name: Path inside the archive
            source: File or directory to add

        Raises:
            BuildError: If something cannot be stored
        """
        self._add(name, source, frozenset())

    def items(self) -> Iterator[tuple[str, bool]]:
        """Get the (name, is_directory) of every entry"""
        for name, content in self._entries.items():
            yield name, content is None

    def write(
        self, output: Path, check_cancelled: CheckCancelled = never_cancelled
    ) -> None:
        """Write the archive.

        Args:
            output: File to create
            check_cancelled: Called often. Raises an exception to stop writing

        Raises:
            BuildError: If a source cannot be read or the output cannot be written
        """
        try:
            with tarfile.open(output, "w:gz") as tar:
                for name, content in self._entries.items():
                    check_cancelled()
                    self._write_entry(tar, name, content, check_cancelled)
        except OSError as e:
            where = f"{e.filename}: " if e.filename else ""
            raise BuildError(
                f"Could not write {output.name}: {where}{e.strerror or e}"
            ) from e

    def _add(self, name: str, source: Path, parents: frozenset) -> None:
        try:
            info = source.stat()
            children = sorted(source.iterdir()) if stat.S_ISDIR(info.st_mode) else []
        except OSError as e:
            reason = "broken link" if source.is_symlink() else e.strerror
            raise BuildError(f"Cannot read {source}: {reason}") from e

        if stat.S_ISREG(info.st_mode):
            self._put(name, source)
        elif stat.S_ISDIR(info.st_mode):
            identity = (info.st_dev, info.st_ino)
            if identity in parents:
                raise BuildError(f"{source} links back to a directory that contains it")
            self._put(name, None)
            for child in children:
                self._add(f"{name}/{child.name}", child, parents | {identity})
        else:
            raise BuildError(f"{source} is not a regular file or directory")

    def _put(self, name: str, content: Path | bytes | None) -> None:
        path = PurePosixPath(name)
        if path.is_absolute() or not path.parts or ".." in path.parts or "\0" in name:
            raise BuildError(f"Unsafe path in update: {name!r}")
        if str(path) in self._entries:
            raise BuildError(f"More than one item would be stored as {path}")
        self._entries[str(path)] = content

    @staticmethod
    def _write_entry(
        tar: tarfile.TarFile,
        name: str,
        content: Path | bytes | None,
        check_cancelled: CheckCancelled,
    ) -> None:
        # Built by hand because TarFile.add() stores links and local user names
        info = tarfile.TarInfo(name)
        info.uname = info.gname = "root"
        info.mtime = int(time.time())
        if content is None:
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            tar.addfile(info)
        elif isinstance(content, bytes):
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        else:
            with content.open("rb") as source:
                status = content.stat()
                info.size = status.st_size
                info.mtime = int(status.st_mtime)
                info.mode = stat.S_IMODE(status.st_mode) & 0o777
                tar.addfile(info, CancellableReader(source, check_cancelled))
