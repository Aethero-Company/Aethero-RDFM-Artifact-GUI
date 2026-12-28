"""
Container Delta Artifact Tab - App updates without the layers the ECM already has
"""

import sys
import tkinter as tk
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import ttk

from artifact_gui.container_delta import aethero_container_delta
from artifact_gui.container_update import (
    archive_stem,
    describe_delta,
    extract_base_images,
)
from artifact_gui.tabs.archive_tab import format_size
from artifact_gui.tabs.artifact_tabs.container_app import ContainerAppTab, ImageSource
from artifact_gui.tabs.artifact_tabs.docker import DockerImageSelectionDialog
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import DEVICE_PLATFORM, STANDARD_PAD
from artifact_gui.update_archive import BuildError
from artifact_gui.utils import FILETYPES_DELTA_BASE, FILETYPES_IMAGE, browse_file

NO_BASE_TEXT = "None (send full image)"
HINT_TEXT = (
    "The base must be the release that is on the ECM, or the one before it. "
    "List every image of the app. For an unchanged image, use the same release as "
    "both the new release and the base."
)


@dataclass(frozen=True)
class DeltaImage:
    """A new image and the release that the ECM has"""

    target: ImageSource
    base: Path | None = None


class ContainerDeltaCreator(ContainerAppTab):
    """Tab for app updates that only contain new image layers"""

    CREATE_TEXT = "Create Container Delta Artifact"
    DEFAULT_OUTPUT = "container-delta-artifact.rdfm"

    def setup_images_section(self) -> None:
        self.images: list[DeltaImage] = []
        ttk.Label(self.form, text="Images:").grid(
            row=2, column=0, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="nw"
        )
        frame, self.table = self.create_table(
            self.form, {"target": ("New Release", 240), "base": ("Base on ECM", 200)}, 5
        )
        frame.grid(
            row=2,
            column=1,
            rowspan=4,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="nsew",
        )
        self.create_image_buttons(
            {
                "Add from Docker": self.add_from_docker,
                "Add from File": self.add_from_file,
                "Set Base": self.set_base,
                "Remove": self.remove_image,
            }
        )

    def setup_options(self) -> None:
        hint = ttk.Label(
            self.form,
            text=HINT_TEXT,
            foreground=AetheroTheme.SECONDARY_TEXT,
            justify=tk.LEFT,
            wraplength=560,
        )
        hint.grid(
            row=6,
            column=3,
            columnspan=3,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="w",
        )

    def selected_images(self) -> list[DeltaImage]:
        return self.images

    # -------------------------------------------------------------- images

    def add_from_docker(self) -> None:
        """Add new releases from the local Docker"""
        for name in DockerImageSelectionDialog(self.form).show():
            self.add_image(ImageSource(name, from_docker=True))

    def add_from_file(self) -> None:
        """Add a new release from an image archive"""
        path = browse_file(title="Select New Release", filetypes=FILETYPES_IMAGE)
        if path:
            self.add_image(ImageSource(path, from_docker=False))

    def add_image(self, target: ImageSource) -> None:
        """Add an image to the list and select it"""
        targets = [image.target for image in self.images]
        if target not in targets:
            self.images.append(DeltaImage(target))
            targets.append(target)
        self._refresh(targets.index(target))

    def set_base(self) -> None:
        """Choose the base of the selected image"""
        index = self._selected_index()
        if index is None:
            self.show_warning("No Image Selected", "Select an image in the list first")
            return
        path = browse_file(
            title="Select Release on the ECM", filetypes=FILETYPES_DELTA_BASE
        )
        if path:
            self.images[index] = replace(self.images[index], base=Path(path))
            self._refresh(index)

    def remove_image(self) -> None:
        """Remove the selected image"""
        index = self._selected_index()
        if index is not None:
            del self.images[index]
            self._refresh(min(index, len(self.images) - 1))

    def _selected_index(self) -> int | None:
        selection = self.table.selection()
        return self.table.index(selection[0]) if selection else None

    def _refresh(self, selected: int) -> None:
        """Show the current images"""
        self.table.delete(*self.table.get_children())
        for image in self.images:
            target = image.target
            self.table.insert(
                "",
                tk.END,
                values=(
                    target.name if target.from_docker else target.archive_name,
                    image.base.name if image.base else NO_BASE_TEXT,
                ),
            )
        rows = self.table.get_children()
        if rows:
            self.table.selection_set(rows[selected])
            self.table.see(rows[selected])
        self.update_images_warning()

    # --------------------------------------------------------------- build

    def confirm_create(self) -> bool:
        if any(image.base for image in self.images):
            return True
        self.show_warning(
            "Validation Error",
            "Set the base of at least one image. To send only full images, use the "
            "Docker Container Artifact tab.",
        )
        return False

    def prepare_images(
        self, images: list[DeltaImage], staging: Path
    ) -> list[tuple[str, Path]]:
        archives = []
        for number, image in enumerate(images):
            directory = staging / f"image-{number}"
            directory.mkdir()
            target = self.fetch_image(image.target, directory)
            stem = archive_stem(image.target.archive_name)
            if image.base:
                name = f"{stem}-delta.tar.gz"
                output = directory / name
                self._create_delta(image.base, target, output, directory)
            else:
                name, output = f"{stem}.tar.gz", target
            archives.append((name, output))
            if image.base and image.target.from_docker:
                # The artifact will not contain the full image
                self.log(
                    f"To use {image.target.name} as a base later, save the full image:"
                    f"\n  docker save --platform {DEVICE_PLATFORM} {image.target.name}"
                    f" | gzip > {stem}.tar.gz\n"
                )
        return archives

    def _create_delta(
        self, base: Path, target: Path, output: Path, directory: Path
    ) -> None:
        """Write the target without the layers that the base has"""
        if not base.is_file():
            raise BuildError(f"Base not found: {base}")
        candidates = [base]
        if base.suffix == ".rdfm":
            self.log(f"Extracting images from {base.name}\n")
            extracted = directory / "base"
            extracted.mkdir()
            candidates = extract_base_images(base, extracted, self.check_cancelled)
        chosen = candidates[0]
        if len(candidates) > 1:
            chosen = self._closest_base(base, candidates, target)

        self.log(f"Comparing {target.name} with {chosen.name}\n")
        try:
            report = self._run_delta_tool(
                "create",
                *("--base", str(chosen)),
                *("--target", str(target)),
                *("--output", str(output)),
            )
        except BuildError as e:
            # The tool does not say which archive it could not use
            self._list_layers(chosen, base)
            raise BuildError(f"Cannot create a delta for {target.name}: {e}") from e
        self.log(describe_delta(report, format_size(output.stat().st_size)))

    def _closest_base(self, base: Path, candidates: list[Path], target: Path) -> Path:
        """Find the image that shares the most data with the target"""
        wanted = self._list_layers(target, target)
        shared: dict[Path, int] = {}
        for candidate in candidates:
            try:
                layers = self._list_layers(candidate, base)
            except BuildError as e:
                self.log(f"  Skipping {candidate.name}: {e}\n")
                continue
            shared[candidate] = sum(wanted[layer] for layer in wanted.keys() & layers)
        if not shared:
            raise BuildError(f"No image in {base.name} can be used as a base")
        return max(shared, key=shared.get)

    def _list_layers(self, archive: Path, origin: Path) -> dict[str, int]:
        """Get the size of each layer in a full image archive.

        Args:
            archive: Archive to read
            origin: File chosen by the user that the archive came from
        """
        try:
            lines = self._run_delta_tool("inspect", str(archive)).splitlines()
        except BuildError as e:
            hint = ""
            if "missing image member: blobs/" in str(e):
                hint = (
                    ". It is probably a delta itself. Use a full image of that release"
                )
            raise BuildError(
                f"{origin.name} is not a full image archive: {e}{hint}"
            ) from e
        sizes = (line.split("\t") for line in lines)
        return {name: int(size) for size, name in sizes}

    def _run_delta_tool(self, *args: str) -> str:
        """Run the delta tool in its own process, so that it can be cancelled"""
        return self.run_tool([sys.executable, aethero_container_delta.__file__, *args])
