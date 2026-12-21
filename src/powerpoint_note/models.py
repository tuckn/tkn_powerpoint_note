"""Serializable extraction models. Coordinates are slide-space EMUs."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any


class NoteError(Exception):
    """An actionable processing error (exit code 1)."""


class ConfigError(NoteError):
    """A configuration or target-selection error (exit code 3)."""

    def __init__(self, message: str, *, reasons: Iterable[dict[str, str]] = ()) -> None:
        super().__init__(message)
        # Why a file's schema_version or keys were refused: `code`, and `key` for an unknown key.
        self.reasons = tuple(reasons)
        # The same reasons with the file they were found in, for the CLI's result.
        self.config_errors: list[dict[str, Any]] = []


@dataclass
class Shape:
    id: str
    kind: str
    name: str
    role: str = ""
    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    bbox: list[int] | None = None
    location: str = "unknown"
    alt_text: str = ""
    table: list[list[str]] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n".join(p["text"] for p in self.paragraphs)


@dataclass
class Slide:
    number: int
    slide_id: str
    part: str
    hidden: bool
    page_number: int
    section: str | None = None
    title: str = ""
    shapes: list[Shape] = field(default_factory=list)
    notes: str = ""
    comments: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fingerprint: str = ""


@dataclass
class Deck:
    source_sha256: str
    source_size: int
    width: int
    height: int
    metadata: dict[str, Any]
    slides: list[Slide]
    warnings: list[str] = field(default_factory=list)
    content_fingerprint: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
