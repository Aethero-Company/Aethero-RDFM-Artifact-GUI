"""
Multifile Update - Builds updates for the rdfm-multifile installer on the ECM

rdfm-multifile has no rollback, and by default it exits successfully even if
some entries failed. A bad index would therefore go unnoticed, so everything
that can be checked is checked here.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from artifact_gui.update_archive import BuildError, UpdateArchive

ROOT = "/data"

# Directories that rdfm-multifile refuses to overwrite. Merging into them and
# overwriting directories inside them is allowed.
PROTECTED_DIRS = frozenset(
    {
        ROOT,
        *(
            f"{ROOT}/{name}"
            for name in (
                "admin",
                "container-bootstrap",
                "container-index",
                "container-updates",
                "containerd-k8s",
                "docker",
                "kernel-backups",
                "kernel-updates",
                "kubelet",
                "kubernetes",
                "kubernetes-libexec",
                "nvpmodel",
                "rdfm",
                "root",
                "user",
                "multifile-updates",
                ".multifile-staging",
            )
        ),
    }
)

# The index format has no quoting, so these cannot appear in any path
FORBIDDEN_CHARACTERS = "|\n\r\0"

MODE_NAMES = {"m": "merge", "o": "overwrite"}


@dataclass(frozen=True)
class MultifileEntry:
    """A local file or directory and the directory on the ECM it goes to"""

    source: Path
    destination: str = ROOT
    overwrite: bool = False  # Only applies to directories

    @property
    def clears_destination(self) -> bool:
        """Whether installing this entry first empties its destination"""
        return self.overwrite and self.source.is_dir()


def normalize_destination(text: str) -> str:
    """Check a destination directory and remove redundant parts from it.

    Args:
        text: Destination as typed by the user

    Returns:
        Absolute path without a trailing slash

    Raises:
        BuildError: If the installer would reject or misread the destination
    """
    text = text.strip()
    if any(character in text for character in FORBIDDEN_CHARACTERS):
        raise BuildError(f"Destination cannot contain | or line breaks: {text!r}")
    if not text.startswith("/"):
        raise BuildError(f"Destination must be an absolute path: {text or '(empty)'}")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise BuildError(f"Destination cannot contain '..': {text}")
    if not parts or f"/{parts[0]}" != ROOT:
        raise BuildError(f"Destination must be {ROOT} or inside it: {text}")
    return "/" + "/".join(parts)


def check_entry(entry: MultifileEntry) -> str:
    """Check one entry on its own.

    Returns:
        The normalized destination

    Raises:
        BuildError: If the entry cannot be installed as given
    """
    destination = normalize_destination(entry.destination)
    name = entry.source.name
    if not name or any(character in name for character in FORBIDDEN_CHARACTERS):
        raise BuildError(f"File names cannot contain | or line breaks: {name!r}")
    if not entry.source.exists():
        raise BuildError(f"{entry.source} does not exist")
    if entry.clears_destination and destination in PROTECTED_DIRS:
        raise BuildError(
            f"{destination} is protected and cannot be overwritten. "
            "Use Merge, or choose a directory inside it."
        )
    if not entry.source.is_dir() and PurePosixPath(destination).name == name:
        raise BuildError(
            f"The destination of {name} must be the directory it goes in, without "
            f"the file name. Use {PurePosixPath(destination).parent}, or rename the "
            "directory if it really has the same name as the file."
        )
    return destination


def describe_entry(entry: MultifileEntry) -> str:
    """Describe what installing an entry does on the ECM"""
    destination = check_entry(entry)
    name = entry.source.name
    if not entry.source.is_dir():
        return f"Installs to {destination}/{name}"
    if entry.overwrite:
        return (
            f"Deletes everything in {destination}, then copies the contents of "
            f"{name}/ into it"
        )
    return (
        f"Copies the contents of {name}/ into {destination} and keeps other files there"
    )


def build_multifile_archive(entries: list[MultifileEntry]) -> UpdateArchive:
    """Build the archive for a multifile update.

    Args:
        entries: Files and directories to install

    Raises:
        BuildError: If the update would fail or lose files on the ECM
    """
    if not entries:
        raise BuildError("Add at least one file or directory")
    placed = [(entry, check_entry(entry)) for entry in entries]
    # The installer applies entries in order. Emptying directories first, from the
    # top down, keeps it from deleting files that this update just installed.
    placed.sort(
        key=lambda item: (
            (0, item[1].count("/")) if item[0].clears_destination else (1, 0)
        )
    )

    archive = UpdateArchive()
    lines = []
    for number, (entry, destination) in enumerate(placed, start=1):
        # Numbered so that names cannot clash with each other or with the index
        stored = f"{number}/{entry.source.name}"
        archive.add(stored, entry.source)
        line = f"{stored}|{destination}"
        if entry.source.is_dir():
            line += "|o" if entry.overwrite else "|m"
        lines.append(line)
    _check_result(placed, archive)
    archive.add_bytes("index", ("\n".join(lines) + "\n").encode())
    return archive


def format_index(text: str) -> str:
    """Make the index of a multifile update easier to read.

    Lines in another format, such as those of container updates, stay unchanged.

    Args:
        text: Content of the index
    """
    formatted = []
    for number, line in enumerate(text.split("\n"), start=1):
        source, *fields = line.split("|")
        if len(fields) not in {1, 2}:
            formatted.append(line)
            continue
        # Other numbers are not from build_multifile_archive, but real directories
        destination, *mode = fields
        entry = f"{source.removeprefix(f'{number}/')} -> {destination}"
        if mode:
            entry += f" ({MODE_NAMES.get(mode[0], mode[0])})"
        formatted.append(entry)
    return "\n".join(formatted)


def _installed_paths(
    archive: UpdateArchive, stored: str, destination: str
) -> Iterator[tuple[str, bool]]:
    """Get the (path on the ECM, is_directory) of everything an entry installs"""
    for name, is_directory in archive.items():
        if name.startswith(f"{stored}/"):
            yield destination + name[len(stored) :], is_directory
        elif name == stored and is_directory:
            yield destination, True  # Its contents go directly into the destination
        elif name == stored:
            yield f"{destination}/{PurePosixPath(stored).name}", False


def _check_result(
    placed: list[tuple[MultifileEntry, str]], archive: UpdateArchive
) -> None:
    """Replay the installation to find entries that conflict with each other"""
    installed: dict[str, tuple[Path, bool]] = {}  # ECM path -> source, is_directory

    for number, (entry, destination) in enumerate(placed, start=1):
        source = entry.source
        for path, (other, _) in installed.items():
            if entry.clears_destination and path.startswith(f"{destination}/"):
                raise BuildError(
                    f"Overwriting {destination} with {source.name}/ would delete "
                    f"{path}, which {other} installs"
                )
        stored = f"{number}/{source.name}"
        for path, is_directory in _installed_paths(archive, stored, destination):
            other, other_is_directory = installed.setdefault(
                path, (source, is_directory)
            )
            if other != source and not (is_directory and other_is_directory):
                raise BuildError(f"Both {other} and {source} would install to {path}")

    for path, (source, _) in installed.items():
        for parent in map(str, PurePosixPath(path).parents):
            other, other_is_directory = installed.get(parent, (None, True))
            if not other_is_directory:
                raise BuildError(
                    f"{other} installs a file at {parent}, but {source} needs a "
                    "directory there"
                )
