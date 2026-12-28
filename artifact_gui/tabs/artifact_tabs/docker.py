"""
Docker Artifact Tab - Creation of Docker RDFM artifacts
"""

import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from artifact_gui.container_update import INDEX_APPEND
from artifact_gui.file_dialog import place_dialog
from artifact_gui.tabs.artifact_tabs.container_app import ContainerAppTab, ImageSource
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import STANDARD_PAD
from artifact_gui.utils import FILETYPES_TAR, browse_file, is_duplicate_filepath

# Docker image format expected column count
DOCKER_IMAGE_COLUMN_COUNT = 3


class DockerImageSelectionDialog:
    """Dialog for selecting multiple Docker images."""

    def __init__(self, parent: tk.Widget) -> None:
        """Initialize the Docker image selection dialog.

        Args:
            parent: Parent widget
        """
        self.parent = parent
        self.result: list[str] = []  # List of selected image names
        self.dialog: tk.Toplevel | None = None
        self.treeview: ttk.Treeview | None = None

    def show(self) -> list[str]:
        """Show the dialog and return selected images.

        Returns:
            List of selected Docker image names (e.g., ["nginx:latest", "redis:alpine"])
        """
        # Create dialog window
        self.dialog = tk.Toplevel(self.parent)
        self.dialog.title("Select Docker Images")
        self.dialog.configure(background=AetheroTheme.FRAME_BG)

        # Create main frame
        main_frame = ttk.Frame(self.dialog, padding=STANDARD_PAD)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # Title label
        ttk.Label(
            main_frame,
            text="Select Docker images to add:",
            font=("TkDefaultFont", 10, "bold"),
        ).pack(pady=(0, STANDARD_PAD))

        # Create treeview with columns
        tree_frame = ttk.Frame(main_frame)
        tree_frame.pack(fill=tk.BOTH, expand=True, pady=(0, STANDARD_PAD))

        self.treeview = ttk.Treeview(
            tree_frame,
            columns=("image", "created", "size"),
            show="headings",
            selectmode="extended",
            height=12,
        )

        # Define column headings
        self.treeview.heading("image", text="Image Name:Tag")
        self.treeview.heading("created", text="Created")
        self.treeview.heading("size", text="Size")

        # Define column widths
        self.treeview.column("image", width=300)
        self.treeview.column("created", width=200)
        self.treeview.column("size", width=100)

        # Add scrollbars
        y_scrollbar = ttk.Scrollbar(
            tree_frame, orient=tk.VERTICAL, command=self.treeview.yview
        )
        y_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.treeview.config(yscrollcommand=y_scrollbar.set)

        self.treeview.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Status label
        self.status_label = ttk.Label(main_frame, text="Loading Docker images...")
        self.status_label.pack(pady=(0, STANDARD_PAD))

        # Buttons frame
        button_frame = ttk.Frame(main_frame)
        button_frame.pack(side=tk.BOTTOM, pady=(STANDARD_PAD, 0))

        ttk.Button(
            button_frame,
            text="OK",
            command=self._on_ok,
            style="Add.TButton",
            width=10,
        ).pack(side=tk.LEFT, padx=(0, STANDARD_PAD))
        ttk.Button(button_frame, text="Cancel", command=self._on_cancel, width=10).pack(
            side=tk.LEFT
        )

        # Start loading images
        self._load_images()

        # Size, center and show the dialog
        place_dialog(self.dialog, self.parent)

        # Wait for dialog to close
        self.dialog.wait_window()

        return self.result

    def _load_images(self) -> None:
        """Load Docker images in a background thread."""

        def fetch_images() -> None:
            error_message = None
            images: list[dict[str, str]] = []

            try:
                # Run docker images command with detailed format
                result = subprocess.run(
                    [
                        "docker",
                        "images",
                        "--format",
                        "{{.Repository}}:{{.Tag}}\t{{.CreatedAt}}\t{{.Size}}",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )

                # Parse output if successful
                if result.returncode == 0:
                    images = self._parse_docker_images(result.stdout)
                    if not images:
                        error_message = "Failed to list Docker images"

            except FileNotFoundError:
                error_message = "Docker command not found"
            except subprocess.TimeoutExpired:
                error_message = "Docker command timed out"
            except Exception:
                error_message = "Error loading Docker images"

            self._load_queue.put((images, error_message))

        def poll_queue() -> None:
            try:
                images, error_message = self._load_queue.get_nowait()
            except queue.Empty:
                if self.dialog:
                    self.dialog.after(100, poll_queue)
                return
            self._update_dialog_ui(images, error_message)

        # Thread-safe handoff from worker -> main thread.
        self._load_queue: queue.Queue[
            tuple[list[dict[str, str]], str | None]
        ] = queue.Queue()

        # Run the subprocess off the main thread, then poll for its result
        # from the main thread
        threading.Thread(target=fetch_images, daemon=True).start()
        self.dialog.after(100, poll_queue)

    def _parse_docker_images(self, stdout: str) -> list[dict[str, str]]:
        """Parse docker images command output.

        Args:
            stdout: Output from docker images command

        Returns:
            List of image dictionaries with name, created, and size fields
        """
        images = []
        for line in stdout.strip().split("\n"):
            if line and "<none>" not in line:
                parts = line.split("\t")
                if len(parts) >= DOCKER_IMAGE_COLUMN_COUNT:
                    # Remove timezone suffix from timestamp (e.g., "+0000 UTC")
                    created = parts[1]
                    if " +" in created:
                        created = created.split(" +")[0]
                    images.append(
                        {"name": parts[0], "created": created, "size": parts[2]}
                    )
        return images

    def _update_dialog_ui(
        self, images: list[dict[str, str]], error_message: str | None
    ) -> None:
        """Update dialog UI with images or error message.

        Args:
            images: List of Docker images
            error_message: Error message to display, or None if successful
        """
        if not self.dialog:
            return

        # Always invoked on the main thread (via the poll loop), so update
        # widgets directly.
        if error_message:
            self._show_error(error_message)
        elif images:
            self._populate_treeview(images)
        else:
            self._show_error("No Docker images found")

    def _populate_treeview(self, images: list[dict[str, str]]) -> None:
        """Populate treeview with images (called from main thread).

        Args:
            images: List of image dictionaries with name, created, size
        """
        if not self.treeview:
            return

        # Clear existing items
        for item in self.treeview.get_children():
            self.treeview.delete(item)

        # Add images
        for img in images:
            self.treeview.insert(
                "",
                tk.END,
                values=(img["name"], img["created"], img["size"]),
            )

        # Update status
        count = len(images)
        if count == 0:
            self.status_label.config(
                text="No Docker images found", foreground=AetheroTheme.CYAN_ACCENT
            )
        else:
            plural = "s" if count != 1 else ""
            status_text = f"Found {count} Docker image{plural}. Select and click OK."
            self.status_label.config(text=status_text, foreground="")

    def _show_error(self, message: str) -> None:
        """Show error message in status label.

        Args:
            message: Error message to display
        """
        if self.status_label:
            self.status_label.config(text=message, foreground=AetheroTheme.CYAN_ACCENT)

    def _on_ok(self) -> None:
        """Handle OK button click."""
        if self.treeview:
            # Get selected items
            selected_items = self.treeview.selection()
            self.result = [
                self.treeview.item(item)["values"][0] for item in selected_items
            ]

        if self.dialog:
            self.dialog.destroy()

    def _on_cancel(self) -> None:
        """Handle Cancel button click."""
        self.result = []
        if self.dialog:
            self.dialog.destroy()


class DockerCreator(ContainerAppTab):
    """Tab for app updates with complete images"""

    CREATE_TEXT = "Create Docker Artifact"
    DEFAULT_OUTPUT = "docker-artifact.rdfm"

    def setup_images_section(self) -> None:
        self.images: list[ImageSource] = []
        ttk.Label(self.form, text="Docker Images:").grid(
            row=2, column=0, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="nw"
        )
        self.images_listbox = self.create_listbox(row=2, column=1, rowspan=4)
        self.create_image_buttons(
            {
                "Add from Docker": self.add_from_docker,
                "Add from File": self.add_from_file,
                "Remove": self.remove_image,
            }
        )

    def setup_options(self) -> None:
        self.legacy_index_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            self.form,
            text="Old container importer (plain index)",
            variable=self.legacy_index_var,
        ).grid(
            row=6,
            column=4,
            columnspan=2,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="w",
        )

    def selected_images(self) -> list[ImageSource]:
        return self.images

    def uses_legacy_index(self) -> bool:
        return self.legacy_index_var.get()

    def confirm_create(self) -> bool:
        return not self.uses_legacy_index() or self.confirm_action(
            "Old Container Importer",
            f"Only use this for ECMs whose container importer does not support "
            f"{INDEX_APPEND}.\n\nOn an ECM with the current importer, this artifact "
            "stops every other managed app and removes its images.\n\nContinue?",
        )

    # -------------------------------------------------------------- images

    def add_from_docker(self) -> None:
        """Add images from the local Docker"""
        for name in DockerImageSelectionDialog(self.form).show():
            self.add_image(ImageSource(name, from_docker=True))

    def add_from_file(self) -> None:
        """Add an image archive"""
        path = browse_file(title="Select Docker Image Tarball", filetypes=FILETYPES_TAR)
        if path:
            self.add_image(ImageSource(path, from_docker=False))

    def add_image(self, image: ImageSource) -> None:
        """Add an image to the list, unless it is already there"""
        if not is_duplicate_filepath(self.images_listbox, image.name):
            self.images.append(image)
            self.images_listbox.insert(tk.END, image.name)
            self.update_images_warning()

    def remove_image(self) -> None:
        """Remove the selected image"""
        selection = self.images_listbox.curselection()
        if selection:
            self.images_listbox.delete(selection[0])
            del self.images[selection[0]]
            self.update_images_warning()

    # --------------------------------------------------------------- build

    def prepare_images(
        self, images: list[ImageSource], staging: Path
    ) -> list[tuple[str, Path]]:
        return [
            (image.archive_name, self.fetch_image(image, staging)) for image in images
        ]
