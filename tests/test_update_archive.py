import os
import tarfile
import tempfile
import unittest
from pathlib import Path

from artifact_gui.update_archive import BuildCancelled, BuildError, UpdateArchive


class UpdateArchiveTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "file").write_text("content")
        self.output = self.root / "update.tar.gz"

    def write(self) -> dict[str, tarfile.TarInfo]:
        archive = UpdateArchive()
        archive.add("app", self.source)
        archive.write(self.output)
        with tarfile.open(self.output) as tar:
            return {member.name: member for member in tar}

    def test_links_are_stored_as_files(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "nested").write_text("nested")
        (self.source / "link").symlink_to("file")
        (self.source / "directory").symlink_to(outside)
        os.link(self.source / "file", self.source / "hardlink")

        members = self.write()

        self.assertEqual(
            {"app", "app/file", "app/link", "app/hardlink"}
            | {"app/directory", "app/directory/nested"},
            set(members),
        )
        self.assertTrue(all(m.isreg() or m.isdir() for m in members.values()))
        with tarfile.open(self.output) as tar:
            self.assertEqual(b"content", tar.extractfile("app/link").read())
            self.assertEqual(b"content", tar.extractfile("app/hardlink").read())

    def test_links_can_be_kept(self) -> None:
        targets = {
            "link": "file",
            "missing": "../x",
            "absolute": "/usr/",
            "loop": "./.",
        }
        for name, target in targets.items():
            (self.source / name).symlink_to(target)
        picked = self.root / "picked"
        picked.symlink_to(self.source)
        archive = UpdateArchive()

        archive.add("app", picked, keep_links=True)
        archive.write(self.output)

        with tarfile.open(self.output) as tar:
            members = {member.name: member for member in tar}
        self.assertTrue(members.pop("app").isdir())
        self.assertTrue(members.pop("app/file").isreg())
        self.assertTrue(all(member.issym() for member in members.values()))
        self.assertEqual(
            {f"app/{name}": target for name, target in targets.items()},
            {name: member.linkname for name, member in members.items()},
        )

    def test_metadata(self) -> None:
        script = self.source / "script"
        script.write_text("")
        script.chmod(0o4750)
        (self.source / "empty").mkdir()

        members = self.write()

        self.assertEqual(0o750, members["app/script"].mode)
        self.assertTrue(members["app/empty"].isdir())
        for member in members.values():
            self.assertEqual((0, 0, "root"), (member.uid, member.gid, member.uname))

    def test_rejects_unusable_sources(self) -> None:
        cases = {
            "broken link": lambda path: path.symlink_to("missing"),
            "links back": lambda path: path.symlink_to(self.source),
            "not a regular file": os.mkfifo,
        }
        for message, create in cases.items():
            with self.subTest(message):
                path = self.source / "bad"
                create(path)
                with self.assertRaisesRegex(BuildError, message):
                    self.write()
                path.unlink()

    def test_rejects_bad_names(self) -> None:
        archive = UpdateArchive()
        archive.add_bytes("app/index", b"")
        for name in ("app/index", "app//index", "/etc/x", "a/../../b", "", "a\0"):
            with self.subTest(name), self.assertRaises(BuildError):
                archive.add_bytes(name, b"")

    def test_unreadable_file_is_reported(self) -> None:
        archive = UpdateArchive()
        archive.add("app", self.source)
        (self.source / "file").unlink()
        with self.assertRaisesRegex(BuildError, "source/file: No such file"):
            archive.write(self.output)

    def test_can_be_cancelled_inside_a_file(self) -> None:
        (self.source / "file").write_bytes(bytes(1024 * 1024))
        archive = UpdateArchive()
        archive.add("app/file", self.source / "file")
        calls = []

        def check() -> None:
            calls.append(None)
            if len(calls) > 3:  # noqa: PLR2004
                raise BuildCancelled

        with self.assertRaises(BuildCancelled):
            archive.write(self.output, check)


if __name__ == "__main__":
    unittest.main()
