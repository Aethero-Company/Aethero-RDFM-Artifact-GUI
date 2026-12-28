"""
Container App Tab - Form and packaging shared by the Docker and delta tabs
"""

import gzip
import subprocess
import tkinter as tk
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tkinter import ttk
from typing import ClassVar

from artifact_gui.container_update import (
    INDEX,
    ImageInfo,
    build_app_archive,
    check_app_name,
    check_services,
    merge_tags,
    read_image_archive,
    read_services,
    service_images,
)
from artifact_gui.tabs.archive_tab import ArchiveTab, format_size
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import (
    DEFAULT_DOCKER_APP_NAME,
    DEVICE_PLATFORM,
    DOCKER_CONTAINER_DEST_DIR,
    STANDARD_PAD,
)
from artifact_gui.update_archive import BuildError, UpdateArchive
from artifact_gui.utils import (
    FILETYPES_ALL,
    FILETYPES_COMPOSE,
    browse_directory,
    browse_file,
    is_duplicate_filepath,
    resolve_path,
)

COPY_SIZE = 1024 * 1024

# Errors from Docker versions that cannot select a platform (before Docker 28)
NO_PLATFORM_ERRORS = ("unknown flag: --platform", '"--platform" requires API version')


@dataclass(frozen=True)
class ImageSource:
    """An image in the local Docker, or an image archive"""

    name: str  # Docker image name or path of the archive
    from_docker: bool

    @property
    def archive_name(self) -> str:
        """Name for this image's archive"""
        if self.from_docker:
            return self.name.replace("/", "_").replace(":", "_") + ".tar.gz"
        return Path(self.name).name


@dataclass(frozen=True)
class AppUpdate:
    """Everything in an app update except for its images"""

    app_name: str
    compose_file: Path
    additional_files: list[Path]
    legacy_index: bool


class ContainerAppTab(ArchiveTab):
    """Base class for tabs that install or update an app"""

    CREATE_TEXT: ClassVar[str]
    DEFAULT_OUTPUT: ClassVar[str]

    # ------------------------------------------------------- for subclasses

    def setup_images_section(self) -> None:
        """Create the image list in rows 2 to 5 on the left"""
        raise NotImplementedError

    def setup_options(self) -> None:
        """Create anything specific to the tab in row 6 on the right"""

    def selected_images(self) -> list:
        """Get the images the user has added"""
        raise NotImplementedError

    def uses_legacy_index(self) -> bool:
        """Whether to write the index for old importers"""
        return False

    def confirm_create(self) -> bool:
        """Check settings that are specific to the tab before building"""
        return True

    def prepare_images(self, images: list, staging: Path) -> list[tuple[str, Path]]:
        """Get the image archives to package. Runs in the worker thread.

        Args:
            images: The result of selected_images
            staging: Directory for temporary files

        Returns:
            (name, file) of each archive
        """
        raise NotImplementedError

    # ------------------------------------------------------------------ UI

    def setup_ui(self) -> None:
        self.additional_files: list[str] = []
        self.compose_images: set[str] = set()

        self.form = ttk.Frame(self.frame)
        self.form.pack(fill=tk.BOTH, expand=True, padx=STANDARD_PAD, pady=STANDARD_PAD)
        # Balanced two-column layout
        self.form.columnconfigure(1, weight=2)
        self.form.columnconfigure(4, weight=2)
        # Both lists span this row, so they get the spare height
        self.form.rowconfigure(2, weight=1)

        self._setup_app_fields()
        self.setup_images_section()
        self._setup_additional_files_section()
        self.create_artifact_fields(self.form, self.DEFAULT_OUTPUT, rows=(4, 5, 6))
        self.setup_options()

        ttk.Button(
            self.form,
            text=self.CREATE_TEXT,
            command=self.create_artifact,
            style="Add.TButton",
        ).grid(row=7, column=1, columnspan=4, padx=STANDARD_PAD, pady=10)

    def _setup_app_fields(self) -> None:
        """Setup app name and compose file fields"""
        ttk.Label(self.form, text="App Name:").grid(
            row=0, column=0, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="w"
        )
        self.app_name_var = tk.StringVar(value=DEFAULT_DOCKER_APP_NAME)
        ttk.Entry(self.form, textvariable=self.app_name_var).grid(
            row=0,
            column=1,
            columnspan=2,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="ew",
        )
        self.compose_path_var, _, _ = self.create_labeled_entry_with_browse(
            self.form,
            "Compose File:",
            row=1,
            browse_title="Select Compose File",
            filetypes=FILETYPES_COMPOSE,
        )
        self.compose_path_var.trace_add("write", self._on_compose_file_changed)

    def create_image_buttons(self, buttons: dict[str, object]) -> None:
        """Create the buttons beside the image list and the warning below them.

        Args:
            buttons: Button text -> command
        """
        frame = ttk.Frame(self.form)
        frame.grid(
            row=2,
            column=2,
            rowspan=4,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="nw",
        )
        for text, command in buttons.items():
            ttk.Button(frame, text=text, command=command).pack(fill=tk.X, pady=2)
        self.images_warning = ttk.Label(
            frame,
            foreground=AetheroTheme.CYAN_ACCENT,
            wraplength=120,
            justify=tk.LEFT,
        )
        self.images_warning.pack(fill=tk.X, pady=(10, 2))

    def create_listbox(self, row: int, column: int, rowspan: int) -> tk.Listbox:
        """Create a themed listbox with scrollbars in the form's grid"""
        frame = ttk.Frame(self.form)
        frame.grid(
            row=row,
            column=column,
            rowspan=rowspan,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="nsew",
        )
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        listbox = tk.Listbox(
            frame, height=8, exportselection=False, selectmode=tk.SINGLE
        )
        listbox.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=listbox.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=listbox.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        listbox.config(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        AetheroTheme.configure_listbox(listbox)
        return listbox

    def _setup_additional_files_section(self) -> None:
        """Setup additional files listbox and buttons"""
        ttk.Label(self.form, text="Additional Files:").grid(
            row=0, column=3, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="nw"
        )
        self.files_listbox = self.create_listbox(row=0, column=4, rowspan=4)

        buttons = ttk.Frame(self.form)
        buttons.grid(
            row=0,
            column=5,
            rowspan=4,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="nw",
        )
        for text, command in (
            ("Add File", self._browse_additional_file),
            ("Add Dir", self._browse_additional_dir),
            ("Remove", self._remove_additional_file),
        ):
            ttk.Button(buttons, text=text, command=command).pack(fill=tk.X, pady=2)

    def _browse_additional_file(self) -> None:
        path = browse_file(title="Select File to Add", filetypes=FILETYPES_ALL)
        if path:
            self._add_additional_file(path, Path(path).name)

    def _browse_additional_dir(self) -> None:
        path = browse_directory(title="Select Directory to Add")
        if path:
            self._add_additional_file(path, f"{Path(path).name}/")

    def _add_additional_file(self, path: str, label: str) -> None:
        if not is_duplicate_filepath(self.files_listbox, label):
            self.additional_files.append(path)
            self.files_listbox.insert(tk.END, label)

    def _remove_additional_file(self) -> None:
        selection = self.files_listbox.curselection()
        if selection:
            self.files_listbox.delete(selection[0])
            del self.additional_files[selection[0]]

    def _on_compose_file_changed(self, *_args: object) -> None:
        """Read the images that the Compose file needs"""
        path = resolve_path(self.compose_path_var.get())
        self.compose_images = set()
        if path and path.is_file():
            # Errors are reported when the artifact is created
            with suppress(BuildError):
                self.compose_images = service_images(read_services(path))
        self.update_images_warning()

    def update_images_warning(self) -> None:
        """Show a warning if there are fewer images than the Compose file needs.

        Archives can contain several images, so this is only a reminder. The build
        compares the actual tags.
        """
        needed, provided = len(self.compose_images), len(self.selected_images())
        text = ""
        if provided < needed:
            text = (
                f"\N{WARNING SIGN} Compose uses {needed} "
                f"image{'' if needed == 1 else 's'} but {provided} provided"
            )
        self.images_warning.config(text=text)

    # --------------------------------------------------------------- build

    def create_artifact(self) -> None:
        """Check the form and build the artifact in the background"""
        app_name = self.app_name_var.get().strip()
        compose_file = self.compose_path_var.get().strip()
        details = self.read_artifact_details(
            {"App Name": app_name, "Compose File": compose_file}
        )
        if not details:
            return
        images = list(self.selected_images())
        if not images:
            self.show_warning(
                "Validation Error", "Please add at least one Docker image"
            )
            return
        try:
            check_app_name(app_name)
        except BuildError as e:
            self.show_warning("Validation Error", str(e))
            return
        compose_path = resolve_path(compose_file)
        if not compose_path.is_file():
            self.show_error("Error", f"Compose file not found: {compose_file}")
            return
        if not self.confirm_create():
            return

        update = AppUpdate(
            app_name,
            compose_path,
            [Path(path) for path in self.additional_files],
            self.uses_legacy_index(),
        )
        self.start_build(
            details,
            DOCKER_CONTAINER_DEST_DIR,
            partial(self._build_update, update, images),
        )

    def _build_update(
        self, update: AppUpdate, images: list, staging: Path
    ) -> UpdateArchive:
        """Build the update archive. Runs in the worker thread."""
        services = read_services(update.compose_file)
        archives = self.prepare_images(images, staging)

        contents: dict[str, ImageInfo] = {}
        for name, path in archives:
            self.log(f"Checking {name} ({format_size(path.stat().st_size)})\n")
            contents[name] = info = read_image_archive(path, self.check_cancelled)
            self.log(f"  Tags: {', '.join(info.tags) or 'none'}\n")
            if not info.tags:
                self.log("  Warning: Compose can only use images that have a tag\n")
            if info.missing_layers:
                size = format_size(sum(info.missing_layers.values()))
                self.log(
                    f"  Not included: {len(info.missing_layers)} layer(s) ({size}), "
                    "which must already be on the ECM\n"
                )
                if update.legacy_index:
                    self.log(
                        "  Warning: Old container importers may not support deltas\n"
                    )
        for warning in check_services(services, merge_tags(contents)):
            self.log(f"Warning: {warning}\n")

        archive = build_app_archive(
            update.app_name,
            update.compose_file,
            archives,
            update.additional_files,
            update.legacy_index,
        )
        effect = "replaces all other apps" if update.legacy_index else "other apps stay"
        self.log(f"\nInstalls or updates {update.app_name}/{INDEX} ({effect})\n")
        return archive

    def fetch_image(self, image: ImageSource, directory: Path) -> Path:
        """Get the full archive of an image. Runs in the worker thread.

        Args:
            image: Where the image comes from
            directory: Directory for an exported archive
        """
        if not image.from_docker:
            path = Path(image.name)
            if not path.is_file():
                raise BuildError(f"Image file not found: {path}")
            return path

        output = directory / image.archive_name
        if output.exists():
            raise BuildError(f"Another image is also exported as {output.name}")
        self.log(f"Exporting {image.name} from Docker\n")
        # Images pulled for one platform still list the others, and without this
        # Docker fails or exports them with missing parts
        error = self._save_image(image.name, output, "--platform", DEVICE_PLATFORM)
        if any(text in error for text in NO_PLATFORM_ERRORS):
            self.log("  This Docker version cannot select a platform\n")
            error = self._save_image(image.name, output)
        if error:
            raise BuildError(f"Could not export {image.name} from Docker: {error}")
        return output

    def _save_image(self, image: str, output: Path, *options: str) -> str:
        """Run `docker save`. Returns the error, or an empty string if it worked."""
        self.check_cancelled()
        try:
            process = subprocess.Popen(
                ["docker", "save", *options, image],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError as e:
            raise BuildError(
                "Docker is not installed or not on the PATH. Add the image from a "
                "file instead."
            ) from e
        self.cli_executor.set_current_process(process)
        try:
            with process, gzip.open(output, "wb", compresslevel=6) as archive:
                while chunk := process.stdout.read(COPY_SIZE):
                    archive.write(chunk)
                error = process.stderr.read().decode(errors="replace").strip()
        finally:
            self.cli_executor.set_current_process(None)
        if process.returncode > 0 and not self.cli_executor.cancel_requested:
            return error or f"docker save failed with code {process.returncode}"
        self.check_exit_code(process.returncode, error)
        return ""
