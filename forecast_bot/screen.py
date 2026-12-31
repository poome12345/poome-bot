"""A plain terminal screen: wrapped text, colours where they work, and a last line that counts the seconds.

It has to look right in the classic blue Windows PowerShell window, so it uses ASCII and three block characters.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import sys
import textwrap
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from concurrent.futures import Future

from forecast_bot.logs import scrub

# Bright colours only: on the blue window some of the dark ones can't be seen.
CYAN, WHITE, GREEN, YELLOW, GREY = "96", "97", "92", "93", "37"
# Big figures, five rows each. A digit holds the three dots of a row: 4 is the left one, 2 the middle, 1 the right.
_ROWS = "75557 26227 71747 71717 55711 74717 74757 71111 75757 75717 51245 00001".split()
_FIGURES = dict(zip("0123456789%.", _ROWS, strict=True))
_PLAIN = str.maketrans(
    {**dict.fromkeys("‘’‚′", "'"), **dict.fromkeys("“”„″", '"'), **dict.fromkeys("‐‑‒–—―−•", "-"),
     **dict.fromkeys("\u00ad\u200b\u200c\u200d\u2060\ufeff", ""), "→": "->", "⁄": "/", "≈": "~", "≤": "<=", "≥": ">="}
)  # fmt: skip


def shows_colours(out) -> bool:
    """Whether this terminal can show colours. The classic Windows console has to be switched to them first."""
    if not out.isatty() or os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        console, mode = ctypes.WinDLL("kernel32"), wintypes.DWORD()
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(out.fileno()))
        if not console.GetConsoleMode(handle, ctypes.byref(mode)) or not console.SetConsoleMode(handle, mode.value | 4):
            return False
        atexit.register(console.SetConsoleMode, handle, mode.value)  # leave the window as it was
        return True
    except Exception:
        return False


def fit(sign: str) -> str:
    """One character as every console can show it. A control code becomes a space, so no page can change the window."""
    if not sign.isprintable():
        return " "
    if sign < "\u0500" or sign == "€":  # Latin, Greek and Cyrillic letters
        return sign
    return "" if unicodedata.category(sign) in ("So", "Sk", "Mn") else "?"  # only pictures go without a trace


def count(number: int, thing: str) -> str:
    return f"{number or 'no'} {thing}{'' if number == 1 else 's'}"


def percent(share: float) -> str:
    return f"{100 * share:.1f}".removesuffix(".0") + "%"


def bar(share: float, size: int) -> str:
    full = round(size * share)
    return "█" * full + "░" * (size - full)


def big(text: str) -> list[str]:
    """A number in big figures, as five lines."""
    dots = {figure: (1,) if figure == "." else (4, 2, 1) for figure in text}
    return [
        "  ".join("".join("██" if int(_FIGURES[f][row]) & dot else "  " for dot in dots[f]) for f in text).rstrip()
        for row in range(5)
    ]


class Screen:
    """Prints from any thread. While `beside` runs a job, the last line says what the job waits for."""

    def __init__(self, out, secrets: Iterable[str] = (), clock: Callable[[], float] = time.monotonic) -> None:
        self.out, self.secrets, self.clock = out, tuple(secrets), clock
        with contextlib.suppress(Exception):  # no character may stop the show, whatever the console can display
            out.reconfigure(encoding="utf-8", errors="replace")
        self.live, self.colours, self.closed = out.isatty(), shows_colours(out), False
        self.lock = threading.RLock()
        self.steps, self.started, self.began = 0, clock(), clock()  # `began` is when the last wait of a step began
        self.doing, self.since, self.drawn = "", clock(), ""  # what the last line says, since when, and as drawn

    @property
    def width(self) -> int:
        """One column stays free, because the classic console starts a new line as soon as the last one is filled."""
        return min(max(shutil.get_terminal_size().columns, 66), 101) - 1

    def clean(self, text: object, most: int = 400) -> str:
        """Words from a page or a model, safe to print: on one line, not endless, and without control codes or keys."""
        plain = "".join(map(fit, unicodedata.normalize("NFKC", str(text)).translate(_PLAIN)))
        return textwrap.shorten(scrub(plain, self.secrets), most, placeholder="...")

    def paint(self, text: str, colour: str) -> str:
        return f"\x1b[{colour}m{text}\x1b[0m" if self.colours and colour and text.strip() else text

    def _write(self, text: str, drawn: str = "") -> None:
        if not self.closed:
            self.out.write(text)
            self.out.flush()
            self.drawn = drawn

    def _wipe(self) -> str:
        return f"\r{' ' * len(self.drawn)}\r" if self.drawn else ""

    def line(self, text: str = "") -> None:
        with self.lock:
            self._write(f"{self._wipe()}{text}\n")

    def put(self, text: object, mark: str = "", origin: tuple = (), by: int = 4, colour: str = "", of_mark: str = CYAN):
        """A paragraph, `by` columns from the edge, with a mark in front of it and its site and date behind it."""
        edge, end = " " * (by + len(mark)), self.clean(", ".join(filter(None, origin)))
        end = f"({end})".replace(" ", "\0") if end else ""  # glued together, so that no line break splits it
        words = f"{self.clean(text)} {end}".strip()
        rows = textwrap.wrap(words, self.width, initial_indent=edge, subsequent_indent=edge, break_on_hyphens=False)
        for number, row in enumerate(rows):
            front = " " * by + self.paint(mark, of_mark) if number == 0 else edge
            body = row.removesuffix(end)
            whole = front + self.paint(body[len(edge) :], colour) + self.paint(row[len(body) :], GREY)
            self.line(whole.replace("\0", " "))

    def step(self, title: str) -> None:
        self.steps, self.began = self.steps + 1, self.clock()
        self.line()
        self.line(self.paint(f"─── {self.steps}. {title} ".ljust(self.width, "─"), CYAN))

    def done(self, text: str, seconds: float | None = None) -> None:
        """What came out of a wait, with the seconds it took at the right edge."""
        took = f"{self.clock() - self.began if seconds is None else seconds:.1f} s"
        room = self.width - 5 - len(took)
        *rows, last = textwrap.wrap(text, room, break_on_hyphens=False)
        for row in rows:
            self.line(f"    {row}")
        self.line(f"    {last.ljust(room)} {self.paint(took, GREY)}")
        self.began, self.doing = self.clock(), ""

    def wait(self, what: str) -> None:
        with self.lock:
            self.doing, self.since = what, self.clock()
            if not self.live:
                self.line(f"    {what}...")

    def tick(self) -> None:
        """Draw the last line again when its seconds have changed."""
        with self.lock:
            text = f"    {self.doing}... {int(self.clock() - self.since)} s"[: self.width]
            if self.live and self.doing and text != self.drawn:
                self._write("\r" + self.paint(text, YELLOW) + " " * (len(self.drawn) - len(text)), text)

    def beside(self, job: Callable):
        """Run a job in a thread. The short waits here keep the seconds counting, and let Ctrl+C work on Windows too."""
        result: Future = Future()

        def work() -> None:
            try:
                result.set_result(job())
            except BaseException as error:
                result.set_exception(error)

        threading.Thread(target=work, daemon=True).start()
        while not result.done():
            time.sleep(0.1)
            self.tick()
        return result.result()

    def close(self) -> None:
        """Take the last line away. What still works in the background is not shown any more."""
        with self.lock:
            self._write(self._wipe())
            self.closed = True
