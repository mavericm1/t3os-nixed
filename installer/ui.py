"""Terminal prompts shared by the live installer and the management console."""

import getpass
import os
import shutil
import subprocess
import sys
import textwrap


class Cancelled(Exception):
    """The user backed out of a screen."""


class UI:
    def __init__(self, title, *, console=False):
        self.title = title
        columns, lines = shutil.get_terminal_size()
        self.graphical = (
            not console
            and sys.stdin.isatty()
            and os.getenv("TERM", "") not in ("", "dumb")
            and columns >= 64
            and lines >= 20
        )

    def dialog(self, title, *args, yesno=False):
        result = subprocess.run(
            [
                "dialog",
                "--stdout",
                "--backtitle",
                self.title,
                "--title",
                f" {title} ",
                "--no-collapse",
                "--no-shadow",
                *args,
            ],
            stdout=subprocess.PIPE,
            text=True,
            env={k: v for k, v in os.environ.items() if k != "DIALOGOPTS"},
            check=False,
        )
        if result.returncode == 1 and yesno:
            return False
        if result.returncode != 0:
            raise Cancelled()
        return True if yesno else result.stdout

    def dimensions(self, text, extra):
        # dialog's automatic height can hide multiline prompts on an 80x24 TTY.
        columns, lines = shutil.get_terminal_size()
        width = min(78, columns - 3)
        rows = sum(
            max(1, len(textwrap.wrap(line, width - 6))) for line in text.split("\n")
        )
        return str(min(lines - 2, rows + extra)), str(width)

    def ask(self, title, label, default="", *, secret=False, clearable=False):
        if secret and default:
            raise ValueError("Secret prompts cannot have a default")
        if self.graphical:
            widget = "--passwordbox" if secret else "--inputbox"
            return self.dialog(
                title,
                "--ok-label",
                "Continue",
                widget,
                label,
                *self.dimensions(label, 8),
                default,
            )
        suffix = f" [{default}]" if default else ""
        if default and clearable:
            suffix += " ('-' to clear)"
        response = (getpass.getpass if secret else input)(f"{label}{suffix}: ")
        if default and clearable and response.strip() == "-":
            return ""
        return response or default

    def confirm(self, title, message, *, default=False):
        if self.graphical:
            flags = [] if default else ["--defaultno"]
            return self.dialog(
                title,
                *flags,
                "--yesno",
                message,
                *self.dimensions(message, 5),
                yesno=True,
            )
        while True:
            choice = (
                input(f"{message} {'[Y/n]' if default else '[y/N]'} ").strip().lower()
            )
            if choice in ("", "y", "yes", "n", "no"):
                return default if not choice else choice.startswith("y")
            print("Please answer yes or no.")

    def notice(self, title, text):
        if not self.graphical:
            print(text, flush=True)
            return
        columns, lines = shutil.get_terminal_size()
        width = min(78, columns - 3)
        rows = [
            row
            for line in text.split("\n")
            for row in (textwrap.wrap(line, width - 6) or [""])
        ]
        capacity = lines - 8
        if len(rows) <= capacity:
            self.dialog(title, "--msgbox", text, *self.dimensions(text, 5))
            return
        # Keep all of the confirmation plan and fingerprints visible, even
        # at the smallest supported screen size.
        pages = [rows[i : i + capacity] for i in range(0, len(rows), capacity)]
        for index, page in enumerate(pages, 1):
            self.dialog(
                f"{title} ({index}/{len(pages)})",
                "--msgbox",
                "\n".join(page),
                str(len(page) + 5),
                str(width),
            )

    def choose(self, title, message, items, *, back="Back"):
        if not items:
            raise ValueError("No choices available")
        if self.graphical:
            rows = [field for item in items for field in item]
            return self.dialog(
                title,
                "--cancel-label",
                back,
                "--menu",
                message,
                *self.dimensions(message, 7 + len(items)),
                "0",
                *rows,
            )
        print(f"\n{title}\n{message}")
        for index, (_, label) in enumerate(items, 1):
            print(f"  {index}. {label}")
        while True:
            response = input(f"Choice (blank to {back.lower()}): ").strip()
            if not response:
                raise Cancelled()
            if response.isdecimal() and 1 <= int(response) <= len(items):
                return items[int(response) - 1][0]
