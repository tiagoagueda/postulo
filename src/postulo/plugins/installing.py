"""Installing a plugin into a running instance, and remembering that it is installed.

Until now a plugin was a shell command: ``uv pip install`` into Postulo's environment, and
a restart. That works on a manual install and not at all in a container, where the
environment is built once, the process runs as a user that cannot write to it, and
anything installed into it is gone at the next upgrade.

So plugins live on the **data volume** instead, in a directory that is added to the import
path at startup, with a **record** beside them saying what is installed and where it came
from. Because the record is on the volume, an upgrade cannot lose them: the entry point
runs ``manage.py plugins sync`` at boot and reinstalls anything the record lists that the
directory lacks.

Three refusals matter, and each of them says why:

* **Not pure Python.** The image has no compiler and should not have one, so a wheel that
  is not ``py3-none-any`` is refused rather than half-installed.
* **Not a Postulo plugin.** A package that declares no ``postulo.*`` entry point would sit
  there doing nothing; better to say so.
* **A dependency that would move one of Postulo's own.** Every install runs with the
  running environment as a constraint, so a plugin can never change the version of
  something Postulo itself depends on. The refusal names the package.

**What is verified, and where that stops.** A catalogue's index is signed and each
wheel is checked against the checksum the signed index carries -- but that covers the
plugin's own file and nothing else. Its requirements are resolved from PyPI when it is
installed, and are whatever was served that day. So the installer takes only wheels
(``--only-binary :all:``), because a source distribution runs its own build code during
installation; and the record keeps every package that actually arrived, so an
administrator can see what is in their instance without a shell. Trusting a plugin means
trusting its dependency list, and the page says as much before anything is fetched.

**The record is also how the processes agree.** Postulo runs as several processes -- three
web workers and a scheduler in the image -- each with its own idea of what is installed.
An install, a removal or a switching off used to be rebuilt only in the one that did it, so
a plugin an administrator had just switched off went on running everywhere else. The record
sits on the shared volume and is the one thing all of them can see, so each write moves its
stamp (`record_stamp`) and every process rebuilds from it the next time it looks a plugin
up (`registry.catch_up`). Only the process making the change writes; the rest read. The
record's own code -- reading it, writing it, its stamp -- is `plugins.record`, below the
registry, which is what lets the registry ask it (#248).

Installing a plugin is running somebody else's code inside Postulo, with everything
Postulo can do. Nothing here pretends otherwise; the page that calls it says so plainly,
only administrators reach it, and a plugin can be switched off without being removed.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import importlib.util
import logging
import os
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from email.parser import Parser
from importlib import metadata
from pathlib import Path

from django.utils.translation import gettext as _

from postulo.core.childenv import child_environment

# The record and its directory, which everything that asks about a plugin reads, live below
# the registry that this module imports (#248). Handed out here as well, under the names the
# policy, the catalogue, the transport interlock, the plugins page, the metrics, the backup
# and the command have always used.
from .record import (  # noqa: F401 - re-exported: the callers above
    RECORD_NAME,
    Installed,
    activate,
    canonicalise,
    disabled_names,
    installed,
    plugins_dir,
    read_record,
    record_lock,
    record_path,
    record_stamp,
    write_record,
)

logger = logging.getLogger(__name__)

#: Only wheels, and only pure-Python ones.
PURE_PYTHON = "py3-none-any"
#: How long an install may take before it is called a failure. The three budgets of an
#: install -- this, the import check and a download's `catalogue.DOWNLOAD_BUDGET` -- run
#: inside one request, and the image kills a worker whose request passes
#: ``--timeout 120``; together they must stay well under it, or the clean-up below never
#: runs (#604). `tests/test_plugin_install.py` holds them to the Dockerfile.
INSTALL_TIMEOUT = 65
#: How long the check that a new plugin imports may take. Short: it imports the plugin's
#: modules and nothing else, and a module that takes a minute to import is a module that
#: will take a minute on every worker start.
VERIFY_TIMEOUT = 20
#: Where the directory as it was before the last install is kept. Inside the plugins
#: directory because that is certainly writable, and hidden behind a dot because nothing
#: looks for `*.dist-info` below the top level and nothing imports from a dotted name --
#: so what is in here is kept without being live (#246).
PREVIOUS_NAME = ".previous"
#: Where the snapshot from *before* this install waits while one is being taken, so that
#: an install which fails gives it back rather than spending it (#246).
HELD_NAME = ".previous.held"
#: What the snapshot never copies: itself, the one being held, and the scratch file an
#: install writes.
NOT_SNAPSHOTTED = (
    PREVIOUS_NAME,
    HELD_NAME,
    ".previous.writing",
    ".constraints.txt",
    ".record.lock",
    ".plugins.json.writing",
)


def plugin_groups() -> tuple[str, ...]:
    """Every entry-point group that makes a package a Postulo plugin.

    Asked of the registry rather than listed here. This used to be four names typed out by
    hand, written when there were four kinds, and it went out of date the moment there were
    more: a transport, an outbox, a feature or an importer declares a group the list did
    not know about, so the installer read the wheel's entry points as nobody's and refused
    it for "declaring no Postulo entry point" -- about a package whose entry point
    Postulo's own documentation had told its author to declare (#228).

    A kind whose group is empty registers nothing from outside this process, which is the
    same rule `registry._load_third_party` applies at the other end. One list, one answer.
    """
    from .registry import GROUPS

    return tuple(dict.fromkeys(group for group in GROUPS.values() if group))


class InstallError(Exception):
    """The install cannot go ahead, and the message is for the administrator."""


@dataclass
class PackageInfo:
    """What a wheel says about itself, read before anything is installed."""

    name: str
    version: str
    summary: str = ""
    licence: str = ""
    author: str = ""
    source_url: str = ""
    requires_python: str = ""
    requires: list[str] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    pure_python: bool = True
    filename: str = ""
    sha256: str = ""
    #: Whether the wheel ships a ``.pth`` file, whose ``import`` lines Python runs at start-up
    #: in any directory it processes as a site directory (#784).
    has_pth: bool = False

    @property
    def is_plugin(self) -> bool:
        return bool(self.entry_points)


# -------------------------------------------------------------- reading a wheel


#: `Project-URL` labels that name where the code lives, best first. Projects label these
#: however they like, so the list is a preference and the fallback is "whatever there is".
SOURCE_URL_LABELS = ("source", "source code", "repository", "code", "homepage", "home")


def _source_url(headers) -> str:
    """Where a plugin's code lives, from whichever field its build backend used.

    `Home-page` is setuptools' old `url=`, and asking only for that found nothing on any
    modern wheel: `[project.urls]` in `pyproject.toml` becomes `Project-URL` instead. This
    was not theoretical — Postulo's own reference plugin declares

        [project.urls]
        Homepage = "https://source.tiagoagueda.com/postulo/postulo-helloworld"

    is built with hatchling, and so shipped no source link at all.
    """
    offered: dict[str, str] = {}
    for entry in headers.get_all("Project-URL") or []:
        label, _, url = entry.partition(",")
        if url.strip():
            offered.setdefault(label.strip().lower(), url.strip())
    for label in SOURCE_URL_LABELS:
        if label in offered:
            return offered[label]
    # Nothing recognised, so the first URL the project offered beats no URL at all.
    return next(iter(offered.values()), "") or headers.get("Home-page", "") or ""


def _author(headers) -> str:
    """Who wrote it, preferring the field that carries a name *and* an address.

    `Author-email` holds ``First Last <address>``; `Author` holds a bare name. Trying
    `Author` first — which this did — picked the less informative of the two whenever a
    package set both.
    """
    return headers.get("Author-email", "") or headers.get("Author", "") or ""


#: The most a wheel's own description of itself may inflate to, per member (#969). A real
#: METADATA is a few kilobytes; a megabyte is far past any plugin's.
MAX_METADATA_BYTES = 1 << 20

#: The most members a wheel may hold. A plugin is a handful of modules, templates and
#: catalogues; the directory is read whole, so it is bounded before anything else is.
MAX_WHEEL_MEMBERS = 5000


def _read_member(wheel: zipfile.ZipFile, name: str) -> str:
    """One metadata member as text, read within `MAX_METADATA_BYTES` (#969).

    The archive's directory is asked first, and what it claims is not trusted either: the
    read itself stops one byte past the cap, so a header that lies about its size cannot
    make the worker inflate the member whole.
    """
    too_big = InstallError(str(_("The wheel's metadata is far larger than any plugin's.")))
    info = wheel.getinfo(name)
    if info.flag_bits & 0x1:
        raise InstallError(str(_("The wheel has an encrypted member, which a plugin never needs.")))
    if info.file_size > MAX_METADATA_BYTES:
        raise too_big
    try:
        with wheel.open(info) as member:
            raw = member.read(MAX_METADATA_BYTES + 1)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as error:
        raise InstallError(
            str(_("The wheel's metadata cannot be read; it may be damaged."))
        ) from error
    if len(raw) > MAX_METADATA_BYTES:
        raise too_big
    return raw.decode("utf-8", "replace")


def read_wheel(path: Path) -> PackageInfo:
    """What the wheel says about itself. Nothing is installed and no code is run."""
    if not zipfile.is_zipfile(path):
        raise InstallError(str(_("That is not a wheel: Postulo installs .whl files.")))
    with zipfile.ZipFile(path) as wheel:
        if len(wheel.infolist()) > MAX_WHEEL_MEMBERS:
            raise InstallError(str(_("The wheel holds far more files than any plugin does.")))
        names = wheel.namelist()
        metadata_name = _one(names, r"[^/]+\.dist-info/METADATA")
        if metadata_name is None:
            raise InstallError(str(_("The wheel has no metadata; it may be damaged.")))
        headers = Parser().parsestr(_read_member(wheel, metadata_name))
        wheel_name = _one(names, r"[^/]+\.dist-info/WHEEL")
        tags = []
        if wheel_name:
            tags = Parser().parsestr(_read_member(wheel, wheel_name)).get_all("Tag") or []
        entry_points = []
        points_name = _one(names, r"[^/]+\.dist-info/entry_points\.txt")
        if points_name:
            entry_points = _plugin_entry_points(_read_member(wheel, points_name))

    return PackageInfo(
        name=headers.get("Name", "") or path.stem,
        version=headers.get("Version", ""),
        summary=headers.get("Summary", "") or "",
        licence=headers.get("License-Expression") or headers.get("License", "") or "",
        author=_author(headers),
        source_url=_source_url(headers),
        requires_python=headers.get("Requires-Python", "") or "",
        requires=[
            value for value in (headers.get_all("Requires-Dist") or []) if "extra ==" not in value
        ],
        entry_points=entry_points,
        has_pth=any(name.lower().endswith(".pth") for name in names),
        pure_python=any(PURE_PYTHON in tag for tag in tags)
        or path.name.endswith(f"-{PURE_PYTHON}.whl"),
        filename=path.name,
        sha256=digest_of(path),
    )


def _one(names: list[str], pattern: str) -> str | None:
    for name in names:
        if re.fullmatch(pattern, name):
            return name
    return None


def _plugin_entry_points(text: str) -> list[str]:
    """``group:name`` for every Postulo entry point the package declares."""
    found: list[str] = []
    groups = plugin_groups()
    group = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1].strip()
        elif line and "=" in line and group in groups:
            found.append(f"{group}:{line.split('=', 1)[0].strip()}")
    return found


def digest_of(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


# --------------------------------------------------------------- the constraint


def pin_owners(exclude: str = "") -> dict[str, str]:
    """``package -> what pins it``: a plugin's name, or ``""`` for Postulo itself.

    Two things pin a version in this environment. Postulo's own dependencies, which a
    plugin may never move -- that check predates this. And **the other installed plugins**,
    which nothing accounted for at all: installing one could pull a shared dependency to a
    version another plugin could not use, and nothing refused it and nothing said it had
    happened. The other plugin simply started failing, at some later import, in a way
    nobody could trace back to the install that caused it (#246).

    ``exclude`` is the package being installed. Its own pins are left out, or an upgrade
    would be refused for moving the very versions it exists to move -- including its own:
    the plugins directory goes on `sys.path` at install time, so `postulo-example==1.0` was
    in the constraint file while 2.0 was being installed over it.
    """
    skip = canonicalise(exclude) if exclude else ""
    owners: dict[str, str] = dict.fromkeys(_core_versions(), "")

    for entry in read_record():
        canonical = canonicalise(entry.name)
        if canonical == skip:
            continue
        pinned = [f"{entry.name}=={entry.version}", *entry.dependencies]
        for pin in pinned:
            package = canonicalise(pin.partition("==")[0])
            # A copy of one of Postulo's own packages that the installer laid down in the
            # plugins directory is still Postulo's pin, not the plugin's (#598).
            if owners.get(package) != "" or package == canonical:
                owners[package] = entry.name
    owners.pop(skip, None)
    return owners


def _core_versions() -> dict[str, str]:
    """``{name: version}`` of what Postulo itself runs on: every distribution that is not
    in the plugins directory.

    `--target` lays a copy of every package a plugin needs in the plugins directory,
    including ones Postulo already has, so telling the two apart is by where each lives
    (#598).
    """
    directory = plugins_dir().resolve()
    found: dict[str, str] = {}
    for distribution in metadata.distributions():
        name = distribution.metadata["Name"]
        if not (name and distribution.version):
            continue
        try:
            if Path(str(distribution.locate_file(""))).resolve() == directory:
                continue
        except OSError:  # pragma: no cover - a distribution that cannot say where it is
            pass
        found.setdefault(canonicalise(name), distribution.version)
    return found


def constraints(exclude: str = "") -> list[str]:
    """Every package that is pinned here, and at what. ``exclude`` may move freely.

    Postulo's own environment, plus every *other* installed plugin and everything each of
    them brought with it. Handed to the installer, so a plugin that needs a version another
    plugin has pinned is refused at install rather than discovered later by whichever of
    the two breaks first.
    """
    owners = pin_owners(exclude)
    versions: dict[str, str] = {
        name: version for name, version in _core_versions().items() if name in owners
    }
    for entry in read_record():
        if entry.name and owners.get(canonicalise(entry.name)) == entry.name:
            versions[canonicalise(entry.name)] = entry.version
        for pin in entry.dependencies:
            package, _sep, version = pin.partition("==")
            if version and owners.get(canonicalise(package)) == entry.name:
                versions[canonicalise(package)] = version
    return sorted(f"{package}=={version}" for package, version in versions.items())


def explain_conflict(message: str, exclude: str = "") -> str:
    """Name the plugin whose pin a refusal is about, where the refusal named a package.

    A resolver says *"cannot install x==2.0 and x==1.0"* and stops there, which leaves an
    administrator with a package name and no idea which of their plugins cares about it.
    The constraint file is built here, so who pinned what is known here (#246).
    """
    owners = pin_owners(exclude)
    named = sorted(
        {
            owner
            for package, owner in owners.items()
            if owner and re.search(rf"(?<![\w.-]){re.escape(package)}(?![\w.-])", message, re.I)
        }
    )
    if not named:
        return message
    return message + " " + str(_("Pinned by: %(plugins)s.")) % {"plugins": ", ".join(named)}


def conflicts_with_core(info: PackageInfo) -> list[str]:
    """Requirements that name a package already pinned here, at a version it is not pinned at.

    Checked before the installer runs so the refusal names the package rather than quoting
    a resolver -- and, since #246, names *who* holds the pin. That used to be Postulo by
    definition, because Postulo's environment was the whole of the constraint; now another
    plugin can hold one, and "Postulo has 1.0" would be a wrong answer to "why not".
    """
    owners = pin_owners(exclude=info.name)
    have = {}
    for pin in constraints(exclude=info.name):
        name, _sep, version = pin.partition("==")
        have[name] = version
    problems = []
    for requirement in info.requires:
        name = canonicalise(re.split(r"[<>=!~;\[\s]", requirement.strip(), maxsplit=1)[0])
        version = have.get(name)
        if version is None:
            continue
        specifier = (
            requirement[len(requirement.split(name, 1)[0]) + len(name) :].split(";")[0].strip()
        )
        pinned = re.fullmatch(r"==\s*([\w.!+-]+)", specifier)
        if pinned and pinned.group(1) != version:
            owner = owners.get(name) or ""
            wording = (
                _("%(package)s: needs %(wanted)s, and %(owner)s has %(have)s.")
                if owner
                else _("%(package)s: needs %(wanted)s, and Postulo has %(have)s.")
            )
            problems.append(
                str(wording)
                % {
                    "package": name,
                    "wanted": pinned.group(1),
                    "have": version,
                    "owner": owner,
                }
            )
    return problems


# ------------------------------------------------------------------ installing


def fits(requirement: str, version: str | None = None) -> bool:
    """Whether this Postulo is one the plugin says it is for.

    ``requirement`` is a version specifier as a catalogue release carries it. Nothing
    declared fits everything: the field is optional and a third party may reasonably not
    know. A specifier that cannot be read raises, because a plugin that *tried* to say
    which Postulo it needs and was misread is not one to install on a guess (#186).
    """
    from packaging.specifiers import InvalidSpecifier, SpecifierSet
    from packaging.version import InvalidVersion, Version

    from postulo import __version__

    if not (requirement or "").strip():
        return True
    try:
        wanted = SpecifierSet(requirement.strip())
        have = Version(version or __version__)
    except (InvalidSpecifier, InvalidVersion) as error:
        raise ValueError(str(error)) from error
    return wanted.contains(have, prereleases=True)


def compatible(requirement: str) -> bool:
    """`fits`, for a page: a specifier nobody can read counts as not fitting."""
    try:
        return fits(requirement)
    except ValueError:
        return False


def check(info: PackageInfo) -> None:
    """Everything that must be true before a wheel is installed. Raises with the reason."""
    if not info.pure_python:
        raise InstallError(
            str(
                _(
                    "%(name)s is not pure Python. Postulo installs only wheels built for "
                    "any platform (py3-none-any); this image has no compiler."
                )
            )
            % {"name": info.name}
        )
    if not info.is_plugin:
        raise InstallError(
            str(
                _(
                    "%(name)s declares no Postulo entry point, so installing it would do "
                    "nothing. A plugin registers under one of: %(groups)s."
                )
            )
            % {"name": info.name, "groups": ", ".join(plugin_groups())}
        )
    if info.has_pth:
        raise InstallError(
            str(
                _(
                    "%(name)s ships a .pth file, which Python runs when it starts whether or not "
                    "the plugin is switched on. A plugin does not need one."
                )
            )
            % {"name": info.name}
        )
    for entry in info.entry_points:
        name = entry.partition(":")[2]
        if is_internal(name):
            raise InstallError(
                str(
                    _(
                        "%(name)s is the name of a plugin that ships inside Postulo; "
                        "a plugin needs a name of its own."
                    )
                )
                % {"name": name}
            )
    problems = conflicts_with_core(info)
    if problems:
        raise InstallError(
            str(_("%(name)s would change what something here already depends on. %(problems)s"))
            % {"name": info.name, "problems": " ".join(problems)}
        )


def installer() -> list[str]:
    """The command that installs, preferring uv where the image put it.

    The pip branch is for an ordinary installation -- a `pip install postulo` on somebody's
    server, where pip is certainly there and uv may not be. **The container has no pip**
    since #190: it carries uv deliberately, and the copy pip vendors for its own cache was
    the only fixable High the image scan could find. So in the image this always takes the
    first branch, and outside it always takes whichever exists.

    Neither is a real state -- a stripped image somebody built themselves -- and it used to
    produce `No module named pip` from a subprocess, which says nothing about what to do.
    """
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", sys.executable]
    if importlib.util.find_spec("pip") is None:
        raise InstallError(
            str(
                _(
                    "Nothing here can install a plugin: this environment has neither uv nor "
                    "pip. Postulo's own image ships uv; an image built without it needs one "
                    "of the two on the path."
                )
            )
        )
    return [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]


def distributions_in(directory: Path) -> dict[str, str]:
    """``{name: version}`` for every package sitting in ``directory``.

    Read from the ``.dist-info`` directory names rather than by importing anything, so it
    works before and after an install without a metadata cache getting in the way.
    """
    found: dict[str, str] = {}
    if not directory.is_dir():
        return found
    for dist_info in directory.glob("*.dist-info"):
        stem = dist_info.name[: -len(".dist-info")]
        name, _sep, version = stem.rpartition("-")
        if name:
            found[canonicalise(name)] = version
    return found


def _drop_replaced(directory: Path, before: set[str], plugin: str, version: str) -> None:
    """Take away what an upgrade replaced and the installer left behind.

    uv removes the old version's ``.dist-info``; pip with ``--target --upgrade`` writes the
    new one beside it. With two of them, whichever the disk lists last was taken for the
    version installed, and its requirements for the plugin's dependencies (#1332).

    ``before`` is the ``.dist-info`` names there were before the installer ran, so the one
    that is not among them is the one that has just arrived. The plugin's own is known by
    its version instead, so a folder an earlier upgrade left goes when the same version is
    installed again. Where neither says which one is current, all of them are left alone.
    """
    copies: dict[str, dict[Path, str]] = {}
    for dist_info in directory.glob("*.dist-info"):
        name, _sep, found = dist_info.name[: -len(".dist-info")].rpartition("-")
        copies.setdefault(canonicalise(name), {})[dist_info] = found
    stale: list[Path] = []
    for name, versions in copies.items():
        if len(versions) == 1:
            continue
        current = [path for path in versions if path.name not in before]
        if name == canonicalise(plugin):
            current = [path for path, found in versions.items() if found == version] or current
        if len(current) == 1:
            stale += [path for path in versions if path != current[0]]
    if not stale:
        return

    # A file the new version still has, or another package lists, is not the old one's to take.
    # Where a package that stays has no list, nobody can say, and only the folders go.
    staying = [path for versions in copies.values() for path in versions if path not in stale]
    listed = all((dist_info / "RECORD").is_file() for dist_info in staying)
    kept = {path for dist_info in staying for path in _files_of(dist_info)}
    for dist_info in stale:
        for path in _files_of(dist_info) if listed else []:
            if path not in kept and path.is_file():
                path.unlink(missing_ok=True)
        shutil.rmtree(dist_info)
    _prune_empty_directories()


def dependency_closure(directory: Path, name: str) -> list[str]:
    """Everything ``name`` needs that sits in ``directory``, as ``name==version``, sorted.

    Walked from the plugin's own ``Requires-Dist`` through the ``.dist-info`` directories
    beside it, markers evaluated, so it is the plugin's whole dependency tree and not what
    changed in the directory during one install: a package that was already there because
    another plugin needed it is still this plugin's dependency, and an upgrade that moves
    nothing still lists everything (#597). A requirement with no ``.dist-info`` in the
    directory is Postulo's own and is not recorded.
    """
    from packaging.requirements import InvalidRequirement, Requirement

    versions = distributions_in(directory)
    infos = {}
    for dist_info in directory.glob("*.dist-info"):
        stem = dist_info.name[: -len(".dist-info")]
        infos[canonicalise(stem.rpartition("-")[0])] = dist_info
    start = canonicalise(name)
    seen: set[str] = set()
    queue = [start]
    while queue:
        current = queue.pop()
        dist_info = infos.get(current)
        if dist_info is None or not (dist_info / "METADATA").is_file():
            continue
        headers = Parser().parsestr(
            (dist_info / "METADATA").read_text(encoding="utf-8", errors="replace")
        )
        for line in headers.get_all("Requires-Dist") or []:
            try:
                requirement = Requirement(line)
            except InvalidRequirement:
                continue
            if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
                continue
            needed = canonicalise(requirement.name)
            if needed in versions and needed not in seen and needed != start:
                seen.add(needed)
                queue.append(needed)
    return sorted(f"{package}=={versions[package]}" for package in seen)


def run_install(target: Path, wheel: Path, constraint_file: Path) -> str:
    """Install one wheel into ``target``. Returns whatever the installer said."""
    command = [
        *installer(),
        "--target",
        str(target),
        "--constraint",
        str(constraint_file),
        # Wheels only. A source distribution runs its own build code during installation,
        # as the container's user, and installing a plugin already means installing
        # whatever its requirements resolve to on PyPI that day -- so the one thing worth
        # refusing outright is a dependency that gets to execute before anybody has seen
        # what it is. A plugin genuinely needing a source build is one an operator should
        # install by hand, deliberately.
        "--only-binary",
        ":all:",
        "--upgrade",
        str(wheel),
    ]
    try:
        finished = subprocess.run(  # noqa: S603 - the argument list is built here, not typed
            command,
            capture_output=True,
            text=True,
            timeout=INSTALL_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise InstallError(
            str(_("The installer could not be run: %(error)s")) % {"error": error}
        ) from error
    if finished.returncode != 0:
        raise InstallError(
            str(_("The installer refused it: %(error)s"))
            % {"error": (finished.stderr or finished.stdout or "").strip()[-800:]}
        )
    return (finished.stdout or "").strip()


def _under_record_lock(function):
    """Run ``function`` holding the record's lock: every change to the plugins directory
    and the record is made by one process at a time (#382)."""

    @functools.wraps(function)
    def locked(*args, **kwargs):
        with record_lock():
            return function(*args, **kwargs)

    return locked


# ------------------------------------------------------- a way back, and a check


def previous_dir() -> Path:
    """Where the plugins directory as it was before the last install is kept."""
    return plugins_dir() / PREVIOUS_NAME


def _copyable(directory: Path) -> list[Path]:
    return [item for item in directory.iterdir() if item.name not in NOT_SNAPSHOTTED]


def take_snapshot() -> None:
    """Keep the directory as it is now, so the next install has something to go back to.

    The whole directory rather than one plugin's files, because a plugin's dependencies are
    installed beside it and an upgrade moves those too: putting back only the wheel would
    leave the new versions of everything it dragged in, which is not the state that worked.

    One snapshot, replaced each time. Keeping a chain would mean deciding how long to keep
    it and how much of somebody's volume to spend on it; one covers what an administrator
    actually asks for, which is to undo the thing they just did.

    The snapshot that was there is *held* rather than thrown away, until the install it is
    being replaced for has worked. An attempt that fails puts the directory back and gives
    the old snapshot back with it, so a failed upgrade costs nothing: without that, trying
    a bad wheel would silently spend the way back to the version before the one running.
    """
    directory = plugins_dir()
    directory.mkdir(parents=True, exist_ok=True)
    previous, held = previous_dir(), directory / HELD_NAME
    shutil.rmtree(held, ignore_errors=True)
    if previous.is_dir():
        previous.rename(held)

    scratch = directory / ".previous.writing"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    for item in _copyable(directory):
        if item.name == scratch.name:
            continue
        if item.is_dir():
            shutil.copytree(item, scratch / item.name, symlinks=True)
        else:
            shutil.copy2(item, scratch / item.name)
    # Swapped into place at the end, so an interrupted copy never becomes the thing an
    # administrator rolls back to.
    shutil.rmtree(previous, ignore_errors=True)
    scratch.rename(previous)


def keep_snapshot() -> None:
    """The install worked: the snapshot from before it is no longer the way back."""
    shutil.rmtree(plugins_dir() / HELD_NAME, ignore_errors=True)


def give_back_snapshot() -> None:
    """The install failed: the way back is where it was before the attempt."""
    directory = plugins_dir()
    held = directory / HELD_NAME
    if not held.is_dir():
        # Nothing was held, so this was the first install: before it there was no plugin,
        # and the snapshot just taken is still the right answer to "go back".
        return
    shutil.rmtree(previous_dir(), ignore_errors=True)
    held.rename(previous_dir())


def restore_snapshot() -> bool:
    """Put the directory back as `take_snapshot` left it. False if there is nothing kept."""
    previous = previous_dir()
    if not previous.is_dir():
        return False
    directory = plugins_dir()
    # The record is never absent in between: a request in another worker that read it in the
    # gap would see no switched-off plugin and so run them all (#382). It is replaced in one
    # step below, or removed once nothing else is, when the snapshot never had one.
    record_name = record_path().name
    for item in _copyable(directory):
        if item.name in (PREVIOUS_NAME, record_name):
            continue
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)
    for item in previous.iterdir():
        if item.name == record_name:
            scratch = directory / ".plugins.json.writing"
            shutil.copy2(item, scratch)
            os.replace(scratch, directory / record_name)
        elif item.is_dir():
            shutil.copytree(item, directory / item.name, symlinks=True)
        else:
            shutil.copy2(item, directory / item.name)
    if not (previous / record_name).exists():
        (directory / record_name).unlink(missing_ok=True)
    _forget_metadata_cache()
    return True


def can_roll_back() -> bool:
    return previous_dir().is_dir()


def _tidy_snapshots() -> None:
    """Take away whatever an interrupted snapshot left, so the next one starts clean."""
    directory = plugins_dir()
    for name in (".previous.writing", HELD_NAME):
        shutil.rmtree(directory / name, ignore_errors=True)


@_under_record_lock
def roll_back() -> list[Installed]:
    """Undo the last install. Returns the record as it was before it.

    For the install that succeeded and turned out to be wrong -- a plugin that imports
    cleanly and then does the wrong thing, which no check here could have caught. The
    snapshot is spent afterwards: there is one, and rolling back twice would be rolling
    back to a state nobody kept.

    Only the plugins' files and versions go back. Which of them are switched off is kept
    as it is now, and a plugin removed since the install comes back (its files are in the
    snapshot) -- the command says so (#600).
    """
    if not can_roll_back():
        raise InstallError(
            str(_("There is nothing to go back to: no plugin has been installed since."))
        )
    now = {canonicalise(entry.name): entry for entry in read_record()}
    restore_snapshot()
    # The snapshot's record is as it was before the install, so it also holds every
    # decision made since: a plugin switched off after the install would be switched on
    # again by it. The files go back; what the administrator decided about a plugin that is
    # still here stays decided (#600).
    restored = read_record()
    for entry in restored:
        if (current := now.get(canonicalise(entry.name))) is not None:
            entry.disabled = current.disabled
    write_record(restored)
    shutil.rmtree(previous_dir(), ignore_errors=True)
    _tidy_snapshots()
    activate()
    _forget_metadata_cache()
    return read_record()


#: The program the check below runs. It loads the entry points exactly as the registry
#: does -- by group, from the directory that was just installed into -- and imports what
#: each one names. Printing nothing and exiting 0 is the whole of "it loads".
_VERIFY = """
import sys
sys.path.append(sys.argv[1])
from importlib.metadata import entry_points
wanted = set(sys.argv[2].split(",")) if sys.argv[2] else set()
failed = []
for group in sys.argv[3].split(","):
    for point in entry_points(group=group):
        if f"{group}:{point.name}" not in wanted:
            continue
        try:
            point.load()
        except BaseException as error:
            failed.append(f"{point.name}: {type(error).__name__}: {error}")
for line in failed:
    print(line)
sys.exit(1 if failed else 0)
"""


def verify_imports(names: list[str]) -> list[str]:
    """Import every entry point ``names`` lists, in a separate process. What broke, if any.

    **In a subprocess on purpose.** Importing somebody else's module runs somebody else's
    code, and there is no way to unimport it: doing this in the worker would leave whatever
    a half-loaded module did behind, in the process that then has to carry on serving. A
    module that calls `sys.exit` or exhausts memory takes the subprocess with it and
    nothing else, which is the same reason `registry` catches `BaseException` (#228).

    An empty list means every entry point loaded. It is only ever asked about the plugin
    just installed, so a plugin that was already broken is not this install's failure.
    """
    if not names:
        return []
    groups = ",".join(sorted({point.split(":", 1)[0] for point in names}))
    try:
        finished = subprocess.run(  # noqa: S603 - the argument list is built here
            # `-B`: checking that a plugin imports should not leave anything behind,
            # and an import writes `__pycache__` beside the source unless told not to.
            [sys.executable, "-B", "-c", _VERIFY, str(plugins_dir()), ",".join(names), groups],
            capture_output=True,
            text=True,
            timeout=VERIFY_TIMEOUT,
            check=False,
            # Somebody else's code is being imported: it is not handed the secret key or the
            # database password along with it (#820).
            env=child_environment(),
        )
    except subprocess.TimeoutExpired:
        return [
            str(_("it did not finish importing within %(seconds)ss")) % {"seconds": VERIFY_TIMEOUT}
        ]
    except (OSError, subprocess.SubprocessError) as error:
        # The check could not be run, which is not the same as the plugin being broken.
        # Saying so and going on beats refusing an install over the checker's own trouble.
        logger.warning("Could not check that the plugin imports: %s", error)
        return []
    if finished.returncode == 0:
        return []
    said = (finished.stdout or finished.stderr or "").strip().splitlines()
    return said or [str(_("it could not be imported"))]


def allows_unlisted() -> bool:
    """Whether a wheel nobody signed for may be installed: ``POSTULO_PLUGIN_ALLOW_UNLISTED``.

    Off unless an operator turned it on, for writing a plugin on their own instance (#1263).
    """
    from django.conf import settings

    return bool(getattr(settings, "POSTULO_PLUGIN_ALLOW_UNLISTED", False))


def refuse_unlisted(origin: str, expected_sha256: str) -> None:
    """Nothing is installed except through a signed manifest (#1263).

    A wheel is *listed* when it arrives from a catalogue (``catalogue:<name>``) with the
    SHA-256 that catalogue's verified index carried: `catalogue.install` is the one place
    that makes that pair, after the signature, the release and the compatibility have been
    checked, and `sync` puts back what it recorded. Anything else -- an upload, a path on the
    command line, a bare address -- is refused here, below every route, so a new route cannot
    forget to ask.
    """
    if origin.startswith("catalogue:") and expected_sha256:
        return
    if allows_unlisted():
        return
    raise InstallError(
        str(
            _(
                "Nothing is installed except from a signed catalogue, and this package is not "
                "listed in one. An operator developing a plugin can switch "
                "POSTULO_PLUGIN_ALLOW_UNLISTED on."
            )
        )
    )


@_under_record_lock
def install_wheel(
    wheel: Path,
    *,
    origin: str = "upload",
    source: str = "",
    by: str = "",
    expected_sha256: str = "",
    requires_postulo: str = "",
    disabled: bool = False,
    installed_at: str = "",
    requires: list[str] | None = None,
    snapshot: bool = True,
) -> Installed:
    """Check a wheel, install it into the plugins directory, and record it.

    ``snapshot=False`` is for a caller that has taken the snapshot itself, once, for a run of
    several installs: a failure here then puts the directory back to before the whole run.

    ``disabled`` and ``installed_at`` are for a restore rather than for an install: `sync`
    puts a plugin back after an upgrade and has to put back the state it was in, not a
    fresh one. An install leaves both alone, which is enabled and now.
    """
    refuse_unlisted(origin, expected_sha256)
    info = read_wheel(wheel)
    if expected_sha256 and info.sha256 != expected_sha256:
        raise InstallError(
            str(_("%(name)s does not match the checksum it was published with."))
            % {"name": info.name}
        )
    check(info)

    target = plugins_dir()
    target.mkdir(parents=True, exist_ok=True)
    # Kept before anything is written, because what this is protecting against is an
    # upgrade: `--target --upgrade` writes over the working version, and until #246 there
    # was nothing to go back to once it had.
    if snapshot:
        take_snapshot()
    before = {path.name for path in target.glob("*.dist-info")}
    try:
        constraint_file = target / ".constraints.txt"
        constraint_file.write_text(
            "\n".join(constraints(exclude=info.name)) + "\n", encoding="utf-8"
        )
        try:
            run_install(target, wheel, constraint_file)
        except InstallError as error:
            restore_snapshot()
            if snapshot:
                give_back_snapshot()
            raise InstallError(explain_conflict(str(error), exclude=info.name)) from error
        finally:
            constraint_file.unlink(missing_ok=True)
        _drop_replaced(target, before, info.name, info.version)

        # It is on the volume; whether it *loads* is a different question, and the one that
        # matters. Asked before the record names it, so a plugin that cannot be imported is a
        # refused install rather than an instance with a line in its record and nothing behind
        # it (#246).
        _forget_metadata_cache()
        if broken := verify_imports(info.entry_points):
            restore_snapshot()
            if snapshot:
                give_back_snapshot()
            activate()
            _forget_metadata_cache()
            raise InstallError(
                str(_("%(name)s installed but could not be loaded, so it was put back: %(why)s"))
                % {"name": info.name, "why": " ".join(broken)}
            )

        # The plugin's whole dependency tree as it is on the volume now, not the difference from
        # before: what a plugin needs does not stop being its own because another plugin put
        # it there first (#597).
        arrived = dependency_closure(target, info.name)
        entry = Installed(
            name=info.name,
            version=info.version,
            origin=origin,
            source=source or info.filename,
            sha256=info.sha256,
            installed_at=installed_at or dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            installed_by=by,
            entry_points=info.entry_points,
            disabled=disabled,
            dependencies=arrived,
            summary=info.summary,
            licence=info.licence,
            author=info.author,
            source_url=info.source_url,
            requires_postulo=requires_postulo,
            requires=list(requires or []),
        )
        record = [
            item for item in read_record() if canonicalise(item.name) != canonicalise(info.name)
        ]
        write_record([*record, entry])
    except InstallError:
        # Each place that raises one has already put the directory back.
        raise
    except BaseException:
        # Not an `InstallError`: a `SystemExit` from gunicorn aborting a request that ran
        # past its timeout, a `KeyboardInterrupt`, a `MemoryError`. The directory and the
        # way back are put as they were before the attempt, and whatever it was goes on
        # (#604). Without this the new plugin stayed on the volume with no line in the
        # record, loaded by every worker and impossible to switch off.
        restore_snapshot()
        if snapshot:
            give_back_snapshot()
        activate()
        _forget_metadata_cache()
        raise
    if snapshot:
        keep_snapshot()
    activate()
    _forget_metadata_cache()
    return entry


def is_internal(name: str) -> bool:
    """Whether ``name`` is a plugin that ships inside Postulo rather than one installed.

    Asked by name, because that is what a form posts and what a command takes. A built-in
    has no line in the record, so every route that removes or disables one is really being
    asked to do something to a plugin it cannot see -- and answering "no such plugin" would
    be true and useless. This is what lets those routes say why instead (#94).
    """
    from . import registry

    return any(
        getattr(plugin_class, "name", "") == name
        for classes in registry.builtins().values()
        for plugin_class in classes
    )


#: Questions put before a package is switched off or removed, each answering with a refusal
#: or nothing. What holds a package in place (the mail it carries, #104) belongs to a module
#: above this one, which adds its question when its app is ready, so that the page, the
#: command and a shell all meet it and this module never imports upwards (#595).
_locks: list = []


def add_lock(question) -> None:
    """Ask ``question(name)`` before a package is switched off or removed; it answers with the
    refusal, or an empty string."""
    if question not in _locks:
        _locks.append(question)


def _refuse_by_locks(name: str) -> None:
    for question in _locks:
        if refusal := question(name):
            raise InstallError(refusal)


@_under_record_lock
def remove(name: str) -> Installed:
    """Take a plugin off the instance: its files, and its line in the record.

    Refused while anything it owns still holds rows (#128). Not a courtesy check the page
    happens to do first: this is the last door, and a management command or a shell reaching
    `remove()` directly would otherwise leave a table nothing can read.
    """
    from . import data

    # The mail lock (#104) and the rows lock (#128) live here and not in the page: this is
    # the last door, and `manage.py plugins remove` comes through it too.
    _refuse_by_locks(name)
    if is_internal(name):
        raise InstallError(
            str(_("%(name)s ships inside Postulo and cannot be removed.")) % {"name": name}
        )
    entry = installed(name)
    if entry is None:
        raise InstallError(str(_("%(name)s is not installed.")) % {"name": name})
    if refusal := data.refuse_removing(name):
        raise InstallError(refusal)
    # Something installed that needs this one would be left without it (#884).
    from .dependencies import refuse_removing

    if refusal := refuse_removing(entry.name):
        raise InstallError(refusal)
    going = [entry.name, *unshared_dependencies(entry)]
    for package in going:
        for path in _paths_of(package):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
    _prune_empty_directories()
    write_record([item for item in read_record() if canonicalise(item.name) != canonicalise(name)])
    _forget_metadata_cache()
    # Whoever placed things on its behalf hears of it: the calendar ends what it put there (#887).
    from .signals import plugin_removed

    plugin_removed.send(sender=None, name=entry.name)
    return entry


def unshared_dependencies(entry: Installed) -> list[str]:
    """What this plugin brought that nothing else installed is using.

    `remove` used to delete the files the plugin's own ``RECORD`` lists and stop, so
    everything it had dragged in stayed on the volume and stayed importable for ever --
    growing with every plugin ever tried and removed, and quietly satisfying an import in
    a plugin that never declared it (#246).

    Counted from the record's `dependencies`, which is what each install wrote down as
    having arrived with it. A package two plugins both brought is kept while either
    remains; a package Postulo itself provides is not in the plugins directory at all, so
    `_paths_of` finds nothing for it and it cannot be removed by this.
    """
    mine = {canonicalise(pin.partition("==")[0]) for pin in entry.dependencies}
    canonical = canonicalise(entry.name)
    for other in read_record():
        if canonicalise(other.name) == canonical:
            continue
        mine -= {canonicalise(pin.partition("==")[0]) for pin in other.dependencies}
        mine.discard(canonicalise(other.name))
    return sorted(mine)


def _files_of(dist_info: Path) -> list[Path]:
    """What a ``.dist-info`` lists in its ``RECORD``, never anything outside its directory."""
    record = dist_info / "RECORD"
    if not record.is_file():
        return []
    directory = dist_info.parent.resolve()
    files: list[Path] = []
    for line in record.read_text(encoding="utf-8", errors="replace").splitlines():
        relative = line.split(",", 1)[0].strip()
        if not relative or relative.startswith(".."):
            continue
        candidate = (directory / relative).resolve()
        if directory in candidate.parents:
            files.append(candidate)
    return files


def _paths_of(name: str) -> list[Path]:
    """Everything that install put in the directory for this distribution."""
    directory = plugins_dir()
    if not directory.is_dir():
        return []
    canonical = canonicalise(name)
    paths: list[Path] = []
    for dist_info in directory.glob("*.dist-info"):
        if canonicalise(dist_info.name.split("-")[0]) != canonical:
            continue
        paths += [*_files_of(dist_info), dist_info]
    # Deepest first, so a file goes before the directory holding it.
    return sorted(set(paths), key=lambda path: len(path.parts), reverse=True)


def _prune_empty_directories() -> None:
    """Take away the directories a removed plugin's files were in, once they are empty.

    A directory holding nothing but `__pycache__` counts as empty, because that is a
    directory of compiled copies of files that are gone. Every worker that imported the
    plugin wrote one, and none of them is in the `RECORD` the removal works from -- so
    without this, removing a plugin that had ever been imported left its package directory
    on the volume for ever, and `postulo_example/` looked installed to anyone who looked
    (#246).

    The snapshots are not looked at, neither the way back nor the one held while an install
    runs: an empty one is the directory from before the first plugin, and is kept on purpose.
    """
    directory = plugins_dir()
    if not directory.is_dir():
        return
    tops = [item for item in _copyable(directory) if item.is_dir()]
    inside = [path for top in tops for path in (top, *top.rglob("*"))]
    for path in sorted(inside, key=lambda item: len(item.parts), reverse=True):
        if not path.is_dir() or path.name == "__pycache__":
            continue  # a cache goes with its own parent
        if not [item for item in path.iterdir() if item.name != "__pycache__"]:
            shutil.rmtree(path, ignore_errors=True)


@_under_record_lock
def set_disabled(name: str, disabled: bool) -> Installed:
    """Stop a plugin loading, or let it load again. Its files stay where they are.

    Not the way a built-in is switched off. `plugins/policy.py` decides those, per person
    and per instance, with a record of who decided -- and this record has no line to write
    on for a plugin that was never installed (#94).

    Switching off the package that carries the mail is refused (#104) here, not in the
    page, so that `manage.py plugins disable` meets the same lock.
    """
    if disabled:
        _refuse_by_locks(name)
    if is_internal(name):
        raise InstallError(
            str(
                _(
                    "%(name)s ships inside Postulo. Switch it off under "
                    "Server settings → Plugins instead."
                )
            )
            % {"name": name}
        )
    record = read_record()
    for entry in record:
        if canonicalise(entry.name) == canonicalise(name):
            entry.disabled = disabled
            write_record(record)
            # Every other process notices from the record's stamp; this one wrote the
            # record, so its own stamp already matches and nothing would tell it (#228).
            _forget_metadata_cache()
            return entry
    raise InstallError(str(_("%(name)s is not installed.")) % {"name": name})


@_under_record_lock
def backfill_metadata() -> list[str]:
    """Fill in what the record never kept, from the metadata still sitting on the volume.

    Every plugin installed before #97 has a line in ``plugins.json`` with no summary, no
    licence, no author and no source link — they were read from the wheel, shown once on
    the confirmation screen, and dropped. The wheel itself is gone, but the ``.dist-info``
    the installer wrote is right there in the plugins directory, and it carries the same
    headers.

    So an existing instance fills in rather than showing blanks for ever. Returns the names
    it managed to complete. Anything it cannot find is left exactly as it was: a missing
    author is a smaller problem than a wrong one.
    """
    directory = plugins_dir()
    if not directory.is_dir():
        return []

    entries = read_record()
    completed: list[str] = []
    for entry in entries:
        if entry.summary or entry.author or entry.source_url or entry.licence:
            continue
        canonical = canonicalise(entry.name)
        for dist_info in directory.glob("*.dist-info"):
            if canonicalise(dist_info.name.split("-")[0]) != canonical:
                continue
            metadata = dist_info / "METADATA"
            if not metadata.is_file():
                continue
            headers = Parser().parsestr(metadata.read_text(encoding="utf-8", errors="replace"))
            entry.summary = headers.get("Summary", "") or ""
            entry.licence = headers.get("License-Expression") or headers.get("License", "") or ""
            entry.author = _author(headers)
            entry.source_url = _source_url(headers)
            completed.append(entry.name)
            break

    if completed:
        write_record(entries)
    return completed


def sync(*, fetch=None) -> tuple[list[str], list[str]]:
    """Reinstall anything the record lists that the directory no longer has.

    This is what makes an upgrade safe: the image changes, the volume does not, and the
    entry point calls this before the first request. ``fetch`` is how a catalogue plugin
    is fetched again; without it, only what can be found locally is restored.
    """
    activate()
    # An upgrade is exactly when a record written by an older Postulo is read by a newer
    # one, so it is the right moment to complete it.
    backfill_metadata()
    restored: list[str] = []
    lost: list[str] = []
    for entry in read_record():
        if _is_present(entry.name):
            continue
        wheel = None
        if fetch is not None:
            try:
                wheel = fetch(entry)
            except Exception:
                # The caller is told the plugin is lost; the log is the only place the
                # reason can go, and "the catalogue no longer lists that version" is
                # exactly the reason somebody will want.
                logger.exception("%s could not be fetched to restore it", entry.name)
                wheel = None
        if wheel is None:
            lost.append(entry.name)
            continue
        try:
            # Every field the record kept, because this is a restore: a plugin the
            # administrator had switched off must come back switched off -- it was
            # switched off for a reason, and an upgrade is not somebody changing their
            # mind -- and the compatibility marker the catalogue declared is not
            # something the wheel can say, so dropping it made a plugin that no longer
            # fits this Postulo look as though it had never been asked (#228).
            install_wheel(
                wheel,
                origin=entry.origin,
                source=entry.source,
                by=entry.installed_by,
                expected_sha256=entry.sha256,
                requires_postulo=entry.requires_postulo,
                disabled=entry.disabled,
                installed_at=entry.installed_at,
                requires=list(entry.requires),
            )
            restored.append(entry.name)
        except InstallError:
            lost.append(entry.name)
    return restored, lost


def _is_present(name: str) -> bool:
    # The files may have changed since anything last looked — an upgrade, a removal — so
    # ask the import machinery to look again rather than trusting what it remembers.
    metadata.MetadataPathFinder.invalidate_caches()
    canonical = canonicalise(name)
    directory = plugins_dir()
    if directory.is_dir():
        for dist_info in directory.glob("*.dist-info"):
            if canonicalise(dist_info.name.split("-")[0]) == canonical:
                return True
    try:
        metadata.distribution(name)
    except metadata.PackageNotFoundError:
        return False
    return True


def _forget_metadata_cache() -> None:
    """Make the next look at entry points see what was just installed or removed.

    Every kind, asked of the registry. Four of them were named here by hand, so installing
    a transport or a feature left the process that installed it holding a list from before
    the install -- and the plugin the administrator had just watched arrive was not there
    until something else happened to refresh it (#228).
    """
    from .registry import rebuild_registrations

    metadata.MetadataPathFinder.invalidate_caches()
    # Every kind, and what each loaded plugin registered with it: a removed plugin's theme
    # and template directory went on being offered until a restart (#609).
    try:
        rebuild_registrations()
    except Exception:  # pragma: no cover - the registry logs the plugin that broke
        logger.exception("Refreshing the plugins failed after an install")


def _every_builtin(registry) -> list:
    """One instance of each plugin Postulo ships, whatever kind it is."""
    seen: list = []
    for classes in registry.builtins().values():
        for plugin_class in classes:
            try:
                seen.append(plugin_class())
            except Exception:  # pragma: no cover - a built-in that will not instantiate
                logger.exception("Built-in plugin %r could not be described", plugin_class)
    return sorted(seen, key=lambda plugin: getattr(plugin, "name", ""))
