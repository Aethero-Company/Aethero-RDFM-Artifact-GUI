"""
Container Update - Builds updates for the container importer on the ECM

The importer validates an update only after it has been uplinked, and discards it
if anything is wrong. The checks here follow its rules, so that a bad update fails
on the ground instead.
"""

import hashlib
import json
import re
import shutil
import tarfile
import zlib
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

from artifact_gui.container_delta.aethero_container_delta import (
    BLOB,
    DIGEST,
    INDEX_TYPES,
    METADATA_LIMIT,
    copy_checked,
    link_target,
    member_path,
    members,
)
from artifact_gui.ui_constants import DEVICE_PLATFORM, DOCKER_CONTAINER_DEST_DIR
from artifact_gui.update_archive import (
    BuildError,
    CancellableReader,
    CheckCancelled,
    UpdateArchive,
    never_cancelled,
)

APP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Names with a special meaning at the top level of an update
INDEX = "index"  # Replaces the list of all apps
INDEX_APPEND = "index-append"  # Adds to it
INDEX_REMOVE = "index-remove"  # Removes from it
RESERVED_NAMES = frozenset(
    {
        INDEX,
        INDEX_APPEND,
        INDEX_REMOVE,
        "index.append",
        "index.remove",
        "index.unmanaged",
    }
)

IMAGE_SUFFIXES = (".tar.gz", ".tgz")
COMPOSE_SUFFIXES = (".yaml", ".yml")

ARCHIVE_ERRORS = (
    OSError,
    EOFError,
    tarfile.TarError,
    zlib.error,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    RecursionError,
)


# =============================================================================
# IMAGE ARCHIVES
# =============================================================================


@dataclass(frozen=True)
class ImageInfo:
    """What the importer will find in an image archive"""

    tags: dict[str, str]  # Canonical tag -> image ID
    missing_layers: dict[str, int]  # Layer -> size, for delta archives


class _JsonBuffer:
    """Keeps what is written to it only if it could be JSON"""

    def __init__(self) -> None:
        self.data: bytes | None = None

    def write(self, chunk: bytes) -> None:
        if self.data is not None:
            self.data += chunk
        elif chunk[:1] in (b"{", b"["):
            self.data = chunk


class _ImageReader:
    """Reads the metadata of a `docker save` archive in one pass.

    The delta tool has a similar class, but it refuses delta archives and does
    not report tags.
    """

    def __init__(self, path: Path, check_cancelled: CheckCancelled) -> None:
        self.sizes: dict[str, int] = {}
        self.documents: dict[str, bytes] = {}
        self.metadata: set[str] = set()
        self.layers: dict[str, int | None] = {}  # Layer -> size, if it is known
        links = {}

        with tarfile.open(path, "r|*") as tar:
            for name, member in members(tar):
                if member.issym():
                    if BLOB.fullmatch(name):
                        raise ValueError(f"blob must be a regular file: {name}")
                    links[name] = link_target(name, member.linkname)
                elif member.isfile():
                    self.sizes[name] = member.size
                    buffer = _JsonBuffer() if member.size <= METADATA_LIMIT else None
                    source = CancellableReader(tar.extractfile(member), check_cancelled)
                    copy_checked(source, buffer, name)
                    if buffer and buffer.data is not None:
                        self.documents[name] = buffer.data

        for name, target in links.items():
            if target not in self.sizes:
                raise ValueError(f"link to a file that is not in the archive: {name}")
            self.sizes[name] = self.sizes[target]
            if target in self.documents:
                self.documents[name] = self.documents[target]

    def read(self, name: str) -> bytes:
        """Get a metadata file"""
        if name not in self.documents:
            raise ValueError(f"missing image metadata: {name}")
        self.metadata.add(name)
        return self.documents[name]

    def read_tags(self) -> dict[str, str]:
        """Get the tags in manifest.json, checking each image's platform"""
        entries = json.loads(self.read("manifest.json"))
        if not entries:
            raise ValueError("it contains no images")
        tags: dict[str, str] = {}
        for entry in entries:
            content = self.read(member_path(entry["Config"]))
            config = json.loads(content)
            platform = f"{config.get('os')}/{config.get('architecture')}"
            names = entry.get("RepoTags") or []
            if platform != DEVICE_PLATFORM:
                raise ValueError(
                    f"{', '.join(names) or 'an image'} is built for {platform}, "
                    f"but the ECM needs {DEVICE_PLATFORM}"
                )
            image_id = f"sha256:{hashlib.sha256(content).hexdigest()}"
            for tag in map(canonical_tag, names):
                if tags.setdefault(tag, image_id) != image_id:
                    raise ValueError(f"{tag} refers to two different images")
            for layer in entry["Layers"]:
                self.layers.setdefault(member_path(layer), None)
        return tags

    def walk(self, descriptor: dict, visited: set[str]) -> None:
        """Follow an OCI descriptor to everything that it needs"""
        digest = DIGEST.fullmatch(descriptor["digest"])
        size = descriptor["size"]
        if not digest or type(size) is not int or size < 0:
            raise ValueError("invalid OCI descriptor")
        name = f"blobs/sha256/{digest[1]}"
        if name in self.sizes and self.sizes[name] != size:
            raise ValueError(f"blob has the wrong size: {name}")
        if name in visited or descriptor["mediaType"] not in INDEX_TYPES:
            return
        visited.add(name)
        document = json.loads(self.read(name))
        for child in document.get("manifests", []):
            self.walk(child, visited)
        for child in document.get("layers", []):
            self.walk(child, visited)
            self.layers[f"blobs/{child['digest'].replace(':', '/')}"] = child["size"]
        if "config" in document:
            self.walk(document["config"], visited)
            self.read(f"blobs/{document['config']['digest'].replace(':', '/')}")

    def info(self) -> ImageInfo:
        """Check the metadata and summarize it"""
        tags = self.read_tags()
        if "oci-layout" in self.sizes:
            visited: set[str] = set()
            for descriptor in json.loads(self.read("index.json"))["manifests"]:
                self.walk(descriptor, visited)
        missing = {
            name: size
            for name, size in self.layers.items()
            if name not in self.sizes and name not in self.metadata
        }
        # The importer can only restore layers that have a known digest and size
        for name, size in missing.items():
            if size is None or not BLOB.fullmatch(name):
                raise ValueError(f"missing layer: {name}")
        return ImageInfo(tags, missing)


def read_image_archive(
    path: Path, check_cancelled: CheckCancelled = never_cancelled
) -> ImageInfo:
    """Check a full or delta image archive.

    Args:
        path: Archive made by `docker save` or the container delta tool
        check_cancelled: Called often. Raises an exception to stop reading

    Raises:
        BuildError: If the importer would reject the archive
    """
    try:
        return _ImageReader(path, check_cancelled).info()
    except ARCHIVE_ERRORS as e:
        reason = f"missing field {e}" if isinstance(e, KeyError) else e
        raise BuildError(f"{path.name} is not a usable image archive: {reason}") from e


def merge_tags(images: dict[str, ImageInfo]) -> set[str]:
    """Get the tags in all images.

    Args:
        images: Archive name -> its contents

    Raises:
        BuildError: If two archives use one tag for different images
    """
    owners: dict[str, tuple[str, str]] = {}
    for name, info in images.items():
        for tag, image_id in info.tags.items():
            other, other_id = owners.setdefault(tag, (name, image_id))
            if other_id != image_id:
                raise BuildError(
                    f"{other} and {name} contain different images with the tag {tag}"
                )
    return set(owners)


def canonical_tag(tag: str) -> str:
    """Expand a tag to its full form, the same way as the importer"""
    first, slash, rest = tag.partition("/")
    if not slash:
        return f"docker.io/library/{tag}"
    if first in ("docker.io", "index.docker.io"):
        return f"docker.io/{rest}" if "/" in rest else f"docker.io/library/{rest}"
    if "." not in first and ":" not in first and first != "localhost":
        return f"docker.io/{tag}"
    return tag


def archive_stem(name: str) -> str:
    """Remove the extension from an archive name"""
    for suffix in (*IMAGE_SUFFIXES, ".tar"):
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    return name


def describe_delta(report: str, size: str) -> str:
    """Make the delta tool's report clear for an image without new layers.

    The tool calls the size of the whole file the delta. Without new layers, that is
    only the size of the image details, which can look like a change.

    Args:
        report: Output of the tool's create command
        size: Size of the file it wrote, as text
    """
    lines = report.splitlines()
    if any(line.startswith("send\t") for line in lines):
        return report
    layers = [line for line in lines if not line.startswith("delta:")]
    summary = (
        f"No new layers. The {size} are only the image details, which every update "
        "needs."
    )
    return "\n".join([*layers, summary]) + "\n"


def extract_base_images(
    artifact: Path, directory: Path, check_cancelled: CheckCancelled = never_cancelled
) -> list[Path]:
    """Extract the image archives from a container update artifact.

    Args:
        artifact: The .rdfm file
        directory: Existing empty directory to extract to
        check_cancelled: Called often. Raises an exception to stop extracting

    Raises:
        BuildError: If the artifact is not a container update with images
    """
    images: dict[str, Path] = {}
    indexed: set[str] = set()
    try:
        with (
            tarfile.open(artifact) as outer,
            tarfile.open(fileobj=outer.extractfile("data/0000.tar")) as payload,
        ):
            destination = payload.extractfile("dest_dir").read().decode().strip()
            if destination.rstrip("/") != DOCKER_CONTAINER_DEST_DIR:
                raise BuildError(f"{artifact.name} is not a container update")
            update = payload.extractfile("filename").read().decode().strip()
            with tarfile.open(fileobj=payload.extractfile(update), mode="r|gz") as tar:
                for member in tar:
                    path = PurePosixPath(member.name)
                    if not member.isreg():
                        continue
                    if path.name == INDEX:
                        lines = tar.extractfile(member).read().decode().splitlines()
                        indexed.update(
                            str(path.parent / line.strip()) for line in lines
                        )
                    elif path.name.endswith(IMAGE_SUFFIXES):
                        # Numbered, since two apps can use the same file name
                        target = directory / str(len(images)) / path.name
                        target.parent.mkdir()
                        source = CancellableReader(
                            tar.extractfile(member), check_cancelled
                        )
                        with target.open("wb") as output:
                            shutil.copyfileobj(source, output, 1024 * 1024)
                        images[str(path)] = target
    except ARCHIVE_ERRORS as e:
        raise BuildError(f"Cannot read images from {artifact.name}: {e}") from e

    # Other .tar.gz files can be in an update as additional files
    found = [target for name, target in images.items() if name in indexed]
    if not found:
        raise BuildError(f"{artifact.name} contains no Docker images")
    return found


# =============================================================================
# COMPOSE FILES
# =============================================================================


class _ComposeLoader(yaml.SafeLoader):
    """Accepts Compose's own tags, such as !reset and !override"""


_ComposeLoader.add_multi_constructor("!", lambda _loader, _suffix, _node: None)


def read_services(path: Path) -> dict[str, dict]:
    """Get the services in a Compose file.

    Raises:
        BuildError: If the file is not a Compose file with services
    """
    try:
        with path.open(encoding="utf-8") as f:
            compose = yaml.load(f, Loader=_ComposeLoader)
    except (OSError, UnicodeError, yaml.YAMLError) as e:
        raise BuildError(f"Cannot read {path.name}: {e}") from e
    services = compose.get("services") if isinstance(compose, dict) else None
    if not isinstance(services, dict) or not services:
        if isinstance(compose, dict) and "include" in compose:
            return {}
        raise BuildError(f"{path.name} has no services")
    return {str(name): service or {} for name, service in services.items()}


def service_images(services: dict[str, dict]) -> set[str]:
    """Get the different images that services use"""
    return {service["image"] for service in services.values() if service.get("image")}


def check_services(services: dict[str, dict], provided: Collection[str]) -> list[str]:
    """Look for services that could not start after the update.

    The importer never pulls or builds images, so every image must be in the
    update or already loaded on the ECM.

    Args:
        services: Services from the Compose file
        provided: Canonical tags of the images in the update

    Returns:
        Warnings for the user
    """
    users: dict[str | None, list[str]] = {}  # Image -> services that use it
    for name, service in services.items():
        image = service.get("image")
        # The importer does not start services with a profile
        if not service.get("profiles") and (image or "build" in service):
            users.setdefault(image, []).append(name)

    warnings = []
    for image, names in users.items():
        used_by = ", ".join(names)
        if not image:
            warnings.append(
                f"'build' is set without 'image' for {used_by}. The ECM never builds "
                "images, so use the tag of an image in this update."
            )
        elif "$" in image:
            warnings.append(
                f"{image} (used by {used_by}) contains a variable, so check yourself "
                "that the ECM will have the image."
            )
        elif _service_tag(image) not in provided:
            warnings.append(
                f"{image} (used by {used_by}) is not in this update. The update will "
                "fail unless the ECM already has it."
            )
    return warnings


def _service_tag(image: str) -> str:
    name = image.rsplit("/", 1)[-1]
    return canonical_tag(image if "@" in name or ":" in name else f"{image}:latest")


# =============================================================================
# UPDATE CONTENTS
# =============================================================================


def check_app_name(name: str) -> None:
    """Check that a name can be used as an app directory.

    Raises:
        BuildError: If it cannot
    """
    if not APP_NAME.fullmatch(name):
        raise BuildError(
            "App name can only contain characters (a-z A-Z 0-9 . _ -) and must start "
            "with a letter or number"
        )
    if name in RESERVED_NAMES:
        raise BuildError(f"App name cannot be {name}")


def build_app_archive(
    app_name: str,
    compose_file: Path,
    images: list[tuple[str, Path]],
    additional_files: list[Path],
    legacy_index: bool = False,
) -> UpdateArchive:
    """Build the archive that installs or updates one app.

    Args:
        app_name: Directory of the app on the ECM
        compose_file: Compose file of the app
        images: (name, file) of every image archive of the app
        additional_files: Other files and directories for the app directory
        legacy_index: Write the plain index that old importers need. Newer
            importers remove every other app when they see it

    Raises:
        BuildError: If the importer would reject the update
    """
    check_app_name(app_name)
    if compose_file.suffix not in COMPOSE_SUFFIXES:
        raise BuildError(f"{compose_file.name} must end in .yaml or .yml")
    for name, _ in images:
        if not name.endswith(IMAGE_SUFFIXES):
            raise BuildError(f"{name} must end in .tar.gz or .tgz")

    archive = UpdateArchive()
    indexed = [(compose_file.name, compose_file), *images]
    for name, source in indexed:
        archive.add(f"{app_name}/{name}", source)
    for source in additional_files:
        if source.name == INDEX:
            raise BuildError(
                f"{source} cannot be added, because the app's own index has that name"
            )
        archive.add(f"{app_name}/{source.name}", source)

    archive.add_bytes(
        f"{app_name}/{INDEX}", _index_content([name for name, _ in indexed])
    )
    archive.add_bytes(
        INDEX if legacy_index else INDEX_APPEND, _index_content([f"{app_name}/{INDEX}"])
    )
    return archive


def build_removal_archive(app_name: str) -> UpdateArchive:
    """Build the archive that uninstalls an app that this tool packaged.

    Raises:
        BuildError: If the name is not valid
    """
    check_app_name(app_name)
    archive = UpdateArchive()
    archive.add_bytes(INDEX_REMOVE, _index_content([f"{app_name}/{INDEX}"]))
    return archive


def _index_content(names: list[str]) -> bytes:
    for name in names:
        # Each line is stripped when it is read, and there is no quoting
        if name != name.strip() or len(name.splitlines()) != 1:
            raise BuildError(
                f"File names cannot have line breaks or outer spaces: {name!r}"
            )
    return ("\n".join(names) + "\n").encode()
