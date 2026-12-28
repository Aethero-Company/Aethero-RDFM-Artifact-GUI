"""
Artifact Tab - RDFM artifact creation and inspection interface
"""

import threading
import tkinter as tk
from tkinter import messagebox, ttk

from artifact_gui.tabs.artifact_tabs import (
    ContainerDeltaCreator,
    ContainerRemovalCreator,
    DeltaRootfsCreator,
    DockerCreator,
    MultifileCreator,
    SingleFileCreator,
    ZephyrCreator,
)
from artifact_gui.tabs.base_tab import BaseTab
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import (
    STANDARD_PAD,
)
from artifact_gui.utils import (
    FILETYPES_RDFM,
    pprint_rdfm_contents,
    resolve_path_str,
)


class ArtifactTab(BaseTab):
    """Tab for creating and reading RDFM artifacts"""

    def setup_ui(self) -> None:
        """Setup the artifact tab UI with sub-tabs for different artifact creators"""
        # Main container frame
        main_frame = ttk.Frame(self.frame)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=STANDARD_PAD, pady=STANDARD_PAD)

        # Read Artifact section at the top (full width)
        read_frame = ttk.LabelFrame(main_frame, text="Read Artifact")
        read_frame.pack(fill=tk.X, padx=STANDARD_PAD, pady=STANDARD_PAD)

        self.read_path_var, _, _ = self.create_labeled_entry_with_browse(
            read_frame,
            "Artifact File:",
            row=0,
            browse_title="Select Artifact File",
            browse_type="file",
            filetypes=FILETYPES_RDFM,
        )
        ttk.Button(read_frame, text="Read", command=self.read_artifact).grid(
            row=0, column=3, padx=STANDARD_PAD, pady=STANDARD_PAD
        )
        ttk.Button(
            read_frame,
            text="Check Contents",
            command=self.check_rdfm_contents,
        ).grid(row=0, column=4, padx=STANDARD_PAD, pady=STANDARD_PAD)

        # Make the entry field expand
        read_frame.columnconfigure(1, weight=1)

        # Create notebook for artifact creation tabs
        self.creator_notebook = ttk.Notebook(main_frame)
        self.creator_notebook.pack(
            fill=tk.BOTH, expand=True, padx=STANDARD_PAD, pady=STANDARD_PAD
        )

        # Create tabs for different artifact types
        self.setup_single_file_tab()
        self.setup_delta_tab()
        self.setup_docker_tab()
        self.setup_container_delta_tab()
        self.setup_container_removal_tab()
        self.setup_multifile_tab()
        self.setup_zephyr_tab()

        # Output area at the bottom (40% of available space)
        output_frame = ttk.LabelFrame(main_frame, text="Output")
        output_frame.pack(
            fill=tk.BOTH, expand=False, padx=STANDARD_PAD, pady=STANDARD_PAD
        )

        self.output = tk.Text(output_frame, wrap=tk.WORD, height=18)
        self.output.pack(
            fill=tk.BOTH,
            expand=True,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            side=tk.LEFT,
        )

        scrollbar = ttk.Scrollbar(
            output_frame, orient=tk.VERTICAL, command=self.output.yview
        )
        scrollbar.pack(fill=tk.Y, side=tk.RIGHT)
        self.output.config(yscrollcommand=scrollbar.set)

        # Apply theme styling to output text widget
        AetheroTheme.configure_text_widget(self.output)

    def setup_single_file_tab(self) -> None:
        """Setup the Single-File artifact tab"""
        self.single_file_creator = SingleFileCreator(
            self.creator_notebook, self.cli_executor
        )
        self.creator_notebook.add(
            self.single_file_creator.frame, text="Single-File Artifact"
        )

    def setup_delta_tab(self) -> None:
        """Setup the Delta Rootfs artifact tab"""
        self.delta_creator = DeltaRootfsCreator(
            self.creator_notebook, self.cli_executor
        )
        self.creator_notebook.add(
            self.delta_creator.frame, text="Delta Rootfs Artifact"
        )

    def setup_docker_tab(self) -> None:
        """Setup the Docker Container artifact tab"""
        self.docker_creator = DockerCreator(self.creator_notebook, self.cli_executor)
        self.creator_notebook.add(
            self.docker_creator.frame, text="Docker Container Artifact"
        )

    def setup_container_delta_tab(self) -> None:
        """Setup the Container Delta artifact tab"""
        self.container_delta_creator = ContainerDeltaCreator(
            self.creator_notebook, self.cli_executor
        )
        self.creator_notebook.add(
            self.container_delta_creator.frame, text="Container Delta Artifact"
        )

    def setup_container_removal_tab(self) -> None:
        """Setup the Container Removal artifact tab"""
        self.container_removal_creator = ContainerRemovalCreator(
            self.creator_notebook, self.cli_executor
        )
        self.creator_notebook.add(
            self.container_removal_creator.frame, text="Container Removal Artifact"
        )

    def setup_multifile_tab(self) -> None:
        """Setup the Multifile artifact tab"""
        self.multifile_creator = MultifileCreator(
            self.creator_notebook, self.cli_executor
        )
        self.creator_notebook.add(
            self.multifile_creator.frame, text="Multifile Artifact"
        )

    def setup_zephyr_tab(self) -> None:
        """Setup the Zephyr MCUBoot artifact tab"""
        self.zephyr_creator = ZephyrCreator(self.creator_notebook, self.cli_executor)
        self.creator_notebook.add(
            self.zephyr_creator.frame, text="Zephyr MCUBoot Artifact"
        )

    def read_artifact(self) -> None:
        """Read and display artifact information"""
        artifact_path_str = self.read_path_var.get().strip()

        if not artifact_path_str:
            messagebox.showwarning(
                "Input Error", "Please select an artifact file to read"
            )
            return

        if not artifact_path_str.endswith(".rdfm"):
            messagebox.showwarning(
                "Input Error", "Please select an RDFM artifact file (*.rdfm)"
            )
            return

        # Handle path - convert to absolute path
        artifact_path = resolve_path_str(artifact_path_str)
        if not artifact_path:
            messagebox.showerror("Error", "Invalid path provided")
            return

        self.cli_executor.run_artifact_command("read", artifact_path)

    def check_rdfm_contents(self) -> None:
        """Display the contents (files) of an RDFM artifact"""
        artifact_path_str = self.read_path_var.get().strip()

        if not artifact_path_str:
            messagebox.showwarning(
                "Input Error", "Please select an artifact file to read"
            )
            return

        if not artifact_path_str.endswith(".rdfm"):
            messagebox.showwarning(
                "Input Error", "Please select an RDFM artifact file (*.rdfm)"
            )
            return

        # Handle path - convert to absolute path
        artifact_path = resolve_path_str(artifact_path_str)
        if not artifact_path:
            messagebox.showerror("Error", "Invalid path provided")
            return

        # Run in background thread to keep UI responsive
        def check_contents_thread() -> None:
            try:
                self.cli_executor.output_queue.put(("clear", None))
                self.cli_executor.output_queue.put(("command_started", None))
                self.cli_executor.output_queue.put(
                    ("status", f"Reading artifact: {artifact_path}")
                )

                # Get contents
                contents = pprint_rdfm_contents(artifact_path)

                if contents:
                    self.cli_executor.output_queue.put(("output", contents))
                    self.cli_executor.output_queue.put(("status", "Done"))
                else:
                    self.cli_executor.output_queue.put(
                        ("output", "Error: Could not read artifact contents\n")
                    )
                    self.cli_executor.output_queue.put(
                        ("status", "Failed to read artifact")
                    )
            except Exception as e:
                self.cli_executor.output_queue.put(
                    ("output", f"Error reading artifact: {e}\n")
                )
                self.cli_executor.output_queue.put(("status", f"Error: {e}"))
            finally:
                self.cli_executor.output_queue.put(("command_finished", None))

        # Start thread
        thread = threading.Thread(target=check_contents_thread, daemon=True)
        thread.start()
