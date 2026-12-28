import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

from artifact_gui.container_delta import aethero_container_delta
from artifact_gui.container_delta.aethero_container_delta import create_delta
from artifact_gui.container_update import (
    build_app_archive,
    build_removal_archive,
    canonical_tag,
    check_services,
    describe_delta,
    extract_base_images,
    merge_tags,
    read_image_archive,
    read_services,
    service_images,
)
from artifact_gui.update_archive import BuildError, UpdateArchive
from tests.images import add_file, oci_files, write_archive, write_rdfm
from tests.onboard import unpack_container_update, updated_index

BASE_LAYER = b"base layer" * 1000


class ContainerTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def image(self, name: str, files: dict[str, bytes]) -> Path:
        return write_archive(self.root / name, files)

    def file(self, name: str, content: str = "") -> Path:
        path = self.root / name
        path.write_text(content)
        return path

    def unpack(self, archive: UpdateArchive) -> dict[str, bytes | None]:
        update = self.root / "update.tar.gz"
        archive.write(update)
        return unpack_container_update(update)


class ImageArchiveTest(ContainerTest):
    def test_full_and_delta(self) -> None:
        old = self.image("v1.tar.gz", oci_files("app:v1", [BASE_LAYER, b"one"]))
        new = self.image("v2.tar.gz", oci_files("app:v2", [BASE_LAYER, b"two"]))
        delta = self.root / "delta.tar.gz"
        create_delta(old, new, delta)

        full_info, delta_info = read_image_archive(new), read_image_archive(delta)

        self.assertEqual({"docker.io/library/app:v2"}, set(full_info.tags))
        self.assertEqual({}, full_info.missing_layers)
        self.assertEqual(full_info.tags, delta_info.tags)
        self.assertEqual([len(BASE_LAYER)], list(delta_info.missing_layers.values()))

    def delta_report(self, base: Path, target: Path) -> str:
        """Run the delta tool like the GUI does"""
        command = [sys.executable, aethero_container_delta.__file__, "create"]
        command += ["--base", base, "--target", target]
        command += ["--output", self.root / "delta.tar.gz"]
        return subprocess.run(
            command, check=True, capture_output=True, text=True
        ).stdout

    def test_describes_image_without_new_layers(self) -> None:
        old = self.image("v1.tar.gz", oci_files("app:v1", [BASE_LAYER, b"one"]))
        new = self.image("v2.tar.gz", oci_files("app:v2", [BASE_LAYER, b"two"]))

        changed = self.delta_report(old, new)
        self.assertIn("delta: ", changed)
        self.assertEqual(changed, describe_delta(changed, "3.3 KB"))

        *layers, summary = describe_delta(
            self.delta_report(old, old), "3.3 KB"
        ).splitlines()
        self.assertEqual(["reuse", "reuse"], [line.split("\t")[0] for line in layers])
        self.assertTrue(summary.startswith("No new layers. The 3.3 KB are only"))

    def test_legacy_layout_with_shared_layer(self) -> None:
        config = json.dumps({"architecture": "arm64", "os": "linux"}).encode()
        entry = {
            "Config": "c.json",
            "RepoTags": ["org/app:v1"],
            "Layers": ["a/layer.tar", "b/layer.tar"],
        }
        path = self.root / "legacy.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            add_file(tar, "c.json", config)
            add_file(tar, "a/layer.tar", b"layer")
            link = tarfile.TarInfo("b/layer.tar")
            link.type, link.linkname = tarfile.SYMTYPE, "../a/layer.tar"
            tar.addfile(link)
            add_file(tar, "manifest.json", json.dumps([entry]).encode())

        self.assertEqual({"docker.io/org/app:v1"}, set(read_image_archive(path).tags))

        incomplete = {"c.json": config, "manifest.json": json.dumps([entry]).encode()}
        with self.assertRaisesRegex(BuildError, "missing layer: a/layer.tar"):
            read_image_archive(self.image("incomplete.tar.gz", incomplete))

    def test_rejects_unusable_archives(self) -> None:
        files = oci_files("app:v1", [BASE_LAYER])
        config = json.loads(files["manifest.json"])[0]["Config"]
        layer = json.loads(files["manifest.json"])[0]["Layers"][0]
        cases = {
            "manifest.json": {k: v for k, v in files.items() if k != "manifest.json"},
            "missing image metadata": {k: v for k, v in files.items() if k != config},
            "hash mismatch": files | {layer: b"damaged"},
            "built for linux/amd64": oci_files("app:v1", [BASE_LAYER], "amd64"),
            "contains no images": files | {"manifest.json": b"[]"},
        }
        for message, content in cases.items():
            with self.subTest(message), self.assertRaisesRegex(BuildError, message):
                read_image_archive(self.image("bad.tar.gz", content))

    def test_rejects_other_files(self) -> None:
        good = self.image("good.tar.gz", oci_files("app:v1", [BASE_LAYER]))
        truncated = self.root / "truncated.tar.gz"
        truncated.write_bytes(good.read_bytes()[:-200])
        for path in (truncated, self.file("text.tar.gz", "text"), self.root):
            with self.subTest(path), self.assertRaises(BuildError):
                read_image_archive(path)

    def test_conflicting_tags(self) -> None:
        one = read_image_archive(self.image("a.tar.gz", oci_files("app:v1", [b"1"])))
        two = read_image_archive(
            self.image("b.tar.gz", oci_files("docker.io/library/app:v1", [b"1", b"2"]))
        )
        self.assertEqual({"docker.io/library/app:v1"}, merge_tags({"a": one, "c": one}))
        with self.assertRaisesRegex(BuildError, "a and b contain different images"):
            merge_tags({"a": one, "b": two})

    def test_canonical_tag(self) -> None:
        for tag, expected in {
            "myapp:v1": "docker.io/library/myapp:v1",
            "index.docker.io/org/app:v1": "docker.io/org/app:v1",
            "docker.io/alpine:3.20": "docker.io/library/alpine:3.20",
            "aethero/app:v1": "docker.io/aethero/app:v1",
            "localhost/app:v1": "localhost/app:v1",
            "registry:5000/app:v1": "registry:5000/app:v1",
            "ghcr.io/org/app:v1": "ghcr.io/org/app:v1",
        }.items():
            self.assertEqual(expected, canonical_tag(tag))


class AppArchiveTest(ContainerTest):
    def setUp(self) -> None:
        super().setUp()
        self.compose = self.file("compose.yaml", "services: {}")
        self.archive = self.image("app-v1.tar.gz", oci_files("app:v1", [BASE_LAYER]))

    def build(self, *extras: Path, name: str = "app", legacy: bool = False) -> dict:
        images = [("app-v1.tar.gz", self.archive)]
        return self.unpack(
            build_app_archive(name, self.compose, images, list(extras), legacy)
        )

    def test_updating_keeps_other_apps(self) -> None:
        contents = self.build(self.file(".env", "A=1"))

        self.assertEqual(
            {"index-append", "app/index", "app/compose.yaml", "app/app-v1.tar.gz"}
            | {"app/.env"},
            set(contents),
        )
        self.assertEqual(b"compose.yaml\napp-v1.tar.gz\n", contents["app/index"])
        self.assertEqual(
            ["other/index", "app/index"], updated_index(contents, ["other/index"])
        )

    def test_legacy_index_replaces_other_apps(self) -> None:
        contents = self.build(legacy=True)
        self.assertNotIn("index-append", contents)
        self.assertEqual(["app/index"], updated_index(contents, ["other/index"]))

    def test_removal(self) -> None:
        contents = self.unpack(build_removal_archive("app"))
        self.assertEqual({"index-remove": b"app/index\n"}, contents)
        self.assertEqual(
            ["other/index"], updated_index(contents, ["app/index", "other/index"])
        )

    def test_rejects_conflicting_files(self) -> None:
        other = self.root / "other"
        other.mkdir()
        for name in ("index", "compose.yaml", "app-v1.tar.gz"):
            (other / name).write_text("")
            with self.subTest(name), self.assertRaises(BuildError):
                self.build(other / name)

    def test_rejects_bad_names(self) -> None:
        for name in ("", "a/b", "..", ".app", "my app", "index", "index-append"):
            with self.subTest(name), self.assertRaises(BuildError):
                self.build(name=name)
            with self.subTest(name), self.assertRaises(BuildError):
                build_removal_archive(name)
        self.compose = self.file("compose.txt")
        with self.assertRaisesRegex(BuildError, r"must end in \.yaml"):
            self.build()
        self.compose = self.file(" compose.yaml")
        with self.assertRaisesRegex(BuildError, "outer spaces"):
            self.build()

    def test_extracting_base_images(self) -> None:
        extra = self.file("dataset.tar.gz", "not an image")
        update = self.root / "app_v1.tar.gz"
        build_app_archive(
            "app", self.compose, [("app-v1.tar.gz", self.archive)], [extra]
        ).write(update)
        artifact = write_rdfm(self.root / "a.rdfm", update, "/data/container-updates")
        output = self.root / "extracted"
        output.mkdir()

        (image,) = extract_base_images(artifact, output)

        self.assertEqual("app-v1.tar.gz", image.name)
        self.assertEqual(self.archive.read_bytes(), image.read_bytes())

        other = write_rdfm(self.root / "b.rdfm", update, "/data/multifile-updates")
        with self.assertRaisesRegex(BuildError, "not a container update"):
            extract_base_images(other, output)


class ComposeTest(ContainerTest):
    def services(self, text: str) -> dict[str, dict]:
        return read_services(self.file("compose.yaml", text))

    def test_warns_about_unavailable_images(self) -> None:
        services = self.services("""
x-common: &common
  image: app:v1
services:
  included: {<<: *common}
  latest: {image: org/tool}
  absent: {image: "redis:8"}
  absent2: {image: "redis:8"}
  variable: {image: "${IMAGE}"}
  built: {build: .}
  optional: {image: "debug:1", profiles: [debug]}
  reset: {image: "app:v1", ports: !reset []}
""")
        provided = {"docker.io/library/app:v1", "docker.io/org/tool:latest"}

        warnings = check_services(services, provided)

        expected = ("redis:8 (used by absent, absent2)", "${IMAGE} (used by variable)")
        expected += ("'build' is set without 'image' for built",)
        self.assertEqual(len(expected), len(warnings))
        for start, warning in zip(expected, warnings, strict=True):
            self.assertTrue(warning.startswith(start), warning)
        self.assertEqual(5, len(service_images(services)))

    def test_rejects_other_files(self) -> None:
        for text in ("", "a: [", "- list", "volumes: {}", "services: []"):
            with self.subTest(text), self.assertRaises(BuildError):
                self.services(text)
        self.assertEqual({}, self.services("include: [other.yaml]"))


if __name__ == "__main__":
    unittest.main()
