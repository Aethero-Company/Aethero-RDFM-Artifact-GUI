"""
File Dialog - Themed file and directory pickers

Tk's built-in Unix pickers hardcode a small window and a white file list, and
take other colors from the desktop. These replacements are built only from
themed widgets, so they look the same on every system.
"""

import os
import stat
import tkinter as tk
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import ClassVar, Literal

from PIL import Image, ImageDraw, ImageTk

from artifact_gui.logger import get_logger
from artifact_gui.theme import AetheroTheme
from artifact_gui.ui_constants import (
    DIALOG_MIN_HEIGHT,
    DIALOG_MIN_WIDTH,
    DIALOG_PARENT_RATIO,
    DIALOG_SCREEN_RATIO,
    STANDARD_PAD,
)

logger = get_logger(__name__)

FileTypes = Sequence[tuple[str, str]]
Mode = Literal["open", "save", "directory"]

# Tk scaling factor (pixels per point) of a standard 96 DPI display
STANDARD_SCALING = 96 / 72
SIZE_UNIT = 1024
MATCH_ALL_PATTERNS = {"*", "*.*"}


def display_scale(widget: tk.Misc) -> float:
    """Get the display scale relative to 96 DPI, never less than 1"""
    return max(1.0, float(widget.tk.call("tk", "scaling")) / STANDARD_SCALING)


def place_dialog(
    dialog: tk.Toplevel, parent: tk.Misc, size: tuple[int, int] | None = None
) -> None:
    """Size a dialog relative to its main window, center it and make it modal.

    Args:
        dialog: The dialog to place, with its contents already created
        parent: Any widget in the window that the dialog belongs to
        size: Width and height to use instead of the calculated size
    """
    dialog.withdraw()
    window = parent.winfo_toplevel()
    window.update_idletasks()

    scale = display_scale(dialog)
    screen = (dialog.winfo_screenwidth(), dialog.winfo_screenheight())
    origin = (window.winfo_rootx(), window.winfo_rooty())
    outer = (window.winfo_width(), window.winfo_height())

    final, minimum, position = [], [], []
    for axis, base in enumerate((DIALOG_MIN_WIDTH, DIALOG_MIN_HEIGHT)):
        limit = int(screen[axis] * DIALOG_SCREEN_RATIO)
        smallest = min(int(base * scale), limit)
        wanted = size[axis] if size else int(outer[axis] * DIALOG_PARENT_RATIO)
        length = min(max(wanted, smallest), limit)
        centered = origin[axis] + (outer[axis] - length) // 2
        minimum.append(smallest)
        final.append(length)
        position.append(max(0, min(centered, screen[axis] - length)))

    dialog.minsize(*minimum)
    dialog.geometry(f"{final[0]}x{final[1]}+{position[0]}+{position[1]}")
    dialog.transient(window)
    dialog.deiconify()
    # A grab fails if the window is not on screen yet
    dialog.wait_visibility()
    dialog.grab_set()


@dataclass
class Entry:
    """One row in the file list"""

    name: str
    is_dir: bool
    size: int | None  # None for directories and broken links
    modified: float
    is_broken: bool = False

    @property
    def size_text(self) -> str:
        """Human-readable size column text"""
        if self.is_broken:
            return "broken link"
        if self.size is None:
            return ""
        value = float(self.size)
        for unit in ("B", "KB", "MB", "GB"):
            if value < SIZE_UNIT:
                return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            value /= SIZE_UNIT
        return f"{value:.1f} TB"

    @property
    def modified_text(self) -> str:
        """Human-readable modification time column text"""
        if self.is_broken:
            return ""
        try:
            return datetime.fromtimestamp(self.modified).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, ValueError, OSError):
            return ""


def read_directory(path: Path) -> list[Entry]:
    """List a directory, tolerating entries that cannot be inspected.

    Args:
        path: Directory to list

    Returns:
        One Entry per item in the directory

    Raises:
        OSError: If the directory itself cannot be read
    """
    entries = []
    with os.scandir(path) as items:
        for item in items:
            try:
                info = item.stat()
            except OSError:
                entries.append(Entry(item.name, False, None, 0, is_broken=True))
                continue
            is_dir = stat.S_ISDIR(info.st_mode)
            size = None if is_dir else info.st_size
            entries.append(Entry(item.name, is_dir, size, info.st_mtime))
    return entries


class FileDialog:
    """Modal picker for opening a file, saving a file or choosing a directory"""

    # Remembered between dialogs for the rest of the session
    last_directory: ClassVar[Path | None] = None
    last_size: ClassVar[tuple[int, int] | None] = None
    last_show_hidden: ClassVar[bool] = False

    ACCEPT_TEXT: ClassVar[dict[str, str]] = {
        "open": "Open",
        "save": "Save",
        "directory": "Select Folder",
    }
    COLUMNS: ClassVar[dict[str, str]] = {
        "#0": "Name",
        "size": "Size",
        "modified": "Modified",
    }

    def __init__(
        self,
        parent: tk.Misc,
        mode: Mode,
        title: str,
        filetypes: FileTypes = (),
        default_extension: str = "",
    ) -> None:
        """Initialize the dialog without showing it.

        Args:
            parent: Any widget in the window that the dialog belongs to
            mode: What the dialog is choosing
            title: Window title
            filetypes: (description, space-separated patterns) filters
            default_extension: Extension added to saved names that have none
        """
        self.parent = parent
        self.mode = mode
        self.filetypes = list(filetypes)
        self.default_extension = default_extension
        self.result = ""

        self.directory = Path("/")
        self.entries: list[Entry] = []
        self.rows: dict[str, Entry] = {}
        self.sort_column = "#0"
        self.sort_reverse = False

        self.dialog = tk.Toplevel(parent)
        self.dialog.withdraw()
        self.dialog.title(title)
        self.dialog.configure(background=AetheroTheme.FRAME_BG)
        self.dialog.protocol("WM_DELETE_WINDOW", self._close)
        self.dialog.bind("<Escape>", lambda _: self._close())

        self.path_var = tk.StringVar(self.dialog)
        self.name_var = tk.StringVar(self.dialog)
        self.hidden_var = tk.BooleanVar(self.dialog, value=self.last_show_hidden)
        self.folder_var = tk.StringVar(self.dialog)

        self._create_icons()
        self._create_widgets()

    # ------------------------------------------------------------------ UI

    def _create_icons(self) -> None:
        """Draw list icons, avoiding symbols that vary between fonts"""
        size = tkfont.Font(root=self.dialog, font=("TkDefaultFont", 10)).metrics(
            "linespace"
        )
        unit = size / 16

        def draw(*shapes: tuple[tuple[float, ...], str]) -> ImageTk.PhotoImage:
            image = Image.new("RGBA", (size, size))
            canvas = ImageDraw.Draw(image)
            for box, color in shapes:
                canvas.rectangle([round(edge * unit) for edge in box], fill=color)
            return ImageTk.PhotoImage(image, master=self.dialog)

        self.folder_icon = draw(
            ((1, 3, 7, 6), AetheroTheme.TEAL),
            ((1, 5, 14, 13), AetheroTheme.CYAN_ACCENT),
        )
        self.file_icon = draw(
            ((3, 1, 12, 14), AetheroTheme.SECONDARY_TEXT),
            ((5, 5, 10, 5.5), AetheroTheme.MID_GRAY),
            ((5, 8, 10, 8.5), AetheroTheme.MID_GRAY),
        )

    def _create_widgets(self) -> None:
        """Create the dialog contents"""
        main = ttk.Frame(self.dialog, padding=STANDARD_PAD * 2)
        main.pack(fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        self._create_path_bar(main).grid(row=0, sticky="ew")
        self._create_list(main).grid(row=1, sticky="nsew", pady=STANDARD_PAD * 2)
        self.folder_row = self._create_folder_row(main)
        self.folder_row.grid(row=2, sticky="ew", pady=(0, STANDARD_PAD * 2))
        self.folder_row.grid_remove()
        self._create_name_row(main).grid(row=3, sticky="ew")
        self._create_button_row(main).grid(
            row=4, sticky="ew", pady=(STANDARD_PAD * 2, 0)
        )

    def _create_path_bar(self, parent: ttk.Frame) -> ttk.Frame:
        """Create the current folder entry and navigation buttons"""
        bar = ttk.Frame(parent)
        bar.columnconfigure(2, weight=1)
        ttk.Button(bar, text="Up", width=6, command=self._go_up).grid(row=0, column=0)
        ttk.Button(
            bar, text="Home", width=6, command=lambda: self._navigate(Path.home())
        ).grid(row=0, column=1, padx=STANDARD_PAD)
        path_entry = ttk.Entry(bar, textvariable=self.path_var)
        path_entry.grid(row=0, column=2, sticky="ew")
        path_entry.bind("<Return>", self._on_path_entered)
        return bar

    def _create_list(self, parent: ttk.Frame) -> ttk.Frame:
        """Create the file list"""
        frame = ttk.Frame(parent)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        self.tree = ttk.Treeview(
            frame, columns=("size", "modified"), selectmode="browse"
        )
        scale = display_scale(self.dialog)
        self.tree.column("#0", width=int(400 * scale), stretch=True)
        self.tree.column("size", width=int(100 * scale), stretch=False, anchor="e")
        self.tree.column("modified", width=int(160 * scale), stretch=False)
        for column in self.COLUMNS:
            self.tree.heading(
                column,
                anchor="e" if column == "size" else "w",
                command=lambda c=column: self._sort_by(c),
            )
        self.tree.grid(row=0, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Return>", lambda _: self._activate_selected())
        self.tree.bind("<BackSpace>", lambda _: self._go_up())
        self.tree.bind("<Down>", self._on_down)
        return frame

    def _create_folder_row(self, parent: ttk.Frame) -> ttk.Frame:
        """Create the initially hidden row for naming a new folder"""
        row = ttk.Frame(parent)
        row.columnconfigure(1, weight=1)
        ttk.Label(row, text="New folder:").grid(row=0, column=0)
        self.folder_entry = ttk.Entry(row, textvariable=self.folder_var)
        self.folder_entry.grid(row=0, column=1, sticky="ew", padx=STANDARD_PAD)
        self.folder_entry.bind("<Return>", lambda _: self._create_folder())
        self.folder_entry.bind("<Escape>", self._hide_folder_row)
        ttk.Button(row, text="Create", command=self._create_folder).grid(
            row=0, column=2
        )
        return row

    def _create_name_row(self, parent: ttk.Frame) -> ttk.Frame:
        """Create the name entry and file type filter"""
        row = ttk.Frame(parent)
        row.columnconfigure(1, weight=1)
        label = "Folder:" if self.mode == "directory" else "File name:"
        ttk.Label(row, text=label).grid(row=0, column=0)
        self.name_entry = ttk.Entry(row, textvariable=self.name_var)
        self.name_entry.grid(row=0, column=1, sticky="ew", padx=(STANDARD_PAD, 0))
        self.name_entry.bind("<Return>", lambda _: self._accept_name())
        self.name_entry.bind("<FocusIn>", self._on_name_focus)

        self.filter_combo: ttk.Combobox | None = None
        if self.filetypes and self.mode != "directory":
            labels = [f"{name} ({patterns})" for name, patterns in self.filetypes]
            combo = ttk.Combobox(row, values=labels, state="readonly", width=32)
            combo.current(0)
            combo.grid(row=0, column=2, padx=(STANDARD_PAD, 0))
            combo.bind("<<ComboboxSelected>>", self._on_filter_changed)
            self.filter_combo = combo
        return row

    def _create_button_row(self, parent: ttk.Frame) -> ttk.Frame:
        """Create the options, message area and action buttons"""
        row = ttk.Frame(parent)
        row.columnconfigure(2, weight=1)
        ttk.Checkbutton(
            row,
            text="Show hidden",
            variable=self.hidden_var,
            command=self._populate,
        ).grid(row=0, column=0)
        if self.mode != "open":
            ttk.Button(row, text="New Folder", command=self._show_folder_row).grid(
                row=0, column=1, padx=(STANDARD_PAD * 2, 0)
            )
        self.message = ttk.Label(row)
        self.message.grid(row=0, column=2, sticky="ew", padx=STANDARD_PAD * 2)
        ttk.Button(row, text="Cancel", command=self._close).grid(row=0, column=3)
        self.accept_button = ttk.Button(
            row,
            text=self.ACCEPT_TEXT[self.mode],
            style="Add.TButton",
            command=self._on_accept_clicked,
        )
        self.accept_button.grid(row=0, column=4, padx=(STANDARD_PAD, 0))
        return row

    # ---------------------------------------------------------- navigation

    def _open_initial_directory(self) -> None:
        """Open the last used directory, or the nearest usable alternative"""
        candidates = [self.last_directory] if self.last_directory else []
        try:
            candidates.append(Path.cwd())
        except OSError:
            logger.warning("Current directory no longer exists")
        candidates += [Path.home(), Path("/")]
        for candidate in candidates:
            if self._navigate(candidate):
                return

    def _navigate(self, path: Path) -> bool:
        """Show a directory, or stay in place with a message if it is unreadable"""
        # Normalize ".." without resolving symlinks, so paths stay as the user sees
        path = Path(os.path.abspath(path))  # noqa: PTH100
        try:
            entries = read_directory(path)
        except OSError as e:
            self.path_var.set(str(self.directory))
            self._show_error(f"Cannot open {path}: {e.strerror}")
            return False

        self.directory = path
        self.entries = entries
        self.path_var.set(str(path))
        if self.mode == "open":
            self.name_var.set("")
        elif self.mode == "directory":
            self.name_var.set(str(path))
        self._populate()
        return True

    def _go_up(self) -> None:
        self._navigate(self.directory.parent)

    def _on_path_entered(self, _event: tk.Event) -> None:
        typed = self.path_var.get().strip()
        if typed:
            self._navigate(self._to_path(typed))

    def _to_path(self, typed: str) -> Path:
        """Convert typed text to a path relative to the current directory"""
        try:
            path = Path(typed).expanduser()
        except RuntimeError:  # Unknown user in "~name"
            path = Path(typed)
        return Path(os.path.abspath(self.directory / path))  # noqa: PTH100

    # ----------------------------------------------------------- file list

    def _is_visible(self, entry: Entry) -> bool:
        """Check an entry against the hidden, mode and file type filters"""
        if entry.name.startswith(".") and not self.hidden_var.get():
            return False
        if entry.is_dir:
            return True
        if self.mode == "directory":
            return False
        if self.filter_combo is None:
            return True
        patterns = self.filetypes[self.filter_combo.current()][1].split()
        return any(
            pattern in MATCH_ALL_PATTERNS or fnmatchcase(entry.name, pattern)
            for pattern in patterns
        )

    def _populate(self) -> None:
        """Fill the list from the current entries, filters and sort order"""
        sort_keys = {
            "#0": lambda e: e.name.casefold(),
            "size": lambda e: e.size or 0,
            "modified": lambda e: e.modified,
        }
        visible = sorted(
            filter(self._is_visible, self.entries),
            key=sort_keys[self.sort_column],
            reverse=self.sort_reverse,
        )
        visible.sort(key=lambda e: not e.is_dir)  # Stable, so folders come first

        for column, text in self.COLUMNS.items():
            arrow = " \N{BLACK DOWN-POINTING TRIANGLE}"
            if not self.sort_reverse:
                arrow = " \N{BLACK UP-POINTING TRIANGLE}"
            self.tree.heading(
                column, text=text + (arrow if column == self.sort_column else "")
            )

        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for entry in visible:
            # Names that are not valid UTF-8 cannot be passed to Tk unchanged
            name = entry.name.encode("utf-8", "replace").decode("utf-8")
            row = self.tree.insert(
                "",
                tk.END,
                text=f" {name}",
                image=self.folder_icon if entry.is_dir else self.file_icon,
                values=(entry.size_text, entry.modified_text),
            )
            self.rows[row] = entry

        self.accept_button.configure(text=self.ACCEPT_TEXT[self.mode])
        kind = "folder" if self.mode == "directory" else "item"
        count = len(visible)
        self._show_info(f"{count} {kind}{'' if count == 1 else 's'}")

    def _sort_by(self, column: str) -> None:
        """Sort by a column, reversing if it is already the sort column"""
        self.sort_reverse = column == self.sort_column and not self.sort_reverse
        self.sort_column = column
        self._populate()

    def _selected(self) -> Entry | None:
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def _on_select(self, _event: tk.Event) -> None:
        """Copy the selection to the name entry and update the button"""
        entry = self._selected()
        opens_folder = False
        if entry is None:
            if self.mode == "directory":
                self.name_var.set(str(self.directory))
        elif self.mode == "directory":
            self.name_var.set(str(self.directory / entry.name))
        elif entry.is_dir:
            opens_folder = True
            if self.mode == "open":
                self.name_var.set("")
        else:
            self.name_var.set(entry.name)
        self.accept_button.configure(
            text="Open Folder" if opens_folder else self.ACCEPT_TEXT[self.mode]
        )

    def _on_name_focus(self, _event: tk.Event) -> None:
        """Drop a folder selection so that the button applies to the typed name"""
        entry = self._selected()
        if entry and entry.is_dir and self.mode != "directory":
            self.tree.selection_set(())

    def _on_double_click(self, event: tk.Event) -> None:
        # Ignore double-clicks on the headings and empty space
        if self.tree.identify_region(event.x, event.y) in ("tree", "cell"):
            self._activate_selected()

    def _on_down(self, _event: tk.Event) -> str | None:
        """Select the first row when nothing is selected yet"""
        rows = self.tree.get_children()
        if self.tree.selection() or not rows:
            return None
        self.tree.focus(rows[0])
        self.tree.selection_set(rows[0])
        return "break"

    def _on_filter_changed(self, _event: tk.Event) -> None:
        self.filter_combo.selection_clear()
        self._populate()

    # -------------------------------------------------------- new folders

    def _show_folder_row(self) -> None:
        self.folder_var.set("")
        self.folder_row.grid()
        self.folder_entry.focus_set()

    def _hide_folder_row(self, _event: tk.Event | None = None) -> str:
        self.folder_row.grid_remove()
        self.tree.focus_set()
        return "break"  # Keep Escape from also closing the dialog

    def _create_folder(self) -> None:
        """Create the named folder and open it"""
        name = self.folder_var.get().strip()
        if not name:
            return
        path = self._to_path(name)
        try:
            path.mkdir()
        except OSError as e:
            self._show_error(f"Cannot create {path.name}: {e.strerror}")
            return
        self._hide_folder_row()
        self._navigate(path)

    # -------------------------------------------------- accept and close

    def _activate_selected(self) -> None:
        """Open the selected folder or accept the selected file"""
        entry = self._selected()
        if entry is None:
            return
        if entry.is_dir:
            self._navigate(self.directory / entry.name)
        else:
            self._accept_name()

    def _on_accept_clicked(self) -> None:
        entry = self._selected()
        if entry and entry.is_dir and self.mode != "directory":
            self._activate_selected()
        else:
            self._accept_name()

    def _accept_name(self) -> None:
        """Validate the name entry and close the dialog with the result"""
        typed = self.name_var.get().strip()
        if not typed:
            self._show_error("Select a file or enter a name")
            return
        path = self._to_path(typed)

        if self.mode == "directory":
            if path.is_dir():
                self._finish(path)
            else:
                self._show_error("That folder does not exist")
        elif path.is_dir():
            self._navigate(path)
        elif self.mode == "open":
            if path.exists():
                self._finish(path)
            else:
                self._show_error("That file does not exist")
        else:
            self._accept_save(path)

    def _accept_save(self, path: Path) -> None:
        """Validate a save path, confirming before replacing a file"""
        if self.default_extension and not path.suffix:
            extension = self.default_extension.lstrip(".")
            path = path.with_name(f"{path.name}.{extension}")
        if not path.parent.is_dir():
            self._show_error("The destination folder does not exist")
            return
        if path.exists() and not messagebox.askyesno(
            "Replace File",
            f"{path.name} already exists.\nDo you want to replace it?",
            icon="warning",
            parent=self.dialog,
        ):
            return
        self._finish(path)

    def _finish(self, path: Path) -> None:
        self.result = str(path)
        FileDialog.last_directory = self.directory
        self._close()

    def _close(self) -> None:
        """Remember the dialog's state and close it"""
        FileDialog.last_size = (self.dialog.winfo_width(), self.dialog.winfo_height())
        FileDialog.last_show_hidden = self.hidden_var.get()
        self.dialog.destroy()

    def _show_info(self, text: str) -> None:
        self.message.configure(text=text, foreground=AetheroTheme.SECONDARY_TEXT)

    def _show_error(self, text: str) -> None:
        self.message.configure(text=text, foreground=AetheroTheme.BTN_DELETE_TEXT)

    def show(self) -> str:
        """Show the dialog and wait for it to close.

        Returns:
            The chosen absolute path, or an empty string if cancelled
        """
        previous_focus = self.parent.focus_get()
        self._open_initial_directory()
        place_dialog(self.dialog, self.parent, self.last_size)
        (self.name_entry if self.mode == "save" else self.tree).focus_set()
        self.dialog.wait_window()
        if previous_focus is not None and previous_focus.winfo_exists():
            previous_focus.focus_set()
        return self.result


def _main_window() -> tk.Misc:
    return tk._get_default_root("open a file dialog")


def ask_open_filename(title: str, filetypes: FileTypes) -> str:
    """Ask for an existing file. Returns an empty string if cancelled."""
    return FileDialog(_main_window(), "open", title, filetypes).show()


def ask_save_filename(
    title: str, filetypes: FileTypes, default_extension: str = ""
) -> str:
    """Ask for a file to write. Returns an empty string if cancelled."""
    return FileDialog(
        _main_window(), "save", title, filetypes, default_extension
    ).show()


def ask_directory(title: str) -> str:
    """Ask for an existing directory. Returns an empty string if cancelled."""
    return FileDialog(_main_window(), "directory", title).show()
