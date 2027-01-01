"""
Multifile Update - Builds updates for the rdfm-multifile installer on the ECM

rdfm-multifile installs either everything in an update or nothing, so a single bad
entry rejects the whole update. That only shows on the ECM, after the update was
sent. Everything that can be checked is therefore checked here.
"""

import stat
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from artifact_gui.update_archive import BuildError, Content, Link, UpdateArchive

ROOT = "/data"

# Directories that rdfm-multifile never installs anything into. Links must not
# point into them either.
FORBIDDEN_DIRS = frozenset(
    f"{ROOT}/{name}"
    for name in (
        "multifile-updates",
        ".multifile-staging",
        "multifile-update-status",
        ".container-staging",
        "container-update-status",
        "journal",
        "kernel-backups",
    )
)

# Directories that rdfm-multifile refuses to overwrite. Unless they are forbidden,
# merging into them and overwriting directories inside them is allowed.
PROTECTED_DIRS = FORBIDDEN_DIRS | frozenset(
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
                "kernel-updates",
                "kubelet",
                "kubernetes",
                "kubernetes-libexec",
                "nvpmodel",
                "rdfm",
                "root",
                "user",
            )
        ),
    }
)

# The index format has no quoting, so these cannot appear in any path
FORBIDDEN_CHARACTERS = "|\n\r\0"

MODE_NAMES = {"m": "merge", "o": "overwrite"}

# rdfm-multifile removes this permission from every file
WRITE_FOR_EVERYONE = stat.S_IWOTH
PERMISSION_NOTES_LIMIT = 5

MAX_LINKS = 40  # Followed for one path before it counts as a loop, as in Linux

Note = Callable[[str], None]


def ignore_note(_text: str) -> None:
    """Default for callers that do not show notes"""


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


@dataclass(frozen=True)
class _Installed:
    """Something that an update leaves on the ECM"""

    number: int  # Position of the entry it belongs to
    source: Path  # Source of that entry
    content: Content

    @property
    def is_directory(self) -> bool:
        return self.content is None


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


def find_forbidden_dir(path: str) -> str | None:
    """Get the forbidden directory that a path on the ECM is in, if any"""
    for directory in FORBIDDEN_DIRS:
        if path == directory or path.startswith(f"{directory}/"):
            return directory
    return None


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
    forbidden = find_forbidden_dir(destination)
    if forbidden:
        raise BuildError(
            f"Nothing can be installed into {forbidden}. "
            "rdfm-multifile would reject the whole update."
        )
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


def build_multifile_archive(
    entries: list[MultifileEntry], note: Note = ignore_note
) -> UpdateArchive:
    """Build the archive for a multifile update.

    Args:
        entries: Files and directories to install. Links inside the directories are
            kept as links
        note: Called with everything that the user should know about the update

    Raises:
        BuildError: If rdfm-multifile would reject the update
    """
    if not entries:
        raise BuildError("Add at least one file or directory")
    placed = [(entry, check_entry(entry)) for entry in entries]
    # The installer applies entries in order, and rejects an update that empties a
    # directory after installing something there. Emptying directories first, from
    # the top down, avoids that.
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
        archive.add(stored, entry.source, keep_links=True)
        line = f"{stored}|{destination}"
        if entry.source.is_dir():
            line += "|o" if entry.overwrite else "|m"
        lines.append(line)
    installed = _check_result(placed, archive)
    _check_links(installed, note)
    _note_permissions(installed, note)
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
            entry += f" ({MODE_NAMES.get(mode[0], f'invalid mode: {mode[0]}')})"
        formatted.append(entry)
    return "\n".join(formatted)


def _installed_paths(
    archive: UpdateArchive, stored: str, destination: str
) -> Iterator[tuple[str, Content]]:
    """Get the path on the ECM and the content of everything an entry installs"""
    for name, content in archive.items():
        if name.startswith(f"{stored}/"):
            yield destination + name[len(stored) :], content
        elif name == stored and content is None:
            yield destination, None  # Its contents go directly into the destination
        elif name == stored:
            yield f"{destination}/{PurePosixPath(stored).name}", content


def _check_result(
    placed: list[tuple[MultifileEntry, str]], archive: UpdateArchive
) -> dict[str, _Installed]:
    """Replay the installation to find entries that conflict with each other.

    Returns:
        Path on the ECM -> what the update installs there
    """
    installed: dict[str, _Installed] = {}

    for number, (entry, destination) in enumerate(placed, start=1):
        source = entry.source
        if entry.clears_destination:
            _check_overwrite(source, destination, installed)
        stored = f"{number}/{source.name}"
        for path, content in _installed_paths(archive, stored, destination):
            forbidden = find_forbidden_dir(path)
            if forbidden:
                raise BuildError(
                    f"{source} would install to {path}. Nothing can be installed into "
                    f"{forbidden}"
                )
            item = _Installed(number, source, content)
            other = installed.setdefault(path, item)
            if other.number == number or (item.is_directory and other.is_directory):
                continue
            if other.source == source:
                raise BuildError(f"{source} would be installed to {path} twice")
            raise BuildError(
                f"Both {other.source} and {source} would install to {path}"
            )

    for path, item in installed.items():
        for parent in map(str, PurePosixPath(path).parents):
            other = installed.get(parent)
            if other and not other.is_directory:
                raise BuildError(
                    f"{other.source} installs a file or link at {parent}, but "
                    f"{item.source} needs a directory there"
                )
    return installed


def _check_overwrite(
    source: Path, destination: str, installed: dict[str, _Installed]
) -> None:
    """Make sure that emptying a directory does not affect earlier entries"""
    for path, other in installed.items():
        if path.startswith(f"{destination}/"):
            raise BuildError(
                f"Overwriting {destination} with {source.name}/ would delete {path}, "
                f"which {other.source} installs"
            )
    if destination in installed:
        raise BuildError(
            f"{source} cannot overwrite {destination}, because "
            f"{installed[destination].source} also installs that directory"
        )


def _check_links(installed: dict[str, _Installed], note: Note) -> None:
    """Refuse links into forbidden directories, and list those that leave the update"""
    links = {
        path: item.content.target
        for path, item in installed.items()
        if isinstance(item.content, Link)
    }
    known = set(installed)
    for path in installed:
        known.update(map(str, PurePosixPath(path).parents))
    outside = []
    for path, target in links.items():
        resolved = _resolve_link(path, links)
        forbidden = find_forbidden_dir(resolved)
        if forbidden:
            raise BuildError(
                f"The link {path} -> {target} from {installed[path].source} points "
                f"into {forbidden}. rdfm-multifile would reject the whole update"
            )
        if resolved not in known:
            outside.append(f"  {path} -> {target}")
    if outside:
        note(
            "These links point to something that is not in this update, so it has to "
            "be on the ECM already:"
        )
        for line in outside:
            note(line)


def _resolve_link(path: str, links: dict[str, str]) -> str:
    """Get the path on the ECM that a link of the update leads to.

    Args:
        path: Path of the link on the ECM
        links: Path -> target of all links in the update

    Raises:
        BuildError: If the link leads back to itself
    """
    current: list[str] = []
    remaining = path.split("/")
    followed = 0
    while remaining:
        part = remaining.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            current = current[:-1]
            continue
        target = links.get("/" + "/".join([*current, part]))
        if target is None:
            current.append(part)
            continue
        followed += 1
        if followed > MAX_LINKS:
            raise BuildError(f"The link {path} -> {links[path]} leads back to itself")
        if target.startswith("/"):
            current = []
        remaining = target.split("/") + remaining
    return "/" + "/".join(current)


def _note_permissions(installed: dict[str, _Installed], note: Note) -> None:
    """List files that lose their write access for everyone"""
    changed = []
    for path, item in installed.items():
        if not isinstance(item.content, Path):
            continue
        try:
            mode = stat.S_IMODE(item.content.stat().st_mode) & 0o777
        except OSError:
            continue  # Reported when the archive is written
        if mode & WRITE_FOR_EVERYONE:
            changed.append((path, mode))
    for path, mode in changed[:PERMISSION_NOTES_LIMIT]:
        note(
            f"{path}: {mode:04o} will become {mode & ~WRITE_FOR_EVERYONE:04o}, because "
            "write access for everyone is removed"
        )
    if len(changed) > PERMISSION_NOTES_LIMIT:
        note(
            f"The same applies to {len(changed) - PERMISSION_NOTES_LIMIT} more files, "
            f"{len(changed)} in total"
        )
