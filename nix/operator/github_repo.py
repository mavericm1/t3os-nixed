"""Normalize human input before passing a GitHub repository to fleet tools."""

import re
import sys

REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
GITHUB_PREFIX = re.compile(
    r"^(?:(?:https://|ssh://git@)?github\.com/|git@github\.com:)",
    re.IGNORECASE | re.ASCII,
)


def parse_repository(value):
    name = GITHUB_PREFIX.sub("", value.strip()).removesuffix("/").removesuffix(".git")
    if not REPO.fullmatch(name) or name.endswith(".git"):
        raise ValueError(
            "Enter the repository URL (https://github.com/OWNER/REPO) or OWNER/REPO. "
            "Leave out credentials and links to branches or files."
        )
    return name


if __name__ == "__main__":
    try:
        print(parse_repository(sys.argv[1]))
    except ValueError as error:
        sys.exit(str(error))
