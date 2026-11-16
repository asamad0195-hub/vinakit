"""
Interactive prompting.

The toolkit asks the user rather than guessing whenever a choice would
materially change the science: which pocket to dock into, which chain to
keep, whether to rebuild a long loop, what to do about a missing backend.

Design rules:

* Every prompt has a **default**, shown in brackets, and pressing Enter
  takes it. The default is always the choice the tool would have made on
  its own, so interactive and non-interactive runs agree.
* Every prompt is answerable **non-interactively**. When stdin is not a
  terminal (a cluster job, a pipe, `--non-interactive`), the default is
  taken silently and logged as a decision. Nothing ever blocks forever.
* Prompts **validate** and re-ask rather than crashing on bad input.
* A prompt that has no safe default raises `NoDefaultAvailable` instead of
  inventing one. That is the case the user asked to be consulted about.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from .logging_setup import get_logger, is_interactive, log_decision

log = get_logger("prompt")

_RICH = False
try:  # pragma: no cover - cosmetic
    from rich.console import Console
    from rich.table import Table

    _console: Any = Console(stderr=True)
    _RICH = True
except Exception:  # pragma: no cover
    _console = None


class NoDefaultAvailable(RuntimeError):
    """A decision is needed, nothing sane can be assumed, and we cannot ask.

    The message explains which flag would supply the answer, so a batch run
    can be fixed and resubmitted.
    """


@dataclass
class Choice:
    """One option in a menu."""

    value: Any
    label: str
    #: Extra detail shown under the label.
    detail: str = ""
    #: Set on the option the tool would pick by itself.
    recommended: bool = False


# ---------------------------------------------------------------------------
# Interactivity state
# ---------------------------------------------------------------------------

#: Overridden by the CLI's --non-interactive / --yes flags.
_FORCED: Optional[bool] = None


def set_interactive(enabled: Optional[bool]) -> None:
    """Force interactivity on or off; None restores auto-detection."""
    global _FORCED
    _FORCED = enabled


def interactive_enabled() -> bool:
    if _FORCED is not None:
        return _FORCED and is_interactive()
    return is_interactive()


def _echo(text: str = "") -> None:
    """Write prompt chrome to stderr, keeping stdout clean for data."""
    print(text, file=sys.stderr)


# ---------------------------------------------------------------------------
# Core prompts
# ---------------------------------------------------------------------------


def confirm(
    question: str,
    *,
    default: bool,
    why: str = "",
) -> bool:
    """Yes/no question."""
    if not interactive_enabled():
        log_decision(
            log,
            f"{question} -> {'yes' if default else 'no'}",
            why or "non-interactive run, took the default",
        )
        return default

    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        if why:
            _echo(f"\n  {why}")
        try:
            raw = input(f"{question} {suffix} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            _echo()
            log_decision(log, f"{question} -> {default}", "input interrupted")
            return default
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        _echo("  Please answer y or n.")


def choose(
    question: str,
    choices: Sequence[Choice],
    *,
    default_index: Optional[int] = None,
    why: str = "",
    allow_none: bool = False,
) -> Any:
    """Pick one option from a menu.

    `default_index` points at the recommended choice. If it is None and no
    choice is marked recommended, there is no default: in a non-interactive
    run this raises `NoDefaultAvailable` rather than picking arbitrarily.
    """
    if not choices:
        raise NoDefaultAvailable(f"{question}: no options to choose from")

    if default_index is None:
        for i, choice in enumerate(choices):
            if choice.recommended:
                default_index = i
                break

    if not interactive_enabled():
        if default_index is None:
            raise NoDefaultAvailable(
                f"{question}\n"
                f"  This run is non-interactive and there is no safe default "
                f"among {len(choices)} options:\n"
                + "\n".join(f"    - {c.label}" for c in choices)
                + "\n  Re-run interactively, or specify the choice explicitly "
                "on the command line."
            )
        picked = choices[default_index]
        log_decision(
            log,
            f"{question} -> {picked.label}",
            why or "non-interactive run, took the recommended option",
        )
        return picked.value

    _echo()
    if why:
        _echo(f"  {why}")
    _echo(f"{question}")
    for i, choice in enumerate(choices, start=1):
        star = " *" if (default_index is not None and i - 1 == default_index) else "  "
        _echo(f" {star} {i:2d}) {choice.label}")
        if choice.detail:
            for line in choice.detail.splitlines():
                _echo(f"         {line}")
    if allow_none:
        _echo("    0) none of these")

    hint = (
        f" [{default_index + 1}]"
        if default_index is not None
        else " (no default -- you must choose)"
    )
    while True:
        try:
            raw = input(f"Choice{hint}: ").strip()
        except (EOFError, KeyboardInterrupt):
            _echo()
            if default_index is not None:
                return choices[default_index].value
            raise NoDefaultAvailable(f"{question}: cancelled") from None
        if not raw and default_index is not None:
            return choices[default_index].value
        if raw.isdigit():
            index = int(raw)
            if allow_none and index == 0:
                return None
            if 1 <= index <= len(choices):
                return choices[index - 1].value
        _echo(f"  Enter a number between {0 if allow_none else 1} and {len(choices)}.")


def ask_text(
    question: str,
    *,
    default: Optional[str] = None,
    validator: Optional[Callable[[str], Any]] = None,
    why: str = "",
) -> Any:
    """Free-text question with optional validation.

    `validator` should return the parsed value or raise ValueError with a
    message the user can act on.
    """
    if not interactive_enabled():
        if default is None:
            raise NoDefaultAvailable(
                f"{question}\n  No value was supplied and this run is "
                "non-interactive."
            )
        value = validator(default) if validator else default
        log_decision(log, f"{question} -> {default}", why or "non-interactive")
        return value

    suffix = f" [{default}]" if default is not None else ""
    while True:
        if why:
            _echo(f"\n  {why}")
        try:
            raw = input(f"{question}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            _echo()
            if default is None:
                raise NoDefaultAvailable(f"{question}: cancelled") from None
            raw = default
        if not raw:
            if default is None:
                _echo("  A value is required.")
                continue
            raw = default
        if validator is None:
            return raw
        try:
            return validator(raw)
        except ValueError as exc:
            _echo(f"  {exc}")


def ask_float(
    question: str,
    *,
    default: Optional[float] = None,
    minimum: Optional[float] = None,
    maximum: Optional[float] = None,
    why: str = "",
) -> float:
    def _parse(raw: str) -> float:
        try:
            value = float(raw)
        except ValueError:
            raise ValueError(f"{raw!r} is not a number") from None
        if minimum is not None and value < minimum:
            raise ValueError(f"must be at least {minimum}")
        if maximum is not None and value > maximum:
            raise ValueError(f"must be at most {maximum}")
        return value

    return ask_text(
        question,
        default=None if default is None else str(default),
        validator=_parse,
        why=why,
    )


def ask_xyz(
    question: str,
    *,
    default: Optional[tuple[float, float, float]] = None,
    why: str = "",
) -> tuple[float, float, float]:
    """Ask for three coordinates, accepting 'x y z' or 'x,y,z'."""

    def _parse(raw: str) -> tuple[float, float, float]:
        parts = [p for p in raw.replace(",", " ").split() if p]
        if len(parts) == 1:
            parts = parts * 3
        if len(parts) != 3:
            raise ValueError("enter three numbers, e.g. '12.4 -3.1 28.7'")
        try:
            return (float(parts[0]), float(parts[1]), float(parts[2]))
        except ValueError:
            raise ValueError(f"{raw!r} contains something that is not a number") from None

    return ask_text(
        question,
        default=None if default is None else " ".join(f"{v:g}" for v in default),
        validator=_parse,
        why=why,
    )


def ask_residue_list(
    question: str,
    *,
    default: Optional[list[str]] = None,
    known: Optional[set[str]] = None,
    why: str = "",
) -> list[str]:
    """Ask for residues as CHAIN:RESNUM, e.g. 'A:45, A:78, B:112'.

    If `known` is supplied, entries absent from it are rejected with a
    message -- a typo in a residue number would otherwise place the box in
    empty space.
    """

    def _parse(raw: str) -> list[str]:
        entries = [p.strip() for p in raw.replace(",", " ").split() if p.strip()]
        if not entries:
            raise ValueError("enter at least one residue, e.g. 'A:45 A:78'")
        cleaned: list[str] = []
        for entry in entries:
            if ":" not in entry:
                raise ValueError(
                    f"{entry!r} should look like CHAIN:RESNUM, e.g. A:45"
                )
            chain, _, num = entry.partition(":")
            chain = chain.strip()
            num = num.strip()
            if not chain:
                raise ValueError(f"{entry!r} is missing a chain identifier")
            # Residue numbers may carry an insertion code (45A) and may be
            # negative, so this is deliberately permissive.
            if not num or not (num[0].isdigit() or num[0] == "-"):
                raise ValueError(f"{entry!r} has an unparseable residue number")
            spec = f"{chain}:{num}"
            if known is not None and spec not in known:
                raise ValueError(
                    f"{spec} is not present in the structure. "
                    f"Check the chain and residue number."
                )
            cleaned.append(spec)
        return cleaned

    return ask_text(
        question,
        default=None if default is None else " ".join(default),
        validator=_parse,
        why=why,
    )


# ---------------------------------------------------------------------------
# Presentation helpers
# ---------------------------------------------------------------------------


def show_table(title: str, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
    """Print a table to stderr, using Rich when available."""
    if not rows:
        return
    if _RICH and _console is not None and sys.stderr.isatty():
        table = Table(title=title, title_justify="left", header_style="bold")
        for header in headers:
            table.add_column(str(header))
        for row in rows:
            table.add_row(*[str(cell) for cell in row])
        _console.print(table)
        return

    widths = [len(str(h)) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    _echo(f"\n{title}")
    _echo("  " + "  ".join(str(h).ljust(widths[i]) for i, h in enumerate(headers)))
    _echo("  " + "  ".join("-" * w for w in widths))
    for row in rows:
        _echo(
            "  "
            + "  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row))
        )
    _echo()


def warn_hard(message: str) -> None:
    """A warning the user must not miss, even in a long log."""
    bar = "!" * 72
    log.warning("%s", bar)
    for line in message.splitlines():
        log.warning("! %s", line)
    log.warning("%s", bar)
