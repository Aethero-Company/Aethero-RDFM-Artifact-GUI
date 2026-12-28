"""
Builds small `docker save` archives for tests
"""

import hashlib
import io
import json
import tarfile
from pathlib import Path

MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"


def add_file(tar: tarfile.TarFile, name: str, content: bytes) -> None:
    """Add a file with the given content to a tar"""
    info = tarfile.TarInfo(name)
    info.size = len(content)
    tar.addfile(info, io.BytesIO(content))


def oci_files(
    tag: str | None, layers: list[bytes], architecture: str = "arm64"
) -> dict[str, bytes]:
    """Get the files in a `docker save` archive from Docker 25 or newer"""
    blobs = {}

    def descriptor(content: bytes, media_type: str) -> dict:
        digest = hashlib.sha256(content).hexdigest()
        blobs[f"blobs/sha256/{digest}"] = content
        return {
            "mediaType": media_type,
            "digest": f"sha256:{digest}",
            "size": len(content),
        }

    layer_descriptors = [descriptor(layer, "layer") for layer in layers]
    config = {"architecture": architecture, "os": "linux", "layers": len(layers)}
    config_descriptor = descriptor(json.dumps(config).encode(), "config")
    manifest = {"config": config_descriptor, "layers": layer_descriptors}
    index = {"manifests": [descriptor(json.dumps(manifest).encode(), MANIFEST_TYPE)]}

    def blob(item: dict) -> str:
        return "blobs/" + item["digest"].replace(":", "/")

    entry = {
        "Config": blob(config_descriptor),
        "RepoTags": [tag] if tag else None,
        "Layers": [blob(layer) for layer in layer_descriptors],
    }
    return blobs | {
        "oci-layout": b'{"imageLayoutVersion": "1.0.0"}',
        "index.json": json.dumps(index).encode(),
        "manifest.json": json.dumps([entry]).encode(),
    }


def write_archive(path: Path, files: dict[str, bytes]) -> Path:
    """Write files to a .tar.gz"""
    with tarfile.open(path, "w:gz") as tar:
        for name, content in files.items():
            add_file(tar, name, content)
    return path


def write_rdfm(path: Path, update: Path, dest_dir: str) -> Path:
    """Write the parts of an RDFM single-file artifact that this tool reads"""
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as tar:
        add_file(tar, "dest_dir", f"{dest_dir}\n".encode())
        add_file(tar, "filename", f"{update.name}\n".encode())
        add_file(tar, update.name, update.read_bytes())
    with tarfile.open(path, "w") as tar:
        add_file(tar, "data/0000.tar", payload.getvalue())
    return path
