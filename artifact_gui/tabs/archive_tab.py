"""
Archive Tab - Base class for tabs that package an update archive

These tabs first build a .tar.gz that an updater on the ECM unpacks, then wrap it
in a single-file RDFM artifact that delivers it to that updater.
"""

import re
import shutil
import signal
import subprocess
import tempfile
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from artifact_gui.logger import get_logger
from artifact_gui.tabs.base_tab import BaseTab
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import STANDARD_PAD, SUPPORTED_DEVICE_TYPES
from artifact_gui.update_archive import BuildCancelled, BuildError, UpdateArchive
from artifact_gui.utils import FILETYPES_RDFM

logger = get_logger(__name__)

# Builds the archive, given a directory for temporary files
ArchiveBuilder = Callable[[Path], UpdateArchive]

CANCELLED_CODES = (-signal.SIGTERM, -signal.SIGKILL)
TABLE_STYLE = "Table.Treeview"
TABLE_ROW_PADDING = 8


@dataclass(frozen=True)
class ArtifactDetails:
    """The settings that every artifact has"""

    name: str
    device_type: str
    output_path: Path


def format_size(size: int) -> str:
    """Format a number of bytes for display"""
    value = float(size)
    for unit in ("bytes", "KB", "MB"):
        if value < 1024:  # noqa: PLR2004
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


class ArchiveTab(BaseTab):
    """Base class with the shared fields and the background build"""

    # ------------------------------------------------------------------ UI

    def create_artifact_fields(
        self, parent: ttk.Frame, default_output: str, rows: tuple[int, int, int]
    ) -> None:
        """Create the artifact name, output path and device type fields.

        Args:
            parent: Frame with the six-column grid that these tabs use
            default_output: Initial output file name
            rows: Rows of the name and output on the right, and device type on the left
        """
        name_row, output_row, device_row = rows
        self.default_output = default_output

        ttk.Label(parent, text="Artifact Name:").grid(
            row=name_row, column=3, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="w"
        )
        self.artifact_name_var = tk.StringVar()
        ttk.Entry(parent, textvariable=self.artifact_name_var).grid(
            row=name_row,
            column=4,
            columnspan=2,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="ew",
        )
        self.output_path_var, _, _ = self.create_labeled_entry_with_browse(
            parent,
            "Output Path:",
            row=output_row,
            entry_var=tk.StringVar(value=default_output),
            browse_title="Save Artifact As",
            browse_type="save",
            filetypes=FILETYPES_RDFM,
            start_col=3,
        )
        self.device_type_var, _ = self.create_labeled_combo(
            parent, "Device Type:", row=device_row, values=list(SUPPORTED_DEVICE_TYPES)
        )

    def create_table(
        self, parent: ttk.Frame, columns: dict[str, tuple[str, int]], height: int
    ) -> tuple[ttk.Frame, ttk.Treeview]:
        """Create a themed table with a scrollbar.

        Args:
            parent: Parent widget
            columns: Column ID -> (heading, relative width)
            height: Number of visible rows

        Returns:
            Tuple of (frame to place, table)
        """
        style = ttk.Style(parent)
        linespace = tkfont.Font(root=parent, font=("TkDefaultFont", 10)).metrics(
            "linespace"
        )
        style.configure(
            TABLE_STYLE,
            background=AetheroTheme.MID_GRAY,
            foreground=AetheroTheme.PRIMARY_TEXT,
            fieldbackground=AetheroTheme.MID_GRAY,
            rowheight=linespace + TABLE_ROW_PADDING,
        )
        style.map(
            TABLE_STYLE,
            background=[("selected", AetheroTheme.PRIMARY_BLUE)],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            f"{TABLE_STYLE}.Heading",
            background=AetheroTheme.DARK_GRAY,
            foreground=AetheroTheme.PRIMARY_TEXT,
            relief="flat",
        )
        style.map(
            f"{TABLE_STYLE}.Heading", background=[("active", AetheroTheme.LIGHT_GRAY)]
        )

        frame = ttk.Frame(parent)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        table = ttk.Treeview(
            frame,
            columns=tuple(columns),
            show="headings",
            selectmode="browse",
            height=height,
            style=TABLE_STYLE,
        )
        for column, (heading, width) in columns.items():
            table.heading(column, text=heading, anchor="w")
            table.column(column, width=width, stretch=True)
        table.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        table.configure(yscrollcommand=scrollbar.set)
        return frame, table

    def read_artifact_details(
        self, other_fields: dict[str, str]
    ) -> ArtifactDetails | None:
        """Read and check the shared fields.

        Args:
            other_fields: Other required fields of the tab, checked at the same time

        Returns:
            The settings, or None after telling the user what is wrong
        """
        name = self.artifact_name_var.get().strip()
        device_type = SUPPORTED_DEVICE_TYPES[self.device_type_var.get()]
        if not self.validate_required_fields(
            other_fields | {"Artifact Name": name, "Device Type": device_type}
        ):
            return None
        if re.search(r"[^a-zA-Z0-9._]", name):
            self.show_warning(
                "Validation Error",
                "Artifact name can only contain characters (a-z A-Z 0-9 . _)",
            )
            return None
        output_path = self.resolve_output_path(
            self.output_path_var.get().strip(), self.default_output
        )
        if not output_path.parent.is_dir():
            self.show_warning(
                "Validation Error",
                f"The output folder does not exist: {output_path.parent}",
            )
            return None
        return ArtifactDetails(name, device_type, output_path)

    # --------------------------------------------------------------- build

    def start_build(
        self, details: ArtifactDetails, dest_dir: str, build: ArchiveBuilder
    ) -> None:
        """Build an artifact in the background.

        Args:
            details: Settings of the artifact
            dest_dir: Directory on the ECM that the archive is delivered to
            build: Creates the archive. Runs in another thread, so it must not
                use any widgets
        """
        if self.cli_executor.is_command_running():
            self.show_warning(
                "Busy", "Wait for the current command to finish, or cancel it first"
            )
            return
        self.cli_executor.reset_cancel_state()
        self.cli_executor.set_current_process(None, is_running=True)
        threading.Thread(
            target=self._run_build, args=(details, dest_dir, build), daemon=True
        ).start()

    def _run_build(
        self, details: ArtifactDetails, dest_dir: str, build: ArchiveBuilder
    ) -> None:
        """Build an artifact and report the result. Runs in the worker thread."""
        queue = self.cli_executor.output_queue
        queue.put(("clear", None))
        queue.put(("status", f"Creating {details.output_path.name}..."))
        queue.put(("command_started", None))
        staging = None
        try:
            # Images can be larger than /tmp, which is often in RAM
            staging = Path(
                tempfile.mkdtemp(prefix=".rdfm-build-", dir=details.output_path.parent)
            )
            archive = build(staging)
            payload = staging / f"{details.name}.tar.gz"
            self.log(f"\nCreating {payload.name}\n")
            archive.write(payload, self.check_cancelled)
            self._write_artifact(details, dest_dir, payload)
        except BuildCancelled:
            self.log("\nOperation cancelled by user\n")
            queue.put(("status", "Cancelled"))
        except (BuildError, OSError) as e:
            self.log(f"\nError: {e}\n")
            queue.put(("status", "Artifact creation failed"))
        except Exception as e:
            logger.exception("Artifact creation failed")
            self.log(f"\nUnexpected error: {e!r}\n")
            queue.put(("status", "Artifact creation failed"))
        finally:
            if staging:
                shutil.rmtree(staging, ignore_errors=True)
                if staging.exists():
                    self.log(f"Could not remove temporary files in {staging}\n")
            self.cli_executor.clear_current_process()
            queue.put(("command_finished", None))

    def _write_artifact(
        self, details: ArtifactDetails, dest_dir: str, payload: Path
    ) -> None:
        """Wrap the archive in an RDFM artifact"""
        # Written next to the payload first, so that a failed or cancelled run
        # leaves an existing artifact alone
        unfinished = payload.with_name("artifact.rdfm")
        self.log("Running rdfm-artifact...\n")
        output = self.run_tool(
            [
                "rdfm-artifact",
                "write",
                "single-file",
                "--artifact-name",
                details.name,
                "--device-type",
                details.device_type,
                "--file",
                str(payload),
                "--dest-dir",
                dest_dir,
                "--output-path",
                str(unfinished),
            ]
        )
        self.log(output)
        unfinished.replace(details.output_path)
        size = format_size(details.output_path.stat().st_size)
        self.log(f"\nArtifact created successfully: {details.output_path} ({size})\n")
        self.cli_executor.output_queue.put(("status", "Artifact created successfully"))

    # ----------------------------------------------------- worker helpers

    def log(self, text: str) -> None:
        """Add text to the output area. Safe to call from any thread."""
        self.cli_executor.output_queue.put(("output", text))

    def check_cancelled(self) -> None:
        """Stop the build if the user has cancelled it"""
        if self.cli_executor.cancel_requested:
            raise BuildCancelled

    def run_tool(self, args: list[str]) -> str:
        """Run a program that the user can cancel.

        Args:
            args: Program and its arguments

        Returns:
            What it wrote to stdout

        Raises:
            BuildError: If it is missing or fails
        """
        self.check_cancelled()
        try:
            process = subprocess.Popen(
                args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
        except FileNotFoundError as e:
            raise BuildError(f"{args[0]} is not installed or not on the PATH") from e
        self.cli_executor.set_current_process(process)
        try:
            stdout, stderr = process.communicate()
        finally:
            self.cli_executor.set_current_process(None)
        self.check_exit_code(process.returncode, stderr or stdout)
        return stdout

    def check_exit_code(self, code: int, error: str) -> None:
        """Turn the exit code of a finished program into an exception"""
        self.check_cancelled()
        if code in CANCELLED_CODES:
            raise BuildCancelled
        if code:
            raise BuildError(error.strip() or f"command failed with code {code}")
