"""
Stand-ins for the updaters on the ECM

These follow the documented behavior of rdfm-multifile and the container importer,
so that tests can check what an update would do. They are not the real code.
"""

import gzip
import os
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

# Folders that rdfm-multifile never installs into. Not taken from the GUI, so that a
# mistake there is noticed.
FORBIDDEN = tuple(
    PurePosixPath("/data", name)
    for name in (
        ".container-staging",
        ".multifile-staging",
        "container-update-status",
        "journal",
        "kernel-backups",
        "multifile-update-status",
        "multifile-updates",
    )
)


def install_multifile(update: Path, data: Path) -> None:
    """Install an update, with `data` standing in for /data.

    Raises an exception and changes nothing wherever the real tool would reject the
    update.
    """
    with tempfile.TemporaryDirectory(dir=data.parent) as staging:
        stage, result = Path(staging, "stage"), Path(staging, "data")
        _unpack_multifile(update, stage)
        shutil.copytree(data, result, symlinks=True)
        installed: dict[PurePosixPath, Path] = {}
        for line in (stage / "index").read_text().splitlines():
            _install_entry(line.strip(), stage, result, installed)
        shutil.rmtree(data)
        result.rename(data)


def _unpack_multifile(update: Path, stage: Path) -> None:
    """Unpack an update, following the rules for its members"""
    stage.mkdir()
    with tarfile.open(update, "r|gz") as tar:
        for member in tar:
            path = stage / member.name
            if ".." in path.parts or os.path.lexists(path):
                raise ValueError(f"unsafe or duplicate member: {member.name}")
            if any(parent.is_symlink() for parent in path.parents):
                raise ValueError(f"member behind a link: {member.name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            if member.isdir():
                path.mkdir()
            elif member.issym():
                path.symlink_to(member.linkname)
            elif member.isreg():
                path.write_bytes(tar.extractfile(member).read())
                path.chmod(member.mode & 0o775)
            else:
                raise ValueError(f"unsupported member: {member.name}")


def _install_entry(
    line: str, stage: Path, result: Path, installed: dict[PurePosixPath, Path]
) -> None:
    """Install what one line of the index asks for"""
    source_name, destination, *mode = line.split("|")
    source, folder = stage / source_name, PurePosixPath(destination)
    if mode not in ([], ["m"], ["o"]) or not os.path.lexists(source):
        raise ValueError(f"bad index line: {line}")

    items = {folder / source.name: source}
    if source.is_dir():
        items = {folder / path.relative_to(source): path for path in source.rglob("*")}
        if mode == ["o"]:
            if any(path == folder or folder in path.parents for path in installed):
                raise ValueError(f"overwrites something that was just changed: {line}")
            shutil.rmtree(_on_device(folder, result), ignore_errors=True)
        _on_device(folder, result).mkdir(parents=True, exist_ok=True)
        installed[folder] = source
    for path, item in sorted(items.items()):
        target = _on_device(path, result)
        if any(installed.get(parent, stage).is_symlink() for parent in path.parents):
            raise ValueError(f"goes through a link of the same update: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if item.is_dir() and not item.is_symlink():
            target.mkdir(exist_ok=True)
        elif path in installed:
            raise ValueError(f"installed twice: {path}")
        else:
            if item.is_symlink():
                leads_to = os.path.normpath(path.parent / item.readlink())
                _check_allowed(PurePosixPath(leads_to))
            shutil.copy2(item, target.with_name("new"), follow_symlinks=False)
            target.with_name("new").replace(target)
        installed[path] = item


def _on_device(path: PurePosixPath, result: Path) -> Path:
    """Get where a path on the ECM is in the test"""
    _check_allowed(path)
    return result / path.relative_to("/data")


def _check_allowed(path: PurePosixPath) -> None:
    if any(path == folder or folder in path.parents for folder in FORBIDDEN):
        raise ValueError(f"in a forbidden folder: {path}")


def unpack_container_update(update: Path) -> dict[str, bytes | None]:
    """Apply the importer's rules for the outer archive.

    Returns:
        Content of each file, and None for each directory
    """
    contents: dict[str, bytes | None] = {}
    with gzip.open(update, "rb") as compressed:
        with tarfile.open(fileobj=compressed, mode="r|") as tar:
            for member in tar:
                path = PurePosixPath(member.name)
                regular = member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                if not (regular or member.isdir()) or str(path) in contents:
                    raise ValueError(f"invalid or duplicate member: {member.name}")
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError(f"unsafe archive path: {member.name}")
                contents[str(path)] = (
                    tar.extractfile(member).read() if regular else None
                )
        while compressed.read(1024):
            pass
    return contents


def updated_index(contents: dict[str, bytes | None], current: list[str]) -> list[str]:
    """Get the top-level index after an update"""

    def lines(name: str) -> list[str]:
        text = (contents.get(name) or b"").decode()
        return [line.strip() for line in text.splitlines() if line.strip()]

    entries = lines("index") if "index" in contents else current
    entries = list(dict.fromkeys(entries + lines("index-append")))
    return [entry for entry in entries if entry not in lines("index-remove")]
