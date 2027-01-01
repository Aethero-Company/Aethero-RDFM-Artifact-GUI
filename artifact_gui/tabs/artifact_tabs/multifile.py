"""
Multifile Artifact Tab - Installs files and directories anywhere in /data
"""

import tkinter as tk
from dataclasses import replace
from functools import partial
from pathlib import Path
from tkinter import ttk

from artifact_gui.multifile_update import (
    ROOT,
    MultifileEntry,
    build_multifile_archive,
    describe_entry,
)
from artifact_gui.tabs.archive_tab import ArchiveTab
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import MULTIFILE_DEST_DIR, STANDARD_PAD
from artifact_gui.update_archive import BuildError, UpdateArchive
from artifact_gui.utils import (
    FILETYPES_ALL,
    bind_combobox_selection_clear,
    browse_directory,
    browse_file,
)

MERGE_TEXT = "Merge (keep other files)"
OVERWRITE_TEXT = "Overwrite (delete everything there first)"


class MultifileCreator(ArchiveTab):
    """Tab for artifacts that install several files and directories"""

    def setup_ui(self) -> None:
        self.entries: list[MultifileEntry] = []
        self.loading = False  # Set while the editor is filled by the program

        self.form = ttk.Frame(self.frame)
        self.form.pack(fill=tk.BOTH, expand=True, padx=STANDARD_PAD, pady=STANDARD_PAD)
        self.form.columnconfigure(1, weight=1)
        self.form.columnconfigure(4, weight=1)
        self.form.rowconfigure(0, weight=1)

        self._setup_table()
        self._setup_editor()
        self.create_artifact_fields(
            self.form, "multifile-artifact.rdfm", rows=(3, 4, 3)
        )
        ttk.Button(
            self.form,
            text="Create Multifile Artifact",
            command=self.create_artifact,
            style="Add.TButton",
        ).grid(row=5, column=1, columnspan=4, padx=STANDARD_PAD, pady=10)
        self._show_selected()

    def _setup_table(self) -> None:
        """Setup the list of files and its buttons"""
        ttk.Label(self.form, text="Files:").grid(
            row=0, column=0, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="nw"
        )
        frame, self.table = self.create_table(
            self.form,
            {
                "source": ("Local File or Directory", 500),
                "destination": ("Destination Directory on ECM", 350),
                "mode": ("Directory Mode", 150),
            },
            6,
        )
        frame.grid(
            row=0,
            column=1,
            columnspan=4,
            padx=STANDARD_PAD,
            pady=STANDARD_PAD,
            sticky="nsew",
        )
        self.table.bind("<<TreeviewSelect>>", lambda _: self._show_selected())

        buttons = ttk.Frame(self.form)
        buttons.grid(row=0, column=5, padx=STANDARD_PAD, pady=STANDARD_PAD, sticky="nw")
        for text, command in (
            ("Add File", self.add_file),
            ("Add Dir", self.add_directory),
            ("Remove", self.remove_entry),
        ):
            ttk.Button(buttons, text=text, command=command).pack(fill=tk.X, pady=2)

    def _setup_editor(self) -> None:
        """Setup the fields that change the selected entry"""
        self.destination_var, self.destination_entry = self.create_labeled_entry(
            self.form, "Destination:", row=1
        )
        self.destination_var.trace_add("write", self._on_edited)

        self.mode_var, self.mode_combo = self.create_labeled_combo(
            self.form,
            "Directory Mode:",
            row=1,
            values=[MERGE_TEXT, OVERWRITE_TEXT],
            start_col=3,
        )
        self.mode_combo.grid(columnspan=2)
        bind_combobox_selection_clear(self.mode_combo)
        self.mode_combo.bind("<<ComboboxSelected>>", self._on_edited, add="+")

        self.effect_label = ttk.Label(self.form, wraplength=1100, justify=tk.LEFT)
        self.effect_label.grid(
            row=2, column=1, columnspan=5, padx=STANDARD_PAD, sticky="w"
        )

    # ------------------------------------------------------------- entries

    def add_file(self) -> None:
        """Add a file to the list"""
        path = browse_file(title="Select File to Add", filetypes=FILETYPES_ALL)
        if path:
            self.add_entry(Path(path))

    def add_directory(self) -> None:
        """Add a directory to the list"""
        path = browse_directory(title="Select Directory to Add")
        if path:
            self.add_entry(Path(path))

    def add_entry(self, source: Path) -> None:
        """Add an entry that starts with the destination of the selected one"""
        index = self._selected_index()
        destination = ROOT if index is None else self.entries[index].destination
        entry = MultifileEntry(source, destination)
        self.entries.append(entry)
        row = self.table.insert("", tk.END, values=self._row_values(entry))
        self.table.selection_set(row)
        self.table.see(row)
        self.destination_entry.focus_set()

    def remove_entry(self) -> None:
        """Remove the selected entry"""
        index = self._selected_index()
        if index is None:
            return
        del self.entries[index]
        self.table.delete(self.table.selection()[0])
        rows = self.table.get_children()
        if rows:
            self.table.selection_set(rows[min(index, len(rows) - 1)])

    def _selected_index(self) -> int | None:
        selection = self.table.selection()
        return self.table.index(selection[0]) if selection else None

    @staticmethod
    def _row_values(entry: MultifileEntry) -> tuple[str, str, str]:
        if not entry.source.is_dir():
            return str(entry.source), entry.destination, ""
        mode = "Overwrite" if entry.overwrite else "Merge"
        return f"{entry.source}/", entry.destination, mode

    def _show_selected(self) -> None:
        """Fill the editor from the selected entry"""
        index = self._selected_index()
        entry = None if index is None else self.entries[index]
        self.loading = True
        self.destination_var.set(entry.destination if entry else "")
        self.mode_var.set(OVERWRITE_TEXT if entry and entry.overwrite else MERGE_TEXT)
        self.loading = False
        self.destination_entry.config(state="normal" if entry else "disabled")
        is_directory = entry is not None and entry.source.is_dir()
        self.mode_combo.config(state="readonly" if is_directory else "disabled")
        self._show_effect()

    def _on_edited(self, *_args: object) -> None:
        """Apply the editor to the selected entry"""
        index = self._selected_index()
        if index is not None and not self.loading:
            self.entries[index] = replace(
                self.entries[index],
                destination=self.destination_var.get(),
                overwrite=self.mode_var.get() == OVERWRITE_TEXT,
            )
            self.table.item(
                self.table.selection()[0], values=self._row_values(self.entries[index])
            )
            self._show_effect()

    def _show_effect(self) -> None:
        """Show what the selected entry does on the ECM"""
        index = self._selected_index()
        color = AetheroTheme.SECONDARY_TEXT
        if index is None:
            text = "Add a file or directory, then set where it goes on the ECM."
        else:
            try:
                text = describe_entry(self.entries[index])
                if self.entries[index].clears_destination:
                    color = AetheroTheme.WARNING
            except BuildError as e:
                text = str(e)
                color = AetheroTheme.BTN_DELETE_TEXT
        self.effect_label.config(text=text, foreground=color)

    # --------------------------------------------------------------- build

    def create_artifact(self) -> None:
        """Check the form and build the artifact in the background"""
        details = self.read_artifact_details({})
        if not details:
            return
        if not self.entries:
            self.show_warning(
                "Validation Error", "Please add at least one file or directory"
            )
            return
        self.start_build(
            details, MULTIFILE_DEST_DIR, partial(self._build_update, self.entries[:])
        )

    def _build_update(
        self, entries: list[MultifileEntry], _staging: Path
    ) -> UpdateArchive:
        """Build the update archive. Runs in the worker thread."""
        notes: list[str] = []
        archive = build_multifile_archive(entries, notes.append)
        for entry in entries:
            self.log(f"{entry.source}: {describe_entry(entry)}\n")
        for note in notes:
            self.log(f"{note}\n")
        return archive
