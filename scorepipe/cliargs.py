"""Argument-parsing rules the operator scripts share.

Two failures are worth preventing at the parser level, because both are silent:

* **Abbreviated options.**  ``argparse`` accepts any unambiguous prefix, so ``--musicxml`` is a
  legal spelling of ``--musicxml-dir``.  A caller who meant "the score file" but typed the prefix
  of the directory flag overwrote the directory and then failed on a *different* flag, with a
  message that named neither cause.  ``NoAbbrevArgumentParser`` turns that into an ordinary
  "unrecognized arguments" error, and :func:`unrecognized_arguments_message` names the option the
  caller probably meant.
* **A wrong answer written to a file.**  ``page_probe.py -o report.json`` captures stdout, so a
  command that was not asked for ``--json`` wrote a human report into a ``.json`` path.

Nothing here knows about a particular subcommand: the caller passes its parser and its leftover
arguments.  Subparsers created by ``add_subparsers`` inherit the class, so a script only has to
use it for its top-level parser (or pass ``parser_class=`` explicitly).
"""

from __future__ import annotations

import argparse
import difflib
from typing import Sequence

#: How close a mistyped option must be to a real one before it is suggested.  ``--musicxml`` is
#: 0.85 against ``--musicxml-dir``; unrelated flags in the same parser stay below this.
_SUGGESTION_CUTOFF = 0.75


class NoAbbrevArgumentParser(argparse.ArgumentParser):
    """An ``ArgumentParser`` that requires options to be spelled out.

    Abbreviations are convenient at a console and dangerous in a pipeline: the shortest prefix
    that is unique *today* silently binds to a different flag when a similar one is added later.
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def _subparser(
    parser: argparse.ArgumentParser, command: str | None
) -> argparse.ArgumentParser | None:
    if not command:
        return None
    for action in parser._actions:  # noqa: SLF001 - argparse has no public inventory
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            return action.choices.get(command)
    return None


def option_strings(
    parser: argparse.ArgumentParser, *, command: str | None = None
) -> list[str]:
    """Every ``--flag`` reachable from ``parser``, sorted and unique.

    With ``command``, only the options of that subcommand: the same spelling can be a real option
    of one subcommand and an unknown one of another (``--musicxml`` exists on ``excerpt`` but not
    on ``measures``, which has ``--musicxml-dir``).  Suggesting from the whole tree would answer
    with the token the caller typed instead of the flag that subcommand accepts.
    """
    start = _subparser(parser, command) or parser
    found: list[str] = []

    def walk(inner: argparse.ArgumentParser) -> None:
        for action in inner._actions:  # noqa: SLF001
            found.extend(action.option_strings)
            if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
                for choice in action.choices.values():
                    walk(choice)

    walk(start)
    return sorted(set(found))


def unrecognized_arguments_message(
    unknown: Sequence[str],
    parser: argparse.ArgumentParser,
    *,
    command: str | None = None,
) -> str:
    """The ``argparse`` error text, plus "did you mean" for each option-like leftover.

    ``unknown`` is what ``parse_known_args`` returned: the tokens no subcommand consumed.  A
    value that follows an unknown option is included by argparse as a separate token; it is not
    itself an option, so only tokens that start with a dash are looked up.  The typed token is
    never offered back as its own suggestion.
    """
    message = "unrecognized arguments: " + " ".join(unknown)
    typed = {token.split("=", 1)[0] for token in unknown if token.startswith("-")}
    near = [option for option in option_strings(parser, command=command) if option not in typed]
    every = [option for option in option_strings(parser) if option not in typed]
    hints: list[str] = []
    for token in unknown:
        if not token.startswith("-") or token == "-":
            continue
        name = token.split("=", 1)[0]
        matches = difflib.get_close_matches(name, near, n=1, cutoff=_SUGGESTION_CUTOFF)
        if not matches:
            matches = difflib.get_close_matches(name, every, n=1, cutoff=_SUGGESTION_CUTOFF)
        if not matches:
            continue
        where = f" of '{command}'" if command else " here"
        hints.append(f"  {name} is not an option{where}; did you mean {matches[0]}?")
    if not hints:
        return message
    return "\n".join([message, *hints])


def add_version_argument(
    parser: argparse.ArgumentParser, *, prog: str | None = None
) -> None:
    """Give an operator script ``--version``, printing its own name and the scorepipe version.

    ``--version`` is answered during parsing, so it works before a script touches the filesystem or
    demands its positional arguments: the operator can ask a misbehaving checkout what it is.
    """
    from . import __version__

    name = prog or parser.prog
    parser.add_argument(
        "--version",
        action="version",
        version=f"{name} {__version__}",
        help="print the scorepipe version and exit",
    )


def parse_args(
    parser: argparse.ArgumentParser,
    argv: Sequence[str] | None = None,
) -> argparse.Namespace:
    """``parse_known_args`` with one error path that explains an option-like leftover.

    ``argparse`` itself reports leftovers only as "unrecognized arguments"; by the time the
    caller sees them the parser has already given up, so the hint has to be built here.
    """
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        parser.error(
            unrecognized_arguments_message(
                unknown, parser, command=getattr(args, "command", None)
            )
        )
    return args
