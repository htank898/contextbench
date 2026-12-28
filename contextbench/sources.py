"""Where context comes from.

A source either puts text in the prompt (context_for) or hands Claude files to open
itself in the code execution sandbox (files)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

TEXT_SUFFIXES = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".csv", ".html", ".xml", ".toml"}
OFFICE_SUFFIXES = {".docx", ".xlsx", ".pptx"}


class SourceError(RuntimeError):
    pass


class Source(Protocol):
    name: str
    setup_minutes: float
    setup_cost: float

    def context_for(self, prompt: str) -> str: ...

    def files(self) -> list[tuple[str, Path]]: ...


def list_files(name: str, path: Path) -> list[tuple[str, Path]]:
    """(relative path, file) for one file or every visible file in a folder."""
    if path.is_file():
        return [(path.name, path)]
    if not path.is_dir():
        raise SourceError(f"{name}: {path} does not exist")
    found = []
    for p in sorted(path.rglob("*")):
        parts = p.relative_to(path).parts
        # "~$" files are the lock files Office leaves next to an open document.
        if p.is_file() and not any(part.startswith((".", "~$")) for part in parts):
            found.append(("/".join(parts), p))
    return found


@dataclass
class FolderSource:
    """A folder's text, the same for every prompt."""

    name: str
    path: Path
    setup_minutes: float = 0
    setup_cost: float = 0
    _text: str | None = field(default=None, repr=False)

    def files(self) -> list[tuple[str, Path]]:
        return []

    def context_for(self, prompt: str) -> str:
        if self._text is None:
            self._text = self._read()
        return self._text

    def _read(self) -> str:
        found = list_files(self.name, self.path)
        office = [rel for rel, p in found if p.suffix.lower() in OFFICE_SUFFIXES]
        if office:
            raise SourceError(f'{self.name}: {office[0]} can\'t go in a prompt as it is. Set access = "files", '
                              "or turn the folder into Markdown with contextbench convert")
        texts = [(rel, p) for rel, p in found if p.suffix.lower() in TEXT_SUFFIXES]
        if not texts:
            raise SourceError(f"{self.name}: no text files in {self.path}")
        return "\n\n".join(
            f'<document path="{rel}">\n{p.read_text(encoding="utf-8").strip()}\n</document>' for rel, p in texts)


@dataclass
class SandboxSource:
    """Files uploaded as they are. Claude opens the ones it wants with code."""

    name: str
    path: Path
    setup_minutes: float = 0
    setup_cost: float = 0

    def files(self) -> list[tuple[str, Path]]:
        found = list_files(self.name, self.path)
        if not found:
            raise SourceError(f"{self.name}: no files in {self.path}")
        # Uploads are flat, so a subfolder becomes part of the name.
        return [(rel.replace("/", "__"), p) for rel, p in found]

    def context_for(self, prompt: str) -> str:
        names = "\n".join(f"- {name}" for name, _ in self.files())
        return f"The reference material is in these files in your code execution sandbox:\n{names}"


@dataclass
class CommandSource:
    """A program that reads the prompt on stdin and prints the context for it."""

    name: str
    command: list[str]
    cwd: Path
    timeout: float = 60
    setup_minutes: float = 0
    setup_cost: float = 0

    def files(self) -> list[tuple[str, Path]]:
        return []

    def context_for(self, prompt: str) -> str:
        try:
            done = subprocess.run(
                self.command, input=prompt, capture_output=True, text=True,
                encoding="utf-8", cwd=self.cwd, timeout=self.timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SourceError(f"{self.name}: {error}") from error
        if done.returncode:
            raise SourceError(f"{self.name}: command exited {done.returncode}: {done.stderr.strip()[-500:]}")
        return done.stdout.strip()
