"""
Container Removal Artifact Tab - Uninstalls an app from the ECM
"""

import tkinter as tk
from pathlib import Path
from tkinter import ttk

from artifact_gui.container_update import INDEX, build_removal_archive
from artifact_gui.tabs.archive_tab import ArchiveTab
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import DOCKER_CONTAINER_DEST_DIR, STANDARD_PAD
from artifact_gui.update_archive import BuildError, UpdateArchive

HINT_TEXT = (
    "Stops the app and removes its images from the ECM. Docker volumes are kept. "
    f"This removes the entry <app>/{INDEX}, which is how this tool installs apps. "
    "It needs a container importer that supports index-remove."
)


class ContainerRemovalCreator(ArchiveTab):
    """Tab for artifacts that uninstall an app"""

    def setup_ui(self) -> None:
        self.form = ttk.Frame(self.frame)
        self.form.pack(fill=tk.BOTH, expand=True, padx=STANDARD_PAD, pady=STANDARD_PAD)
        self.form.columnconfigure(1, weight=1)
        self.form.columnconfigure(4, weight=1)
        for row in range(3):
            self.form.rowconfigure(row, weight=1)

        self.app_name_var, _ = self.create_labeled_entry(self.form, "App Name:", row=0)
        self.create_artifact_fields(
            self.form, "container-removal-artifact.rdfm", rows=(0, 1, 1)
        )
        ttk.Label(
            self.form,
            text=HINT_TEXT,
            foreground=AetheroTheme.SECONDARY_TEXT,
            wraplength=1100,
        ).grid(
            row=2,
            column=0,
            columnspan=6,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="w",
        )
        ttk.Button(
            self.form,
            text="Create Removal Artifact",
            command=self.create_artifact,
            style="Add.TButton",
        ).grid(row=3, column=1, columnspan=4, padx=STANDARD_PAD, pady=10)

    def create_artifact(self) -> None:
        """Check the form and build the artifact in the background"""
        app_name = self.app_name_var.get().strip()
        details = self.read_artifact_details({"App Name": app_name})
        if not details:
            return
        try:
            archive = build_removal_archive(app_name)
        except BuildError as e:
            self.show_warning("Validation Error", str(e))
            return

        def build(_staging: Path) -> UpdateArchive:
            self.log(f"Removes {app_name}/{INDEX} (other apps stay)\n")
            return archive

        self.start_build(details, DOCKER_CONTAINER_DEST_DIR, build)
