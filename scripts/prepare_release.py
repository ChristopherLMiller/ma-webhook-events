"""
Set the version and the changelog of the next release from the commits since the last one.

The workflow "Prepare release" runs this on every pull request. Only commits that change the
provider's folder count; their subjects become the changelog. The most important one decides the
version: a breaking change ("feat!: ..." or a "BREAKING CHANGE:" line) raises 1.2.3 to 2.0.0, a
new feature ("feat: ..." or "Add ...") to 1.3.0, and anything else to 1.2.4.

    python3 scripts/prepare_release.py           set the version and the changelog
    python3 scripts/prepare_release.py --notes   print the changelog of the current version
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
PROVIDER = "webhook_events"
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
# the version of this project in pyproject.toml and in uv.lock
PROJECT_VERSION = re.compile(r'(?<=^name = "webhook-events"\nversion = ")[^"]+', re.MULTILINE)
SECTION = re.compile(r"^## (\d+)\.(\d+)\.(\d+)\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
PREFIX = re.compile(r"(?P<type>[a-z]+)(?:\([^)]*\))?(?P<breaking>!)?: +(?P<text>.+)")
HEADINGS = ("Breaking changes", "New", "Fixed", "Changed")

Version = tuple[int, int, int]


def classify(message: str) -> tuple[str, str]:
    """
    Return the changelog heading of a commit and its text.

    :param message: The full commit message.
    """
    subject = message.strip().splitlines()[0]
    match = PREFIX.fullmatch(subject)
    kind = match["type"] if match else ""
    text = match["text"] if match else subject
    text = text[0].upper() + text[1:]
    if (match and match["breaking"]) or re.search(r"^BREAKING[ -]CHANGE:", message, re.MULTILINE):
        return "Breaking changes", text
    if kind == "feat" or (not kind and text.startswith("Add ")):
        return "New", text
    if kind == "fix" or (not kind and text.startswith("Fix ")):
        return "Fixed", text
    return "Changed", text


def next_version(last: Version, headings: set[str]) -> Version:
    """
    Return the version that follows a release.

    :param last: The version of the last release.
    :param headings: The changelog headings of the commits since then.
    """
    major, minor, patch = last
    if "Breaking changes" in headings:
        return major + 1, 0, 0
    if "New" in headings:
        return major, minor + 1, 0
    return major, minor, patch + 1


def update_changelog(changelog: str, last: Version, version: Version, notes: str) -> str:
    """
    Return the changelog with the notes of the next release on top.

    What an earlier run wrote for a release that is not out yet is replaced.

    :param changelog: The current changelog.
    :param last: The version of the last release.
    :param version: The version of the next release.
    :param notes: The notes of the next release.
    """
    sections = list(SECTION.finditer(changelog))
    intro = changelog[: sections[0].start()] if sections else changelog.rstrip() + "\n\n"
    released = "".join(
        match[0] for match in sections if (int(match[1]), int(match[2]), int(match[3])) <= last
    )
    return f"{intro}## {_text(version)}\n\n{notes}\n\n{released}".rstrip() + "\n"


def print_notes() -> int:
    """Print the changelog of the current version and return the exit code."""
    current = PROJECT_VERSION.search((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for match in SECTION.finditer(changelog):
        if current and f"{match[1]}.{match[2]}.{match[3]}" == current[0]:
            print(match[4].strip())
            return 0
    print("CHANGELOG.md has no section for the current version", file=sys.stderr)
    return 1


def prepare() -> int:
    """Set the version and the changelog of the next release and return the exit code."""
    releases = [
        (int(match[1]), int(match[2]), int(match[3]))
        for tag in _git("tag", "--list").splitlines()
        if (match := TAG.fullmatch(tag))
    ]
    if not releases:
        print("nothing is released yet: the version and the changelog stay as they are")
        return 0
    last = max(releases)
    commits = f"v{_text(last)}..HEAD"
    log = _git("log", "--no-merges", "--reverse", "--format=%B%x00", commits, "--", PROVIDER)
    changes: dict[str, list[str]] = {}
    for message in filter(str.strip, log.split("\0")):
        heading, text = classify(message)
        if text not in changes.setdefault(heading, []):
            changes[heading].append(text)
    if not changes:
        print(f"no change to the provider since {_text(last)}: no release")
        return 0

    version = next_version(last, set(changes))
    for name in ("pyproject.toml", "uv.lock"):
        content = (ROOT / name).read_text(encoding="utf-8")
        content, count = PROJECT_VERSION.subn(_text(version), content)
        if count != 1:
            print(f"{name} does not hold the version of the project once", file=sys.stderr)
            return 1
        (ROOT / name).write_text(content, encoding="utf-8")
    notes = "\n\n".join(
        f"### {heading}\n\n" + "\n".join(f"- {text}" for text in changes[heading])
        for heading in HEADINGS
        if heading in changes
    )
    path = ROOT / "CHANGELOG.md"
    changelog = update_changelog(path.read_text(encoding="utf-8"), last, version, notes)
    path.write_text(changelog, encoding="utf-8")
    print(f"the next release is {_text(version)}")
    return 0


def main() -> int:
    """Run what the command line asks for and return the exit code."""
    if sys.argv[1:] == ["--notes"]:
        return print_notes()
    if sys.argv[1:]:
        print(__doc__)
        return 2
    return prepare()


def _text(version: Version) -> str:
    return ".".join(map(str, version))


def _git(*args: str) -> str:
    """Run git in the repository and return its output."""
    return subprocess.run(  # noqa: S603 - fixed commands
        ["git", *args],  # noqa: S607
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


if __name__ == "__main__":
    sys.exit(main())
