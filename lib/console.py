"""One console for both converters, so a run of either reads as one tool.

The generator and the converter print the same kinds of thing — headings,
warnings, a closing call to action — and are routinely run back to back, by
hand or by ``dolby_to_pipewire.py`` inside a single process. Two consoles
built side by side drift: a width off by a column re-wraps every table, a
theme colour that differs makes one severity look like two, and
``--no-color`` has to find and silence each one. Built once, here, none of
that is possible.

Unlike the rest of ``lib/``, this module may import ``rich``: it is the one
place the optional presentation dependency is allowed to land, which is why
it is deliberately absent from ``tests/test_layout.py``'s ``STDLIB_ONLY``
list. The rule it does keep is the expensive one — nothing here reaches the
DSP stack, so ``ee_to_pipewire.py`` still starts without paying for
numpy/scipy. And rich stays optional: it is absent on a plain install, so
every helper below degrades to a plain ``print`` rather than failing.

``_HelpHintParser`` is here for the same reason as the rest: an argparse
error is output too, and it is the one message two of the three entry points
print from a class rather than a function. Here, no root script has to
import another to reach it. ``_make_adder`` sits beside it: not output at
all, but the argparse plumbing both converters build their shared argument
groups on. Being a closure over the parser it is handed, it imports nothing
itself. ``names[0]`` is its filter key whether or not it starts with a dash:
the generator registers its ``xml_file`` positional through this very adder.
``add_color_and_version_args`` is the third of that cluster and the only one
about this module's own subject. It declares ``--no-color``, the switch every
helper above obeys, and ``--version`` once for all three entry points. The
one real difference between the three callers is structural, and the
helper's own docstring below explains it. ``help_style`` is its other end. The flag has to
be honoured a second time, before argparse renders ``--help``, and answering
that means reading both private names above, which is a poor thing to make
three callers do.

``run_guarded`` is the last of the cluster and the reason ``doctor`` is
imported below. It is how a *failed* run of any of the three entry points
looks. It sits beside
``_HelpHintParser`` because the two are one message seen from either side of
argparse. Either the argv was wrong (stderr, exit 2), or something the run
reached raised (stdout, exit 1). They share ``_HELP_HINT``, the sentence both
end on when nothing more specific is known.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

from lib import doctor, packages, version


# Prose wraps to the terminal, within bounds. Below the floor, a hanging
# indent eats the line and hyphenated XML element names get unreadable; above
# the cap, a paragraph stretches into one long unscannable line — measure, not
# window width, is what makes prose readable. Everything here is hand-wrapped
# rather than reflowed by rich (see cprint), so this is the number that
# matters.
_WRAP_CAP = 120
_WRAP_FLOOR = 60


def _wrap_width() -> int:
    return max(_WRAP_FLOOR,
               min(_WRAP_CAP, shutil.get_terminal_size((80, 24)).columns))


try:
    from rich.console import Console
    from rich.theme import Theme
    _CONSOLE = Console(
        theme=Theme({
            "err":  "bold red",
            "head": "bold cyan",
            "ok":   "green",
            "warn": "yellow",
            "cta":  "bold magenta",
            "dim":  "dim",
        }),
        markup=False,
        highlight=False,
        width=_wrap_width(),
    )
except ImportError:
    _CONSOLE = None

try:
    from rich_argparse import RichHelpFormatter as _HelpFormatter
except ImportError:
    _HelpFormatter = argparse.HelpFormatter
else:
    # rich-argparse styles an --option only at line start or after whitespace,
    # so of "--output-dir/--irs-dir" the first is cyan and the second plain —
    # which reads as one flag and one typo. Its default pattern, with the
    # boundary restated as what an option is: a hyphen run not continuing a
    # word or another hyphen run ("re-wrapped", "volmax-boost" stay plain).
    _HelpFormatter.highlights = [
        r"`(?P<syntax>[^`]*)`|(?<![\w-])(?P<args>-{1,2}[\w]+[\w-]*)",
    ]

_MISSING_COLOR_DEPS = []
if _CONSOLE is None:
    _MISSING_COLOR_DEPS.append("rich")
if _HelpFormatter is argparse.HelpFormatter:
    _MISSING_COLOR_DEPS.append("rich-argparse")

# Spelled out rather than passing the display names through: they happen to
# equal `lib.packages`' key constants today, and a message that silently
# stopped naming a package the day one of them was renamed is exactly what
# that module exists to prevent.
_COLOR_KEYS = {"rich": packages.RICH, "rich-argparse": packages.RICH_ARGPARSE}


# The sentence both failure paths end on: argparse's, when the argv itself is
# wrong, and run_guarded's, for any raiser that names no next step of its own.
# One spelling, not two that read alike. The paths genuinely differ: argv
# parsing writes to stderr and exits 2, a raised failure prints to stdout and
# exits 1. But the claim is the same claim, and the parser below promises in
# its docstring that the two nudges match. A promise like that kept as a
# second copy of the string is what goes stale first.
_HELP_HINT = "Run with --help to see usage and all options."


class _AsWritten(str):
    """An epilog to print line for line, where argparse would re-wrap it.

    argparse collapses an epilog's whitespace and wraps it to the terminal,
    as it does the description. That is right for prose and wrong for an
    install command, which folds at its own spaces on an 80-column terminal
    and stops being runnable. The same rule ``lib/doctor.py``'s ``emit_check``
    states: prose wraps, commands are printed as given. `_Parser` prints one
    of these itself; descriptions still wrap.
    """


_UNLISTED = "{} would add arguments that _Parser.actions doesn't list"


class _RecordingGroup:
    """An argument group that also lists each argument on its parser."""

    def __init__(self, group, actions):
        self._group = group
        self._recorded = actions

    def add_argument(self, *names, **kwargs):
        action = self._group.add_argument(*names, **kwargs)
        self._recorded.append(action)
        return action

    def add_mutually_exclusive_group(self, **kwargs):
        return _RecordingGroup(
            self._group.add_mutually_exclusive_group(**kwargs), self._recorded)

    def add_argument_group(self, *args, **kwargs):
        raise NotImplementedError(_UNLISTED.format("a nested group"))

    def __getattr__(self, name):
        return getattr(self._group, name)


class _Parser(argparse.ArgumentParser):
    """ArgumentParser with what the three scripts need beyond argparse, built
    on its documented methods alone.

    argparse's underscore names change between Python releases (#177). So
    this keeps its own list of what was added, ``actions`` in the order
    added, for the callers that walk every option, and appends an
    `_AsWritten` epilog itself. The routes it can't list are refused, here
    and on `_RecordingGroup`: ``--uninstall`` fails closed on that list.
    """

    def __init__(self, *args, color=True, **kwargs):
        # Before argparse's own __init__, which adds -h through add_argument.
        self.actions = []
        self._groups_record = False
        self.epilog_as_written = None
        if kwargs.get("parents"):
            raise NotImplementedError(_UNLISTED.format("parents="))
        if isinstance(kwargs.get("epilog"), _AsWritten):
            self.epilog_as_written = kwargs.pop("epilog")
        super().__init__(*args, **kwargs)
        # Only from here on: argparse makes its two default groups through
        # add_argument_group and keeps them for its own use.
        self._groups_record = True
        # Set, not passed: argparse takes ``color=`` only from Python 3.14,
        # where it colours help and usage by itself unless this is off.
        self.color = color

    def add_argument(self, *names, **kwargs):
        action = super().add_argument(*names, **kwargs)
        self.actions.append(action)
        return action

    def add_argument_group(self, *args, **kwargs):
        group = super().add_argument_group(*args, **kwargs)
        return (_RecordingGroup(group, self.actions)
                if self._groups_record else group)

    def add_mutually_exclusive_group(self, **kwargs):
        group = super().add_mutually_exclusive_group(**kwargs)
        return (_RecordingGroup(group, self.actions)
                if self._groups_record else group)

    def add_subparsers(self, **kwargs):
        raise NotImplementedError(_UNLISTED.format("add_subparsers"))

    def format_help(self, *args, **kwargs):
        """argparse's help, then the `_AsWritten` epilog where argparse
        would have put a wrapped one. The arguments pass through: Python
        3.15's ``print_help`` hands this the formatter it built."""
        text = super().format_help(*args, **kwargs)
        if self.epilog_as_written:
            text += f"\n{self.epilog_as_written}\n"
        return text


class _HelpHintParser(_Parser):
    """`_Parser` that appends a --help pointer to usage errors, so a
    bad/unknown flag gets the same 'Run with --help' nudge that runtime
    errors get from the top-level handler. Mirrors argparse's default
    error(): usage synopsis to stderr, then 'prog: error: message', exit 2.
    """

    def __init__(self, *args, formatter_class=argparse.HelpFormatter,
                 **kwargs):
        def formatter(**formatter_kwargs):
            """`formatter_class`, plus a highlight per ``choices=`` option.

            Built per parser and per formatter, because rich-argparse colours
            each argument's help as it is added: a rule that names an
            option's values must exist before the first help string is
            rendered, and the parser is the only thing that knows every
            option's ``choices`` by then. The class-level ``highlights`` list
            stays untouched, so one parser's rules never leak into another
            built in the same process (the tests build all three).
            """
            made = formatter_class(**formatter_kwargs)
            if (_HelpFormatter is not argparse.HelpFormatter
                    and isinstance(made, _HelpFormatter)):
                made.highlights = [*made.highlights,
                                   *_choice_highlights(self.actions)]
            return made

        # argparse only ever calls formatter_class, so a function serves.
        super().__init__(*args, formatter_class=formatter, **kwargs)

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n{_HELP_HINT}\n")


def _choice_highlights(actions) -> list[str]:
    """rich-argparse patterns styling a ``choices=`` option's values as the
    metavar they are — the colour of ``NAME`` in ``--enable NAME`` — wherever
    the help prose names one *as a value*: after its flag ("--enable
    autogain"), in quotes ("'output-gain' opts back into"), or after list
    punctuation ("Valid names: a, b, c.", "(default: balanced —"). A prose
    mention of the same word stays plain ("the regulator's per-band
    compression" is not a value), which the three anchors give for free: each
    needs the flag, the quotes or the list punctuation around the name, and
    none accepts a hyphen-glued tail, so ``volmax`` never lights up inside
    ``volmax-boost``. Longest name first, so ``bass-enhancer`` is never read
    as ``bass`` plus a tail.
    """
    patterns = []
    for action in actions:
        if not action.choices or not action.option_strings:
            continue
        names = "|".join(re.escape(str(c)) for c in
                         sorted(action.choices, key=len, reverse=True))
        flags = "|".join(re.escape(f) for f in action.option_strings)
        patterns += [
            rf"(?:{flags})\s+(?P<metavar>{names})(?![\w-])",
            rf"'(?P<metavar>{names})'",
            rf"(?<=[:,] )(?P<metavar>{names})(?![\w-])",
        ]
    return patterns


# What a user can cause, as against what only we can. Everything listed is an
# environment condition or an input the run was handed — a missing file, an
# unreadable directory, an XML or preset whose shape we reject — and for those
# a traceback tells the reader nothing they can act on.
#
# OSError rather than only FileNotFoundError: every one of these scripts
# writes files into directories it does not own (~/.local/share/easyeffects,
# ~/.config/pipewire). So a read-only mount, a root-owned leftover or a full
# disk is as ordinary a failure as a missing XML, and Python never uses
# OSError for a logic bug.
#
# TypeError is deliberately absent, though the converter has two raise sites
# for it (lib/pipewire/conf.py's _fmt_num / _fmt_value). Those cannot fire on
# any preset a user could write: _fmt_value already handles every JSON type,
# so reaching its raise means a non-JSON Python object came from our own code,
# and the traceback is the only thing that says so. Same argument, and the
# same line, as ModuleNotFoundError-not-ImportError in the generator's DSP
# import. A bare `Exception` fails it harder still: it would turn every bug
# in either converter into a friendly sentence with nowhere to report from.
_HANDLED = (OSError, RuntimeError, ValueError, ET.ParseError)


def no_next_step(exc):
    """Mark ``exc`` as already ending on its own instruction, and return it.

    For the failures whose message closes on the thing to do — install this
    package, pick another profile. There the generic --help pointer is a
    second and weaker call to action, and for a missing dependency it is a
    wrong one: no flag installs numpy, so it sends a reader who has just been
    told exactly what to type off to read a flag list instead. The
    no-"nothing to do" rule in .claude/rules/user-messages.md is the same
    argument one level up — an action-shaped line with no action in it
    teaches people to stop reading the ones that have.

    ``raise console.no_next_step(ValueError(msg))`` at the site, rather than a
    flag threaded through the raise, because it is the message's own wording
    that decides this and the wording is right there.
    """
    exc.next_step = ""
    return exc


# An environment variable rather than a flag, for the case it exists for: the
# desktop session is itself root's, so what we write does reach it. That is
# rare enough not to earn a line in three --help listings and in the docs'
# mirror of them, and this way it reaches dolby_to_pipewire.py's in-process
# child runs without being rebuilt into their argv. The cost is that it fails
# open: an ALLOW_ROOT inherited from something else skips the guard silently,
# and the run it exists to stop goes ahead.

_ALLOW_ROOT_ENV = "ALLOW_ROOT"


def refuse_root() -> None:
    """Stop a run whose output nothing in the user's session would read.

    Everything all three entry points write lands in a home directory
    (~/.local/share/easyeffects, ~/.config/pipewire), and everything that then
    consumes it — EasyEffects, WirePlumber, ``systemctl --user`` — is per-user.
    So root is not a more capable version of this run, it is a different one.
    Which way it fails depends on sudoers: with $HOME reset (the ``env_reset``
    default) what we write lands under /root, where the user's session never
    looks; with $HOME kept it lands in the right place owned by root, and the
    next ordinary run cannot replace it.

    Refuses every mode, including the ones that write nothing, and the message
    says so ("nothing was written") — which is a claim about *where callers
    put this*, not about anything it can check. It holds only while every
    entry point calls it directly after parse_args, ahead of its first mkdir.

    --doctor is in fact the worst of them, because it answers. It probes
    root's EasyEffects directories and root's XDG_RUNTIME_DIR, and reports
    what it finds as facts about a user who is not the one running it, in a
    block written to be pasted into an issue.

    The message names no path on purpose. run_guarded renders it through
    doctor.tilde(), and under sudo $HOME *is* /root, so an interpolated
    /root/.local/share/easyeffects would print as ``~`` — reading as the
    user's own home, the opposite of the point. It names no user either:
    SUDO_USER would make the next step more concrete, at the cost of putting a
    login into output people paste, which tests/test_cli.py's
    test_a_run_never_prints_the_users_name holds the line on everywhere else.
    """
    if os.geteuid() != 0 or os.environ.get(_ALLOW_ROOT_ENV):
        return
    exc = RuntimeError(
        "you ran this as root, so nothing was written. As root the files land "
        "under root's home, where your session never looks — or, if sudo kept "
        "your HOME, in yours but owned by root, where your next run could not "
        "replace them.")
    # Two lines, and in this order, because both halves were misread when they
    # were one. An opening "run as root" reads as an instruction rather than a
    # report of what just happened. The override, sharing the body with the
    # explanation, read as the equal of the real fix. Its condition is what
    # actually makes the override safe: the session consuming these files is
    # root's own. An earlier wording of it, "if root is the only user on this
    # machine", was taken to mean a single-user laptop, which is every reader
    # who reaches this and precisely the one it must not license.
    exc.next_step = (
        "Re-run the same command as your normal user, without the sudo.\n"
        "  Only if you log into the desktop as root: prefix it with "
        f"{_ALLOW_ROOT_ENV}=1 instead.")
    raise exc


def _owner_uid(path: Path) -> int:
    """``path``'s owning uid. A function of its own so a test can answer for
    it: the only way to make a genuinely root-owned file is to be root."""
    return path.stat().st_uid


def _leftover_next_step(exc):
    """What to do about a permission failure an earlier root run caused, or
    None when this failure is not that.

    The other half of refuse_root, for whoever already got a root run in — it
    predates the guard, or the override let it through: a run that kept $HOME
    leaves root-owned files in the user's own tree, and every ordinary run
    after it dies on ``[Errno 13] Permission denied`` with the generic --help
    pointer under it — a flag list, for a problem no flag fixes.

    Says only what the errno and one stat support: this path is owned by
    root. It offers the sudo run as the mechanism that produces that, not as
    a history it cannot see. Asserted the other way round ("a root-owned file
    from an earlier sudo run"), a reader who did not remember running it with
    sudo read it as the tool claiming they had, in the one line they were
    about to run with sudo themselves. The same reader asked what a recursive
    chown was about to touch, so the -R is both scoped to the directory case
    and named: it appears only where the thing owned by root is a directory,
    and the sentence says it takes the contents too.

    Scoped to exactly what the errno named: the file when it exists, the
    directory we failed to create in when it doesn't. A sudo run usually left
    a whole subtree, so a second failure after the first chown is possible;
    naming a wider tree to pre-empt it would put a recursive chown on a path
    the user was never told about. The command goes on its own line for the
    reason doctor.emit_check splits detail from steps — one folded across two
    is not runnable.
    """
    if not isinstance(exc, PermissionError) or os.geteuid() == 0:
        return None
    named = getattr(exc, "filename", None)
    if not named:
        return None
    try:
        target = Path(named)
        if not target.exists():
            target = target.parent
        if _owner_uid(target) != 0:
            return None
        is_dir = target.is_dir()
    except OSError:
        # Raised from inside the handler below, this would replace a clean
        # error line with a traceback — the failure run_guarded exists to stop.
        return None
    what, take, flag = (
        ("The directory it goes in is", "Take it and everything in it", "-R ")
        if is_dir else ("That file is", "Take it", ""))
    return (f"{what} owned by root — a run made with sudo leaves them that "
            f"way. {take} back with:\n"
            f"  sudo chown {flag}$USER: {doctor.tilde(target)}")


def run_guarded(run) -> int:
    """Run ``run()``, rendering a failure the user can act on as one line.

    The one place all three entry points render a failure, so a run of any of
    them fails the same way. ``run`` is a no-argument callable — each script's
    ``main()``, with its own arguments already bound — and its return value is
    the process exit code, ``None`` counting as success for the generator's
    ``main()``, which returns nothing.

    Returns rather than re-raises, which is what keeps a failure from being
    rendered twice: dolby_to_pipewire.py calls the generator's ``run_cli`` in
    process, so an XML that cannot be read is printed by the guard inside that
    call and reaches the wrapper's own as a return code, not an exception.

    What follows the error line is the raiser's to choose, via a ``next_step``
    attribute on the exception (``no_next_step`` above sets the empty one).
    A string is one ``cta`` line; a sequence of ``(style, text)`` pairs is a
    procedure, printed one line each — which is how a remedy that is a command
    per distribution gets here without being crushed into a sentence.
    A raise that chose nothing falls to ``_leftover_next_step`` and then to
    ``_HELP_HINT``: the OSErrors reach here from a dozen write sites that
    cannot tell an ordinary permission failure from one a past sudo run left,
    and this is the one place that can look.
    Exception *class* cannot make that choice for it — FileNotFoundError is
    raised for three unrelated kinds of failure here and ValueError for two —
    so the site that wrote the message is the only place that knows whether
    --help is the right thing to say after it.
    """
    try:
        rc = run()
    except _HANDLED as e:
        # tilde over the whole message, not over a path we interpolated: the
        # discovery errors name several paths mid-sentence, and an OSError
        # names one inside repr quotes. This is where all of them print.
        cprint("err", f"Error: {doctor.tilde(e)}")
        # None, not _HELP_HINT, as the "nothing was chosen" value: the raiser
        # gets first say — including no_next_step's empty string, which has to
        # stay silent — and only an unclaimed failure is offered to the
        # leftover check, which is the one thing here that can recognise a
        # failure the raise site had no way to name.
        next_step = getattr(e, "next_step", None)
        if next_step is None:
            next_step = _leftover_next_step(e) or _HELP_HINT
        if isinstance(next_step, str):
            if next_step:
                cprint("cta", next_step)
        else:
            # A remedy that is a procedure rather than a sentence, in the
            # ``(style, text)`` shape ``CheckResult.steps`` and
            # ``doctor_layout.print_closing`` already use. It exists because a
            # missing dependency's remedy is a command — and on a machine
            # os-release cannot place, one command per distribution — which
            # does not fit a single ``cta`` line and must not be folded to
            # make it. ``lib.packages.install_steps`` returns its text
            # unindented so the margin is applied here, once.
            for style, text in next_step:
                cprint(style, f"  {text}")
        return 1
    return 0 if rc is None else rc


def _make_adder(container, only):
    """Shared-group plumbing: an ``add_argument`` wrapper that skips flags not
    selected by ``only`` (keyed by primary name: first option string, or the
    positional's name) and records the added actions so callers — notably
    dolby_to_pipewire.py — can rebuild a child argv from them generically."""
    added = []

    def add(*names, **kwargs):
        if only is None or names[0] in only:
            added.append(container.add_argument(*names, **kwargs))

    return add, added


def add_color_and_version_args(add) -> None:
    """Add the two flags every entry point closes its "general" group with.

    ``add`` is an ``add_argument``-shaped callable — either a ``_make_adder``
    adder or a group's own ``add_argument``. Which one the caller passes is
    the load-bearing choice: dolby_to_pipewire.py rebuilds a child argv from
    the actions an adder records, and neither of these flags may land there.
    ``--version`` is not forwardable at all, and ``--no-color`` the wrapper
    propagates itself, appending it to each step's common argv — so the
    wrapper passes ``group.add_argument`` and records nothing, while the two
    converters pass their adder and keep the ``only`` filtering that lets the
    wrapper drop these from the groups it borrows.
    """
    add(
        "--no-color",
        action="store_true",
        help="disable colored terminal output",
    )
    add(
        "--version",
        action="version",
        version=f"%(prog)s {version.get_version()}",
        help="show version and exit",
    )


def help_style(argv: list[str] | None = None):
    """The parser arguments colour costs, as keywords for a `_Parser`:
    ``formatter_class``, ``epilog`` and ``color``.

    ``--no-color`` has to be honoured before argparse renders ``--help``,
    which is before there is a parsed namespace to read it from — hence the
    argv pre-scan. It takes two of the three: the plain formatter in place of
    rich-argparse's, and ``color`` off, because from Python 3.14 argparse
    colours the plain formatter itself. The epilog is the other half: it is the one thing that
    renders differently when a colour dependency is missing, naming the ones
    that are (``tests/test_optional_deps.py`` asserts the rich-absent help is
    the rich-present help plus exactly this line).

    Returns the keywords rather than a built parser. All three entry points
    want the same formatter and the same epilog, but not the same parser class:
    ``ee_to_pipewire.py`` builds a plain ``_Parser`` where the other two build
    ``_HelpHintParser``. Taking that class as a parameter would hide the one
    place they differ behind the thing they share. The epilog is an
    `_AsWritten` when it carries commands, which only a `_Parser` prints
    unwrapped.
    """
    _argv = sys.argv[1:] if argv is None else argv
    # Abbreviations too, as argparse accepts them. Not shorter than this:
    # ee_to_pipewire.py has --no-copy-irs, so "--no-co" is no flag at all.
    color = not any(a.startswith("--no-col") and "--no-color".startswith(a)
                    for a in _argv)
    formatter_class = _HelpFormatter if color else argparse.HelpFormatter
    epilog = None
    # The epilog only ever prints under --help, and building it reads
    # os-release and may ask the package manager. Every parser build calls
    # this, dolby_to_pipewire.py's in-process runs included, so the rest wait
    # for a --help argparse would act on, abbreviations of it included.
    wants_help = any(a == "-h" or (len(a) >= 3 and "--help".startswith(a))
                     for a in _argv)
    fam = packages.family() if _MISSING_COLOR_DEPS and wants_help else ""
    # A dependency this machine has no package for is left out of the tip.
    # Kept in, it would print under every --help with nothing to install, as
    # rich-argparse on Ubuntu 24.04 or Alpine would.
    missing = [d for d in _MISSING_COLOR_DEPS
               if not fam or packages.installable(_COLOR_KEYS[d], fam)]
    if missing and wants_help:
        tip = ("Tip: install " + " and ".join(missing)
               + " for colored output")
        keys = [_COLOR_KEYS[d] for d in missing]
        # Only for a machine os-release places. Unplaced, this would put seven
        # commands under every --help on a plain install, to save a reader who
        # is not blocked one lookup — the epilog stays the pointer there.
        steps = (packages.install_steps(keys, packages.README_INSTALL_SECTION,
                                        "  ")
                 if fam else ())
        if steps:
            epilog = _AsWritten(
                "\n".join([tip + ":"] + [text for _style, text in steps]))
        else:
            epilog = (tip + f" (see {packages.README_INSTALL_SECTION} for "
                      "distro packages).")
    return {"formatter_class": formatter_class, "epilog": epilog,
            "color": color}


def interactive() -> bool:
    """Whether this run may stop and ask the reader something.

    Both stdin and stdout must be terminals: with stdout piped (``| tee
    log``) a prompt would block where nobody can see it, and with stdin
    redirected nobody can answer. The one rule for every prompt the scripts
    print (the autoload sink picker, ``--uninstall``'s confirmation), so
    they cannot disagree about when to ask. What a prompt does on EOF stays
    its caller's: a skip for one, a "no" for the other.
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


def cprint(style: str, text: str = "") -> None:
    """Print `text` in the given semantic style, or plain if rich is absent.

    ``soft_wrap=True`` keeps the text exactly as written. Without it rich
    reflows at the console width and folds anything longer. That silently
    breaks the report-back URL (103 chars) mid string on any 80-column
    terminal, leaving the tool's main call to action unclickable and
    uncopyable. It also makes output depend on whether rich is installed at
    all, since the fallback above never wraps. Prose that needs wrapping asks
    for it explicitly via _cprint_wrapped.
    """
    if _CONSOLE is None:
        print(text)
        return
    _CONSOLE.print(text, style=style, soft_wrap=True)


def warn(msg: str) -> None:
    """Emit a contextual detail warning with the standard ``  Warning: ``
    prefix, so per-band / per-filter / per-profile warnings read uniformly.
    Section-level warnings that want their own blank-line spacing call cprint
    directly."""
    cprint("warn", f"  Warning: {msg}")


def _disable_color() -> None:
    global _CONSOLE
    _CONSOLE = None


def _cprint_wrapped(style: str, text: str, width: int | None = None,
                    indent: str = "") -> None:
    """Print prose as wrapped lines, the way --doctor renders a check detail.

    Wraps to the terminal by default (``_wrap_width``), so a wide window is
    not stuck reading 72-column text and a narrow one does not overflow.
    Pass ``width`` only where the number is part of a fixed layout.
    Lets the end-of-run warnings share their wording with the doctor's
    CheckResult details instead of keeping a hand-wrapped second copy.

    ``indent`` prefixes continuation lines, so a bulleted or ⚠-prefixed
    paragraph stays visually attached to its marker. Hyphenated words are
    never split — most of what gets wrapped here is XML element names like
    ``volume-leveler-compressor-enable``, and breaking one across lines makes
    it unsearchable."""
    for line in textwrap.wrap(text, width=width or _wrap_width(),
                              subsequent_indent=indent,
                              break_on_hyphens=False):
        cprint(style, line)
