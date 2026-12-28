import tarfile
import tempfile
import unittest
from pathlib import Path

from artifact_gui.multifile_update import (
    PROTECTED_DIRS,
    MultifileEntry,
    build_multifile_archive,
    describe_entry,
    format_index,
    normalize_destination,
)
from artifact_gui.update_archive import BuildError
from tests.onboard import install_multifile


class MultifileTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()

    def file(self, path: str, content: str = "new") -> Path:
        target = self.root / "local" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        return target

    def install(self, *entries: MultifileEntry) -> dict[str, str]:
        update = self.root / "update.tar.gz"
        build_multifile_archive(list(entries)).write(update)
        install_multifile(update, self.data)
        return {
            str(path.relative_to(self.data)): path.read_text()
            for path in self.data.rglob("*")
            if path.is_file()
        }

    def assert_conflict(self, message: str, *entries: MultifileEntry) -> None:
        with self.assertRaisesRegex(BuildError, message):
            build_multifile_archive(list(entries))

    def test_installs_files_and_directories(self) -> None:
        first = self.file("one/config.json", "1")
        second = self.file("two/config.json", "2")
        configs = self.file("configs/sub/b.json", "b").parents[1]
        (configs / "index").write_text("not the update's index")
        (configs / "empty").mkdir()

        installed = self.install(
            MultifileEntry(first, "/data/app1"),
            MultifileEntry(second, "/data//app2/"),
            MultifileEntry(configs, "/data/app1/config"),
        )

        self.assertEqual(
            {
                "app1/config.json": "1",
                "app2/config.json": "2",
                "app1/config/sub/b.json": "b",
                "app1/config/index": "not the update's index",
            },
            installed,
        )
        self.assertTrue((self.data / "app1/config/empty").is_dir())

    def test_merge_and_overwrite(self) -> None:
        source = self.file("configs/a").parent
        for name in ("merged", "overwritten"):
            (self.data / name).mkdir()
            (self.data / name / "old").write_text("old")

        installed = self.install(
            MultifileEntry(source, "/data/merged"),
            MultifileEntry(source, "/data/overwritten", overwrite=True),
        )

        self.assertEqual(
            {"merged/a": "new", "merged/old": "old", "overwritten/a": "new"}, installed
        )

    def test_overwriting_does_not_delete_other_entries(self) -> None:
        """Entries listed before an overwrite would otherwise be lost"""
        installed = self.install(
            MultifileEntry(self.file("extra"), "/data/app"),
            MultifileEntry(self.file("inner/x").parent, "/data/app/inner", True),
            MultifileEntry(self.file("outer/y").parent, "/data/app", True),
        )
        self.assertEqual({"app/extra", "app/inner/x", "app/y"}, set(installed))

    def test_conflicts(self) -> None:
        one, two = self.file("one/name"), self.file("two/name")
        nested = self.file("tree/inner/x").parents[1]
        self.assert_conflict(
            "Both .* would install to /data/app/name",
            MultifileEntry(one, "/data/app"),
            MultifileEntry(two.parent, "/data/app"),
        )
        self.assert_conflict(
            "would delete /data/app/inner/x",
            MultifileEntry(one.parent, "/data/app/inner", overwrite=True),
            MultifileEntry(nested, "/data/app", overwrite=True),
        )
        self.assert_conflict(
            "would delete /data/app/name",
            MultifileEntry(one.parent, "/data/app", overwrite=True),
            MultifileEntry(two.parent, "/data/app", overwrite=True),
        )
        self.assert_conflict(
            "needs a directory there",
            MultifileEntry(one, "/data/app"),
            MultifileEntry(self.file("other"), "/data/app/name"),
        )

    def test_bad_entries(self) -> None:
        source = self.file("app.conf")
        self.assert_conflict("at least one")
        self.assert_conflict(
            "without the file name", MultifileEntry(source, "/data/app/app.conf")
        )
        self.assert_conflict("does not exist", MultifileEntry(self.root / "missing"))
        self.assert_conflict("cannot contain", MultifileEntry(self.file("a|b")))
        self.assert_conflict("cannot contain", MultifileEntry(self.file("a\nb")))

    def test_protected_directories(self) -> None:
        self.assertEqual(18, len(PROTECTED_DIRS))
        source = self.file("configs/a").parent
        for path in ("/data", "/data/", "/data/./docker//"):
            self.assert_conflict("protected", MultifileEntry(source, path, True))
            build_multifile_archive([MultifileEntry(source, path)])
        build_multifile_archive([MultifileEntry(source, "/data/user/app", True)])

    def test_normalize_destination(self) -> None:
        self.assertEqual("/data/a b/c", normalize_destination(" //data/a b/./c/ "))
        for text in (
            "",
            "data/app",
            "/",
            "/etc",
            "/database",
            "/data/../etc",
            "/data/|",
        ):
            with self.subTest(text), self.assertRaises(BuildError):
                normalize_destination(text)

    def test_descriptions(self) -> None:
        source = self.file("configs/a")
        directory = source.parent
        for expected, entry in (
            ("Installs to /data/x/a", MultifileEntry(source, "/data/x")),
            ("Copies the contents of configs/", MultifileEntry(directory, "/data/x")),
            ("Deletes everything", MultifileEntry(directory, "/data/x", True)),
        ):
            self.assertTrue(describe_entry(entry).startswith(expected))

    def test_format_index(self) -> None:
        file = self.file("a.json")
        configs = self.file("configs/b").parent
        scripts = self.file("scripts/c").parent
        update = self.root / "update.tar.gz"
        build_multifile_archive(
            [
                MultifileEntry(file, "/data/app"),
                MultifileEntry(configs, "/data/app/configs"),
                MultifileEntry(scripts, "/data/scripts", True),
            ]
        ).write(update)
        with tarfile.open(update) as tar:
            index = tar.extractfile("index").read().decode()

        self.assertEqual(
            "scripts -> /data/scripts (overwrite)\n"
            "a.json -> /data/app\n"
            "configs -> /data/app/configs (merge)\n",
            format_index(index),
        )

    def test_format_index_from_elsewhere(self) -> None:
        for text, expected in (
            ("app/index\n", "app/index\n"),
            ("compose.yaml\nimage.tar.gz", "compose.yaml\nimage.tar.gz"),
            ("a|b|c|d", "a|b|c|d"),
            ("", ""),
            ("2024/logs|/data/logs|m", "2024/logs -> /data/logs (merge)"),
            ("a|/data|x", "a -> /data (x)"),
        ):
            with self.subTest(text):
                self.assertEqual(expected, format_index(text))


if __name__ == "__main__":
    unittest.main()
