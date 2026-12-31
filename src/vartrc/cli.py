"""
Interactive terminal viewer for the latest PyVarTracker state.
"""

import argparse
import json
import math
import os
import select
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Sequence

from .storage import Source, Variable, open_reader


_ESCAPE_KEYS = {
    "\x1b[A": "up",
    "\x1b[B": "down",
    "\x1b[C": "right",
    "\x1b[D": "left",
    "\x1bOA": "up",
    "\x1bOB": "down",
    "\x1bOC": "right",
    "\x1bOD": "left",
}


def _clip(value: str, width: int) -> str:
    """
    Keep one display value within the available terminal width.

    Args:
        value: Text to display.
        width: Maximum number of characters.

    Returns:
        The original text or a shortened form ending in an ellipsis.
    """
    value = value.replace("\r", " ").replace("\n", " ")
    if width <= 0:
        return ""
    if len(value) <= width:
        return value
    if width == 1:
        return "…"
    return value[: width - 1] + "…"


def _timestamp(value: int) -> str:
    """
    Format a Unix nanosecond timestamp for the local terminal.

    Args:
        value: Unix timestamp in nanoseconds.

    Returns:
        A local date and time string, or a diagnostic placeholder for an invalid timestamp.
    """
    try:
        return datetime.fromtimestamp(value / 1_000_000_000).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "invalid time"


def _scalar_text(kind: str, value: Any) -> str:
    """
    Format one encoded scalar node without changing its stored representation.

    Args:
        kind: Snapshot kind from the codec document.
        value: Encoded node value.

    Returns:
        A compact terminal representation.
    """
    if kind == "str":
        return json.dumps(value, ensure_ascii=False)
    if kind == "bytes":
        return "b" + repr(value)
    if kind in ("NoneType", "bool"):
        return repr(value)
    if kind in ("int", "float"):
        return str(value)
    return "<{}: {}>".format(kind, value)


def _node_text(node: Any, limit: int = 240) -> str:
    """
    Render one encoded snapshot node as a compact human-readable value.

    Args:
        node: Decoded node mapping from the version 1 snapshot document.
        limit: Maximum output length for this node.

    Returns:
        A bounded display string that preserves the node kind and truncation marker.
    """
    if not isinstance(node, dict) or "kind" not in node:
        return _clip(repr(node), limit)
    kind = node["kind"]
    value = node.get("value")
    if kind == "dict" and isinstance(value, list):
        rendered = "{" + ", ".join(
            "{}: {}".format(_node_text(pair[0]), _node_text(pair[1]))
            for pair in value
            if isinstance(pair, list) and len(pair) == 2
        ) + "}"
    elif kind in ("list", "tuple", "set", "frozenset") and isinstance(value, list):
        rendered = "{}[{}]".format(kind, ", ".join(_node_text(item) for item in value))
    elif isinstance(value, (dict, list)):
        rendered = "<{}>".format(kind)
    else:
        rendered = _scalar_text(kind, value)
    if node.get("truncation"):
        rendered += " <{}>".format(node["truncation"])
    return _clip(rendered, limit)


def _variable_text(variable: Variable) -> str:
    """
    Decode a stored variable and return its one-line value summary.

    Args:
        variable: Variable row including its encoded payload.

    Returns:
        A compact value summary, or an error marker when the payload is malformed.
    """
    if variable.payload is None:
        return "<value unavailable>"
    try:
        document = json.loads(variable.payload.decode("utf-8"))
        return _node_text(document["root"])
    except (UnicodeDecodeError, ValueError, TypeError, KeyError):
        return "<invalid snapshot>"


class _Terminal:
    """
    Put a supported terminal into raw mode and read one key at a time.
    """

    def __init__(self) -> None:
        self._windows = os.name == "nt"
        self._old_attributes = None
        self._ansi = not self._windows
        self._output_handle = None
        self._output_mode = None
        self._ansi_alternate = False
        self._native_alternate = False
        self._original_output_handle = None
        self._stdout_fd = None
        self._original_stdout_fd = None

    def __enter__(self) -> "_Terminal":
        """
        Configure raw input and hide the cursor for the viewer lifetime.

        Returns:
            This terminal context.

        Raises:
            RuntimeError: Standard input or output is not an interactive terminal.
        """
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise RuntimeError("vartrc requires an interactive terminal")
        if self._windows:
            import msvcrt

            self._msvcrt = msvcrt
            self._ansi = self._enable_virtual_terminal()
        else:
            import termios

            self._termios = termios
            self._old_attributes = termios.tcgetattr(sys.stdin.fileno())
            import tty

            tty.setraw(sys.stdin.fileno())
        if self._ansi:
            sys.stdout.write("\x1b[?1049h")
            self._ansi_alternate = True
        elif self._windows:
            self._enter_windows_alternate()
        if self._ansi:
            sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """
        Restore terminal input and cursor visibility after leaving the viewer.
        """
        if not self._windows and self._old_attributes is not None:
            self._termios.tcsetattr(sys.stdin.fileno(), self._termios.TCSADRAIN, self._old_attributes)
        if self._ansi:
            sys.stdout.write("\x1b[?25h\x1b[0m")
        if self._ansi_alternate:
            sys.stdout.write("\x1b[?1049l")
        sys.stdout.flush()
        if self._native_alternate:
            import ctypes

            sys.stdout.flush()
            os.dup2(self._original_stdout_fd, self._stdout_fd)
            os.close(self._original_stdout_fd)
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleActiveScreenBuffer(self._original_output_handle)
            kernel32.CloseHandle(self._output_handle)
            self._output_handle = self._original_output_handle
        if self._windows and self._output_handle is not None and self._output_mode is not None:
            import ctypes

            ctypes.windll.kernel32.SetConsoleMode(self._output_handle, self._output_mode)

    def clear(self) -> None:
        """
        Clear the current display without appending another screen to the scrollback buffer.

        Windows consoles use the screen-buffer API first. Consoles that do not expose that API
        use the native ``cls`` command as a final fallback.
        """
        if self._windows:
            if self._clear_windows_console():
                return
            os.system("cls")
            return
        sys.stdout.write("\x1b[2J\x1b[H")

    def _enter_windows_alternate(self) -> bool:
        """
        Switch to a native Windows console buffer when ANSI alternate screens are unavailable.

        Returns:
            True when the alternate buffer became active.
        """
        if self._output_handle is None:
            return False
        import ctypes
        from ctypes import wintypes

        class _Coord(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

        class _SmallRect(ctypes.Structure):
            _fields_ = [("Left", wintypes.SHORT), ("Top", wintypes.SHORT),
                        ("Right", wintypes.SHORT), ("Bottom", wintypes.SHORT)]

        class _ScreenBufferInfo(ctypes.Structure):
            _fields_ = [
                ("Size", _Coord),
                ("CursorPosition", _Coord),
                ("Attributes", wintypes.WORD),
                ("Window", _SmallRect),
                ("MaximumWindowSize", _Coord),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.GetConsoleScreenBufferInfo.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_ScreenBufferInfo)
        ]
        kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
        kernel32.CreateConsoleScreenBuffer.argtypes = [
            wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p
        ]
        kernel32.CreateConsoleScreenBuffer.restype = wintypes.HANDLE
        kernel32.SetConsoleActiveScreenBuffer.argtypes = [wintypes.HANDLE]
        kernel32.SetConsoleActiveScreenBuffer.restype = wintypes.BOOL
        kernel32.SetConsoleScreenBufferSize.argtypes = [wintypes.HANDLE, _Coord]
        kernel32.SetConsoleScreenBufferSize.restype = wintypes.BOOL
        kernel32.SetConsoleWindowInfo.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_SmallRect)]
        kernel32.SetConsoleWindowInfo.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        info = _ScreenBufferInfo()
        if not kernel32.GetConsoleScreenBufferInfo(self._output_handle, ctypes.byref(info)):
            return False
        alternate = kernel32.CreateConsoleScreenBuffer(
            0x80000000 | 0x40000000, 1 | 2, None, 1, None
        )
        if not alternate or alternate == ctypes.c_void_p(-1).value:
            return False
        if not kernel32.SetConsoleScreenBufferSize(alternate, info.Size):
            kernel32.CloseHandle(alternate)
            return False
        if not kernel32.SetConsoleWindowInfo(alternate, True, ctypes.byref(info.Window)):
            kernel32.CloseHandle(alternate)
            return False
        if not kernel32.SetConsoleActiveScreenBuffer(alternate):
            kernel32.CloseHandle(alternate)
            return False
        import msvcrt

        stdout_fd = sys.stdout.fileno()
        original_stdout_fd = os.dup(stdout_fd)
        alternate_fd = msvcrt.open_osfhandle(alternate, os.O_WRONLY | os.O_BINARY)
        try:
            os.dup2(alternate_fd, stdout_fd)
        except OSError:
            os.close(original_stdout_fd)
            os.close(alternate_fd)
            kernel32.SetConsoleActiveScreenBuffer(self._output_handle)
            return False
        os.close(alternate_fd)
        self._original_output_handle = self._output_handle
        self._output_handle = alternate
        self._native_alternate = True
        self._stdout_fd = stdout_fd
        self._original_stdout_fd = original_stdout_fd
        return True

    def _clear_windows_console(self) -> bool:
        """
        Clear the Windows console screen buffer and move the cursor to its origin.

        Returns:
            True when the console API completed all clear operations.
        """
        if self._output_handle is None:
            return False
        import ctypes
        from ctypes import wintypes

        class _Coord(ctypes.Structure):
            _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

        class _SmallRect(ctypes.Structure):
            _fields_ = [("Left", wintypes.SHORT), ("Top", wintypes.SHORT),
                        ("Right", wintypes.SHORT), ("Bottom", wintypes.SHORT)]

        class _ScreenBufferInfo(ctypes.Structure):
            _fields_ = [
                ("Size", _Coord),
                ("CursorPosition", _Coord),
                ("Attributes", wintypes.WORD),
                ("Window", _SmallRect),
                ("MaximumWindowSize", _Coord),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.GetConsoleScreenBufferInfo.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_ScreenBufferInfo)
        ]
        kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
        kernel32.FillConsoleOutputCharacterW.argtypes = [
            wintypes.HANDLE, wintypes.WCHAR, wintypes.DWORD, _Coord, ctypes.POINTER(wintypes.DWORD)
        ]
        kernel32.FillConsoleOutputCharacterW.restype = wintypes.BOOL
        kernel32.FillConsoleOutputAttribute.argtypes = [
            wintypes.HANDLE, wintypes.WORD, wintypes.DWORD, _Coord, ctypes.POINTER(wintypes.DWORD)
        ]
        kernel32.FillConsoleOutputAttribute.restype = wintypes.BOOL
        kernel32.SetConsoleCursorPosition.argtypes = [wintypes.HANDLE, _Coord]
        kernel32.SetConsoleCursorPosition.restype = wintypes.BOOL

        info = _ScreenBufferInfo()
        if not kernel32.GetConsoleScreenBufferInfo(self._output_handle, ctypes.byref(info)):
            return False
        cells = info.Size.X * info.Size.Y
        origin = _Coord(0, 0)
        written = wintypes.DWORD()
        if not kernel32.FillConsoleOutputCharacterW(
            self._output_handle, " ", cells, origin, ctypes.byref(written)
        ):
            return False
        if not kernel32.FillConsoleOutputAttribute(
            self._output_handle, info.Attributes, cells, origin, ctypes.byref(written)
        ):
            return False
        return bool(kernel32.SetConsoleCursorPosition(self._output_handle, origin))

    def _enable_virtual_terminal(self) -> bool:
        """
        Enable ANSI output when the Windows console exposes the required mode.

        Returns:
            True when virtual terminal output is enabled and can be restored on exit.
        """
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.restype = wintypes.HANDLE
        kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_uint32)]
        kernel32.GetConsoleMode.restype = wintypes.BOOL
        kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.c_uint32]
        kernel32.SetConsoleMode.restype = wintypes.BOOL
        handle = kernel32.GetStdHandle(-11)
        self._output_handle = handle
        mode = ctypes.c_uint32()
        if not handle or not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if not kernel32.SetConsoleMode(handle, mode.value | 0x0004):
            return False
        self._output_mode = mode.value
        return True

    def read_key(self, timeout: Optional[float]) -> Optional[str]:
        """
        Read one normalized key, optionally waiting for a bounded interval.

        Args:
            timeout: Maximum wait in seconds, or None to wait indefinitely.

        Returns:
            A normalized key name, a printable character, or None after a timeout.
        """
        if self._windows:
            return self._read_windows(timeout)
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        if not ready:
            return None
        first = sys.stdin.read(1)
        if first == "\x03":
            return "quit"
        if first != "\x1b":
            return first
        sequence = first
        deadline = time.monotonic() + 0.05
        while len(sequence) < 3 and time.monotonic() < deadline:
            remaining = max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select([sys.stdin], [], [], remaining)
            if not ready:
                break
            sequence += sys.stdin.read(1)
        return _ESCAPE_KEYS.get(sequence, "escape")

    def _read_windows(self, timeout: Optional[float]) -> Optional[str]:
        """
        Read a key using the Windows console API.

        Args:
            timeout: Maximum wait in seconds, or None to wait indefinitely.

        Returns:
            A normalized key name, a printable character, or None after a timeout.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while deadline is None or time.monotonic() < deadline:
            if self._msvcrt.kbhit():
                key = self._msvcrt.getwch()
                if key in ("\x00", "\xe0"):
                    extended = self._msvcrt.getwch()
                    return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(extended, "")
                if key == "\x03":
                    return "quit"
                return key
            time.sleep(0.01)
        return None


class Viewer:
    """
    Run the source, category, variable and value views over the read-only storage API.

    Attributes:
        workspace: Workspace directory passed to the reader.
        refresh_interval: Automatic refresh interval in seconds, or zero when disabled.
    """

    def __init__(self, workspace=None, refresh_interval: float = 0.0) -> None:
        """
        Create a viewer that reads one workspace at a time.

        Args:
            workspace: Existing workspace directory, or None for the user default.
            refresh_interval: Initial automatic refresh interval in seconds.

        Raises:
            ValueError: The refresh interval is negative or not finite.
        """
        if not math.isfinite(refresh_interval) or refresh_interval < 0:
            raise ValueError("refresh_interval must be nonnegative")
        self.workspace = workspace
        self.refresh_interval = refresh_interval
        self.screen = "sources"
        self.source_name = None
        self.category_name = None
        self.selected = 0
        self.sources: List[Source] = []
        self.categories: List[str] = []
        self.variables: List[Variable] = []
        self.error = None
        self.auto_refresh = refresh_interval > 0
        self._terminal = None

    def run(self) -> None:
        """
        Enter the interactive viewer until the user selects quit.

        Raises:
            RuntimeError: The process does not have an interactive terminal.
        """
        with _Terminal() as terminal:
            self._terminal = terminal
            self.refresh()
            while True:
                self._draw()
                timeout = self.refresh_interval if self.auto_refresh else None
                key = terminal.read_key(timeout)
                if key is None:
                    self.refresh()
                    continue
                if key in ("q", "quit"):
                    return
                if key in ("r", "R"):
                    self.refresh()
                    continue
                if key == " ":
                    self.auto_refresh = not self.auto_refresh
                    continue
                if key in ("up", "k"):
                    self.selected = max(0, self.selected - 1)
                elif key in ("down", "j"):
                    self.selected = min(len(self._items()) - 1, self.selected + 1) if self._items() else 0
                elif key in ("left", "b", "escape"):
                    self._back()
                elif key in ("right", "enter", "\r", "\n"):
                    self._open()

    def refresh(self) -> None:
        """
        Read one consistent view and retain the current navigation location when possible.
        """
        self.error = None
        try:
            with open_reader(self.workspace) as reader:
                if self.screen == "sources":
                    self.sources = reader.sources()
                elif self.screen == "categories":
                    self.categories = reader.categories(self.source_name)
                elif self.screen == "variables":
                    self.variables = reader.variables(self.source_name, self.category_name, include_values=True)
                else:
                    self.variables = reader.variables(self.source_name, self.category_name, include_values=True)
        except (OSError, sqlite3.Error, ValueError) as error:
            self.error = str(error)
            return
        items = self._items()
        if items:
            self.selected = min(self.selected, len(items) - 1)
        else:
            self.selected = 0

    def _items(self) -> Sequence[Any]:
        """
        Return the selectable rows for the current screen.
        """
        if self.screen == "sources":
            return self.sources
        if self.screen == "categories":
            return self.categories
        return self.variables

    def _open(self) -> None:
        """
        Open the currently selected source, category or variable.
        """
        items = self._items()
        if not items:
            return
        item = items[min(self.selected, len(items) - 1)]
        self.selected = 0
        if self.screen == "sources":
            self.source_name = item.name
            self.screen = "categories"
        elif self.screen == "categories":
            self.category_name = item
            self.screen = "variables"
        else:
            self.selected = items.index(item)
            self.screen = "detail"
        self.refresh()

    def _back(self) -> None:
        """
        Move one level toward the source list.
        """
        if self.screen == "detail":
            self.screen = "variables"
        elif self.screen == "variables":
            self.screen = "categories"
        elif self.screen == "categories":
            self.screen = "sources"
        else:
            return
        self.selected = 0
        self.refresh()

    def _draw(self) -> None:
        """
        Render the current view and navigation help to the terminal.
        """
        width, height = shutil.get_terminal_size((100, 30))
        lines = ["PyVarTracker", "", self._title()]
        if self.error:
            lines.extend(["", "Error: " + self.error, "Press r to retry."])
        elif self.screen == "sources":
            lines.extend(self._rows([item.name for item in self.sources], width))
        elif self.screen == "categories":
            lines.extend(self._rows(self.categories, width))
        elif self.screen == "variables":
            values = ["{}  {}".format(item.name, _variable_text(item)) for item in self.variables]
            lines.extend(self._rows(values, width))
        else:
            lines.extend(self._detail_lines(width))
        lines.extend(["", self._help()])
        if self._terminal is not None:
            self._terminal.clear()
        else:
            sys.stdout.write("\x1b[2J\x1b[H")
        output = "\n".join(lines[: max(1, height - 1)])
        sys.stdout.write(output)
        sys.stdout.flush()

    def _title(self) -> str:
        """
        Build the current view title.
        """
        if self.screen == "sources":
            return "Sources"
        if self.screen == "categories":
            return "Source: {}\n\nCategories".format(self.source_name)
        if self.screen == "variables":
            return "{} / {}\n\nVariables".format(self.source_name, self.category_name)
        if not self.variables:
            return "{} / {}\n\nVariable removed".format(self.source_name, self.category_name)
        return "{} / {} / {}".format(self.source_name, self.category_name, self.variables[self.selected].name)

    def _rows(self, rows: Sequence[str], width: int) -> List[str]:
        """
        Render selectable rows with a cursor marker.
        """
        if not rows:
            return ["", "  (none)"]
        return [
            "{} {}".format(">" if index == self.selected else " ", _clip(row, width - 2))
            for index, row in enumerate(rows)
        ]

    def _detail_lines(self, width: int) -> List[str]:
        """
        Render metadata and the selected variable value.
        """
        if not self.variables:
            return ["", "  (variable removed)"]
        variable = self.variables[min(self.selected, len(self.variables) - 1)]
        lines = [
            "",
            "Type: {}".format(variable.kind),
            "Captured: {}".format(_timestamp(variable.captured_ns)),
        ]
        if variable.size is not None:
            lines.append("Original size: {}".format(variable.size))
        if variable.truncation:
            lines.append("Truncation: {}".format(variable.truncation))
        lines.extend(["", _clip(_variable_text(variable), width)])
        return lines

    def _help(self) -> str:
        """
        Build key help for the current view.
        """
        if self.screen == "detail":
            return "↑/↓ Select   b Back   r Refresh   q Quit"
        return "↑/↓ Select   Enter Open   b Back   r Refresh   Space Auto-refresh   q Quit"


def _parser() -> argparse.ArgumentParser:
    """
    Build the command-line parser for the interactive viewer.
    """
    parser = argparse.ArgumentParser(description="View the latest PyVarTracker state in a terminal.")
    parser.add_argument("--workspace", type=Path, help="Existing workspace directory to inspect.")
    parser.add_argument(
        "--refresh", type=float, default=0.0, metavar="SECONDS", help="Start with automatic refresh enabled."
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """
    Run the interactive viewer command.

    Args:
        argv: Command-line arguments without the executable name, or None for sys.argv.

    Returns:
        Process exit status. Zero means the viewer exited normally.
    """
    args = _parser().parse_args(argv)
    try:
        Viewer(args.workspace, args.refresh).run()
    except (RuntimeError, ValueError) as error:
        print("vartrc: {}".format(error), file=sys.stderr)
        return 2
    return 0

