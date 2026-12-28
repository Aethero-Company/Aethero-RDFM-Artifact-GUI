"""
Stand-ins for the updaters on the ECM

These follow the documented behavior of rdfm-multifile and the container importer,
so that tests can check what an update would do. They are not the real code.
"""

import gzip
import shutil
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


def install_multifile(update: Path, data: Path) -> None:
    """Unpack an update and apply its index, with `data` standing in for /data.

    Raises an exception wherever the real tool would log an error.
    """

    def on_device(destination: str) -> Path:
        assert destination == "/data" or destination.startswith("/data/")
        return data / destination.removeprefix("/data").lstrip("/")

    with tempfile.TemporaryDirectory(dir=data.parent) as staging:
        root = Path(staging).resolve()
        with tarfile.open(update, "r") as tar:
            tar.extractall(root, filter="data")
        for raw_line in (root / "index").read_text().splitlines():
            line = raw_line.strip()
            fields = line.split("|")
            if len(fields) not in (2, 3) or fields[2:] not in ([], ["m"], ["o"]):
                raise ValueError(f"bad index line: {line}")
            source = (root / fields[0]).resolve()
            destination = on_device(fields[1])
            if not source.exists() or root not in source.parents:
                raise ValueError(f"bad source: {line}")
            destination.mkdir(parents=True, exist_ok=True)
            if not source.is_dir():
                shutil.move(source, destination / source.name)
                continue
            if fields[2:] == ["o"]:
                for item in destination.iterdir():
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
            for item in list(source.rglob("*")):
                target = destination / item.relative_to(source)
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(item, target)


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
