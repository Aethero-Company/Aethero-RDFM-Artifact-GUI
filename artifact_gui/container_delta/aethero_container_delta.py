#!/usr/bin/env python3
"""Create delta image archives for Aethero NxN container updates.

Compare two `docker save` archives kept on the ground: the base release that is
on the ECM and the new target release. Write the target archive without the
layers the base already has. The ECM's container importer fills those layers
in from its retained copy of the base before loading the image.

Standard library only. Docker is not needed.
"""

import argparse
import hashlib
import io
import json
import posixpath
import re
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


BLOB = re.compile(r"blobs/sha256/([0-9a-f]{64})\Z")
DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z")
METADATA_LIMIT = 16 * 1024 * 1024
# Small members are kept from the single streaming pass, so the image metadata
# can be parsed without decompressing the archive again.
BUFFER_LIMIT = 1024 * 1024
BUFFER_BUDGET = 64 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)


def member_path(name):
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\0" in name:
        raise ValueError(f"unsafe archive path: {name!r}")
    return str(path)


def link_target(name, linkname):
    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), linkname))
    if linkname.startswith("/") or target == ".." or target.startswith("../"):
        raise ValueError(f"archive link leaves the archive: {name} -> {linkname}")
    return target


def members(tar):
    seen = set()
    for member in tar:
        name = member_path(member.name)
        regular = member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
        if name in seen or not (regular or member.isdir() or member.issym()):
            raise ValueError(f"invalid or duplicate archive member: {member.name}")
        seen.add(name)
        yield name, member


def copy_checked(source, destination, name):
    blob = BLOB.fullmatch(name)
    digest = hashlib.sha256() if blob else None
    while chunk := source.read(CHUNK_SIZE):
        if destination is not None:
            destination.write(chunk)
        if digest:
            digest.update(chunk)
    if digest and digest.hexdigest() != blob[1]:
        raise ValueError(f"blob hash mismatch: {name}")


class ImageArchive:
    """Describe a `docker save` archive in one streaming pass, hashing every blob."""

    def __init__(self, path):
        self.path = Path(path)
        self.sizes = {}
        self.links = {}
        self.required = {}
        self.layers = set()
        self.oci = False
        self._buffered = {}
        metadata = set()

        budget = BUFFER_BUDGET
        with tarfile.open(self.path, "r|*") as tar:
            for name, member in members(tar):
                if member.issym():
                    if BLOB.fullmatch(name):
                        raise ValueError(f"blob must be a regular file: {name}")
                    self.links[name] = link_target(name, member.linkname)
                    continue
                if member.isdir():
                    continue
                self.sizes[name] = member.size
                keep = member.size <= min(BUFFER_LIMIT, budget)
                if not keep and not BLOB.fullmatch(name):
                    continue
                buffer = io.BytesIO() if keep else None
                with tar.extractfile(member) as source:
                    copy_checked(source, buffer, name)
                if keep:
                    self._buffered[name] = buffer.getvalue()
                    budget -= member.size

        regular = dict(self.sizes)
        for name, target in self.links.items():
            if target not in regular:
                raise ValueError(f"archive link target is not a file in the archive: {name}")
            self.sizes[name] = regular[target]

        entries = json.loads(self._read("manifest.json"))
        if not entries:
            raise ValueError("empty Docker image manifest")
        for entry in entries:
            metadata.add(member_path(entry["Config"]))
            for layer in entry["Layers"]:
                layer = member_path(layer)
                self.required[layer] = None
                self.layers.add(layer)

        if "oci-layout" in self.sizes:
            self.oci = True
            visited = set()

            def walk(descriptor, layer=False):
                digest = DIGEST.fullmatch(descriptor["digest"])
                size = descriptor["size"]
                if not digest or type(size) is not int or size < 0:
                    raise ValueError("invalid OCI descriptor")
                name = f"blobs/sha256/{digest[1]}"
                previous = self.required.get(name)
                if previous is not None and previous != size:
                    raise ValueError(f"conflicting blob sizes: {name}")
                self.required[name] = size
                (self.layers if layer else metadata).add(name)
                if name in visited or descriptor["mediaType"] not in INDEX_TYPES:
                    return
                visited.add(name)
                document = json.loads(self._read(name))
                for child in document.get("manifests", []):
                    walk(child)
                for child in document.get("layers", []):
                    walk(child, layer=True)
                if "config" in document:
                    walk(document["config"])

            for descriptor in json.loads(self._read("index.json"))["manifests"]:
                walk(descriptor)
        self.layers -= metadata
        self._buffered = {}

        for name, size in self.required.items():
            if name not in self.sizes:
                raise ValueError(f"missing image member: {name}")
            if size is not None and self.sizes[name] != size:
                raise ValueError(f"blob size mismatch: {name}")

    def _read(self, name):
        name = self.links.get(name, name)
        if name not in self.sizes or self.sizes[name] > METADATA_LIMIT:
            raise ValueError(f"missing or oversized image metadata: {name}")
        if name not in self._buffered:
            # Only metadata larger than the buffer limit needs another pass.
            with tarfile.open(self.path, "r|*") as tar:
                for member_name, member in members(tar):
                    if member_name == name:
                        buffer = io.BytesIO()
                        with tar.extractfile(member) as source:
                            copy_checked(source, buffer, name)
                        self._buffered[name] = buffer.getvalue()
                        break
        return self._buffered[name]

    def write(self, output, omitted=()):
        with tarfile.open(self.path, "r|*") as source, tarfile.open(output, "w:gz", compresslevel=1) as target:
            for name, member in members(source):
                if name not in omitted:
                    target.addfile(member, source.extractfile(member) if member.isfile() else None)


@dataclass
class DeltaReport:
    layers: list  # (name, size, reused) in name order
    delta_bytes: int
    full_bytes: int

    @property
    def reused_bytes(self):
        return sum(size for _, size, reused in self.layers if reused)


def create_delta(base, target, output, max_payload=None):
    """Write `target` to `output` without the layers `base` already has.

    Raise ValueError if either input is not a complete Docker save archive in
    the OCI layout, or if the delta is larger than `max_payload` bytes. The
    output file is only replaced once the delta is complete and within the limit.
    """
    output = Path(output)
    base = ImageArchive(base)
    target = ImageArchive(target)
    for image in (base, target):
        if not image.oci:
            raise ValueError(f"expected a complete Docker save OCI-layout archive: {image.path}")
    if output.resolve() in (base.path.resolve(), target.path.resolve()):
        raise ValueError("output must not overwrite an input archive")
    # Keep the target's metadata (index, manifests, configs) so the ECM can
    # tell which layers are missing without a separate manifest file.
    reused = {
        name for name in target.layers
        if BLOB.fullmatch(name) and target.required[name] is not None
        and base.sizes.get(name) == target.required[name] and name not in base.links
    }
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        candidate = Path(temporary) / "delta.tar.gz"
        target.write(candidate, omitted=reused)
        size = candidate.stat().st_size
        if max_payload is not None and size > max_payload:
            raise ValueError(f"delta is {size} bytes, above limit of {max_payload} bytes")
        candidate.replace(output)
    layers = [(name, target.sizes[name], name in reused) for name in sorted(target.layers)]
    return DeltaReport(layers, size, target.path.stat().st_size)


def inspect(archive):
    """Return (name, size) for each layer in a Docker save archive."""
    image = ImageArchive(archive)
    return [(name, image.sizes[name]) for name in sorted(image.layers)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect_parser = commands.add_parser("inspect", help="list the layers in an image archive")
    inspect_parser.add_argument("archive", type=Path)
    create = commands.add_parser("create", help="write the target archive without layers the base has")
    create.add_argument("--base", type=Path, required=True, help="release currently on the ECM")
    create.add_argument("--target", type=Path, required=True, help="new release")
    create.add_argument("--output", type=Path, required=True, help="delta archive to write")
    create.add_argument("--max-payload", type=int, help="maximum delta archive size in bytes")
    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            for name, size in inspect(args.archive):
                print(f"{size}\t{name}")
        else:
            report = create_delta(args.base, args.target, args.output, args.max_payload)
            for name, size, reused in report.layers:
                print(f"{'reuse' if reused else 'send'}\t{size}\t{name}")
            print(f"delta: {report.delta_bytes} bytes; full: {report.full_bytes} bytes")
            if not report.reused_bytes:
                print("No shared layers; consider sending the full archive instead.")
    except (OSError, EOFError, tarfile.TarError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
