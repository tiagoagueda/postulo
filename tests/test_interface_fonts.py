"""The interface's own typefaces, Geist and Geist Mono, served by the instance itself (#1194).

#74 drew the interface in the reader's system stack so the policy needed no `font-src`. The
redesign (#1191) reverses that, and the reversal is held here to what made it acceptable: the
fonts are files in this tree, copied from a pinned package with their licence beside them,
the stylesheet asks for nothing but them, and the policy still allows fonts from this origin
alone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.utils.csp import CSP

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "assets" / "css" / "app.css").read_text("utf-8")
COMPILED = (ROOT / "src" / "postulo" / "static" / "css" / "app.css").read_text("utf-8")
FONTS = ROOT / "src" / "postulo" / "static" / "fonts" / "geist"


def faces(css: str) -> list[tuple[str, str, str]]:
    """Each `@font-face`: its family, the address its source names, and its unicode-range."""
    found = []
    for block in re.findall(r"@font-face\s*\{([^}]*)\}", css):
        family = re.search(r'font-family:\s*"([^"]+)"', block).group(1)
        address = re.search(r'src:\s*url\("?([^")]+)"?\)', block).group(1)
        ranges = re.search(r"unicode-range:\s*([^;]+)", block).group(1)
        found.append((family, address, ranges.replace(" ", "").upper()))
    return found


def test_every_face_is_a_file_in_this_tree():
    declared = faces(COMPILED)
    assert {family for family, _, _ in declared} == {"Geist", "Geist Mono"}
    css_directory = ROOT / "src" / "postulo" / "static" / "css"
    for family, address, _ in declared:
        assert not re.match(r"[a-z]+:|//", address), f"{family} is fetched from elsewhere"
        file = (css_directory / address).resolve()
        assert file.is_file(), f"{family}: {address} is not there"
        assert file.read_bytes()[:4] == b"wOF2", f"{family} is not a WOFF2 file"


def test_every_cut_carries_the_range_its_package_gives_it():
    """A cut without its range would be downloaded on every page whatever the script, and one
    with the wrong range would draw some characters in the system stack; the ranges are
    Fontsource's, read from the package's own `wght.css` where `node_modules` is installed."""
    modules = ROOT / "node_modules" / "@fontsource-variable"
    if not modules.is_dir():
        pytest.skip("node_modules is not installed")
    expected = {}
    for package in ("geist", "geist-mono"):
        css = (modules / package / "wght.css").read_text("utf-8")
        cuts = re.findall(r"/\* (\S+-wght-normal) \*/.*?unicode-range: ([^;]+);", css, re.S)
        for name, ranges in cuts:
            expected[f"{name}.woff2"] = ranges.replace(" ", "").upper()
    declared = {address.rsplit("/", 1)[1]: ranges for _, address, ranges in faces(COMPILED)}
    assert declared == expected


def test_the_licence_travels_with_the_fonts():
    notice = (FONTS / "LICENSE.txt").read_text("utf-8")
    assert "SIL Open Font License" in notice and "Geist Project Authors" in notice


def test_the_packages_are_pinned_and_the_sync_script_copies_them():
    package = json.loads((ROOT / "package.json").read_text("utf-8"))
    for name in ("@fontsource-variable/geist", "@fontsource-variable/geist-mono"):
        assert re.fullmatch(r"\d+\.\d+\.\d+", package["devDependencies"][name]), "exact"
    assert "geist" not in package["devDependencies"]
    sync = (ROOT / "scripts" / "sync-vendor.mjs").read_text("utf-8")
    for _, address, _ in faces(COMPILED):
        assert address.rsplit("/", 1)[1] in sync
    assert '["@fontsource-variable/geist/LICENSE"' in sync


def test_the_policy_still_allows_fonts_from_this_origin_alone():
    assert settings.SECURE_CSP["font-src"] == [CSP.SELF]


def test_the_stacks_put_geist_first_and_fall_through_to_the_system():
    sans = re.search(r"--font-sans:([^;]+);", SOURCE).group(1)
    mono = re.search(r"--font-mono:([^;]+);", SOURCE).group(1)
    assert sans.split(",")[0].strip() == '"Geist"'
    assert "system-ui" in sans and sans.strip().endswith("sans-serif")
    assert mono.split(",")[0].strip() == '"Geist Mono"'
    assert "ui-monospace" in mono and mono.strip().endswith("monospace")


def test_figures_are_mono_and_tabular():
    rule = COMPILED[COMPILED.index(".figures {") :]
    rule = rule[: rule.index("}")]
    assert "font-family: var(--font-mono)" in rule
    assert "font-variant-numeric: tabular-nums" in rule


def test_no_face_is_set_in_capitals_by_the_stylesheet():
    """An uppercase mono label comes from the locale's date format (#1194): `text-transform`
    means nothing in a script without case, so `.figures` never carries it."""
    rule = SOURCE[SOURCE.index("@utility figures {") :]
    assert "text-transform" not in rule[: rule.index("}")]
