import shutil
import stat
import tarfile
import tempfile
import unittest
from pathlib import Path

from artifact_gui.multifile_update import (
    FORBIDDEN_DIRS,
    PROTECTED_DIRS,
    MultifileEntry,
    build_multifile_archive,
    describe_entry,
    format_index,
    normalize_destination,
)
from artifact_gui.update_archive import BuildError
from tests.onboard import FORBIDDEN, install_multifile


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
        self.notes: list[str] = []
        build_multifile_archive(list(entries), self.notes.append).write(update)
        install_multifile(update, self.data)
        found = {}
        for path in self.data.rglob("*"):
            name = str(path.relative_to(self.data))
            if path.is_symlink():
                found[name] = f"-> {path.readlink()}"
            elif path.is_file():
                found[name] = path.read_text()
        return found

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

    def test_same_entry_twice(self) -> None:
        source = self.file("configs/a")
        for path in (source, source.parent):
            entry = MultifileEntry(path, "/data/app")
            self.assert_conflict("installed to /data/app/a twice", entry, entry)
        self.assertEqual(
            {"one/a": "new", "two/a": "new"},
            self.install(
                MultifileEntry(source, "/data/one"), MultifileEntry(source, "/data/two")
            ),
        )

    def test_overwriting_a_directory_of_another_entry(self) -> None:
        """rdfm-multifile rejects this even if the directory is still empty"""
        source = self.file("configs/a").parent
        outer = self.root / "local/outer"
        (outer / "inner").mkdir(parents=True)
        self.assert_conflict(
            "cannot overwrite /data/app/inner",
            MultifileEntry(outer, "/data/app", overwrite=True),
            MultifileEntry(source, "/data/app/inner", overwrite=True),
        )

    def test_forbidden_directories(self) -> None:
        self.assertEqual({str(path) for path in FORBIDDEN}, FORBIDDEN_DIRS)
        file = self.file("configs/a")
        for path in sorted(FORBIDDEN_DIRS):
            above = self.file(f"above{path}/x").parents[1]
            with self.subTest(path):
                for destination in (path, f"{path}/sub"):
                    for overwrite in (False, True):
                        self.assert_conflict(
                            f"into {path}",
                            MultifileEntry(file.parent, destination, overwrite),
                        )
                    self.assert_conflict(
                        f"into {path}", MultifileEntry(file, destination)
                    )
                self.assert_conflict(f"to {path}", MultifileEntry(above, "/data"))
            shutil.rmtree(above)
        build_multifile_archive([MultifileEntry(file, "/data/journal2")])

    def test_links_are_kept(self) -> None:
        library = self.file("lib/libfoo.so.1.2").parent
        links = {
            "libfoo.so": "libfoo.so.1",
            "libfoo.so.1": "libfoo.so.1.2",
            "folder": "../lib",
            "current": "../releases/3",
            "python": "/usr/bin/python3",
            "network": "/data/.network/10-aethero-network.conf",
            "data": "/data",
            "root": "/",
        }
        for name, target in links.items():
            (library / name).symlink_to(target)

        installed = self.install(MultifileEntry(library, "/data/lib"))

        self.assertEqual(
            {"lib/libfoo.so.1.2": "new"}
            | {f"lib/{name}": f"-> {target}" for name, target in links.items()},
            installed,
        )
        self.assertIn("not in this update", self.notes[0])
        self.assertEqual(
            [
                "  /data/lib/current -> ../releases/3",
                "  /data/lib/network -> /data/.network/10-aethero-network.conf",
                "  /data/lib/python -> /usr/bin/python3",
            ],
            self.notes[1:],
        )

    def test_picked_links_are_followed(self) -> None:
        file = self.file("configs/a")
        for target in (file, file.parent):
            link = self.root / "local" / f"picked-{target.name}"
            link.symlink_to(target)
        self.assertEqual(
            {"picked-a": "new", "x/a": "new"},
            self.install(
                MultifileEntry(self.root / "local/picked-a"),
                MultifileEntry(self.root / "local/picked-configs", "/data/x"),
            ),
        )
        self.assertEqual([], self.notes)

    def test_links_into_forbidden_directories(self) -> None:
        folder = self.file("tree/sub/file").parents[1]
        link = folder / "sub/bad"
        (folder / "to-data").symlink_to("/data")
        for path in sorted(FORBIDDEN_DIRS):
            name = path.removeprefix("/data/")
            for target in (
                path,
                f"{path}/x",
                f"../../{name}",
                f"/usr/../data/./{name}/",
                f"../to-data/{name}/x",
            ):
                with self.subTest(target):
                    link.symlink_to(target)
                    self.assert_conflict(
                        f"/data/app/sub/bad -> .* points into {path}",
                        MultifileEntry(folder, "/data/app"),
                    )
                    link.unlink()
        link.symlink_to("/data/journal2")
        self.install(MultifileEntry(folder, "/data/app"))

    def test_link_loops(self) -> None:
        folder = self.file("tree/file").parent
        (folder / "one").symlink_to("two")
        (folder / "two").symlink_to("/data/app/one")
        self.assert_conflict("leads back", MultifileEntry(folder, "/data/app"))

    def test_nothing_is_installed_through_a_link(self) -> None:
        folder = self.file("tree/file").parent
        (folder / "link").symlink_to("/usr")
        self.assert_conflict(
            "file or link at /data/app/link",
            MultifileEntry(folder, "/data/app"),
            MultifileEntry(folder / "file", "/data/app/link/sub"),
        )

    def test_permissions(self) -> None:
        folder = self.file("tree/0644").parent
        for mode in (0o600, 0o666, 0o700, 0o755, 0o777):
            self.file(f"tree/{mode:04o}").chmod(mode)

        self.install(MultifileEntry(folder, "/data/app"))

        for name, mode in {
            "0600": 0o600,
            "0666": 0o664,
            "0700": 0o700,
            "0755": 0o755,
            "0777": 0o775,
        }.items():
            status = (self.data / "app" / name).stat()
            self.assertEqual(mode, stat.S_IMODE(status.st_mode))
        reason = "because write access for everyone is removed"
        self.assertEqual(
            [
                f"/data/app/0666: 0666 will become 0664, {reason}",
                f"/data/app/0777: 0777 will become 0775, {reason}",
            ],
            self.notes,
        )

        for number in range(8):
            self.file(f"tree/{number}").chmod(0o666)
        self.install(MultifileEntry(folder, "/data/app"))
        self.assertEqual("The same applies to 5 more files, 10 in total", self.notes[5])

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
        self.assertEqual(22, len(PROTECTED_DIRS))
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
            ("a|/data|overwrite", "a -> /data (invalid mode: overwrite)"),
        ):
            with self.subTest(text):
                self.assertEqual(expected, format_index(text))


if __name__ == "__main__":
    unittest.main()
