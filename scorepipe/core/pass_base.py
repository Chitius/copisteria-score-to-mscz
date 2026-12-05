"""Pass contract and context."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

from .document import Document


class Phase(str, Enum):
    STRUCTURAL = "structural"
    INJECT = "inject"
    DISPLAY = "display"


class Kind(str, Enum):
    MECHANICAL = "mechanical"
    ANALYSIS = "analysis"


@dataclass(frozen=True)
class PassSpec:
    name: str
    phase: Phase
    kind: Kind = Kind.MECHANICAL
    owns: tuple[str, ...] = ()
    description: str = ""
    measure: str = ""


@dataclass
class PassResult:
    changed: int = 0
    notes: list[str] = field(default_factory=list)
    #: Machine-readable totals a pass wants carried into the run report.
    #:
    #: ``notes`` are for humans: their wording is a message, not an interface, and a later stage
    #: that decides something by parsing them silently breaks when the message improves.  Anything
    #: a decision depends on (how many voices were really trimmed, say) belongs in ``counters``.
    counters: dict[str, int] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.changed > 0


class Pass(Protocol):
    spec: PassSpec

    def run(self, doc: Document, ctx: "Context") -> PassResult: ...


@dataclass
class Context:
    """Everything a pass may read that is not in the document."""

    facts: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    pages: object | None = None
    log: list[str] = field(default_factory=list)
