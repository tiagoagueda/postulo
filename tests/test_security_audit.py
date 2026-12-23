"""The dependency audit's exceptions, each held to its reason (#323).

`ci.yml` and `weekly.yml` run `pip-audit --strict` over the lock file, and an advisory can be
ignored there by name. An ignored advisory is a hole in the one check that notices a vulnerable
dependency without anybody having to look, so each one has to say why it cannot reach
Postulo and when it goes -- and the day its reason stops being true, this file fails.
"""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".forgejo" / "workflows"
AUDITS = (WORKFLOWS / "ci.yml", WORKFLOWS / "weekly.yml")
LOCK = ROOT / "uv.lock"

#: advisory -> (package, the first version that can fix it, the issue that says why, the day
#: the exception ends). An advisory ignored in a workflow has to be added here with its
#: reason, or the build fails.
IGNORED: dict[str, tuple[str, str, str, dt.date]] = {
    # `ImageMath` divides INT32_MIN by -1 without a check and the process dies. No release
    # carries the fix, and every one after 13.0.0 is newer than the advisory's last affected
    # version. Nothing in Postulo uses `ImageMath`; the test below holds that.
    "CVE-2026-137940": ("pillow", "13.0.1", "#1321", dt.date(2027, 1, 31)),
}


def version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def locked(package: str) -> str:
    lock = tomllib.loads(LOCK.read_text(encoding="utf-8"))
    return next(entry["version"] for entry in lock["package"] if entry["name"] == package)


@pytest.mark.parametrize("workflow", AUDITS, ids=lambda path: path.name)
def test_every_ignored_advisory_is_one_this_file_explains(workflow):
    flagged = set(re.findall(r"--ignore-vuln\s+(\S+)", workflow.read_text(encoding="utf-8")))
    assert flagged == set(IGNORED), (
        f"an advisory ignored in {workflow.name} needs its reason here, and one listed here must "
        f"be ignored there: it has {sorted(flagged)}, this file {sorted(IGNORED)}"
    )


def test_an_ignored_advisory_goes_once_the_lock_can_take_its_fix():
    for advisory, (package, fixed, issue, _until) in IGNORED.items():
        held = locked(package)
        assert version(held) < version(fixed), (
            f"the lock holds {package} {held}, which fixes {advisory}: drop "
            f"`--ignore-vuln {advisory}` from the workflows and its entry here ({issue})"
        )


def test_an_ignored_advisory_ends_on_its_date():
    """An exception nobody looks at again is a hole for good: past its date it is read again."""
    today = dt.datetime.now(dt.UTC).date()
    for advisory, (package, _fixed, issue, until) in IGNORED.items():
        assert today <= until, (
            f"the exception for {advisory} ended on {until}: take a {package} that fixes it, or "
            f"check that its reason still holds and give it a new date ({issue})"
        )


def test_nothing_here_uses_pillows_imagemath():
    """The reason CVE-2026-137940 may be ignored (#1321). Goes when that exception goes."""
    users = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "src").rglob("*.py")
        if "ImageMath" in path.read_text(encoding="utf-8")
    ]
    assert users == [], "CVE-2026-137940 reaches ImageMath, so it can no longer be ignored"


def test_the_lock_holds_an_icalendar_that_limits_how_deep_a_file_may_nest():
    """GHSA-cv84-9p8j-fj68 / CVE-2026-55099: before 7.1.3 comparing parsed components took
    exponential time in their nesting depth, and the parser set no limit (#661). The importer
    bounds depth itself and never compares components, but the floor is what says so."""
    assert version(locked("icalendar")) >= (7, 1, 3)
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any(
        re.match(r"icalendar\s*>=\s*7\.1\.3", dependency)
        for dependency in declared["project"]["dependencies"]
    )
