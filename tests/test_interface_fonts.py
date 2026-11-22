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

from django.conf import settings
from django.utils.csp import CSP

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "assets" / "css" / "app.css").read_text("utf-8")
COMPILED = (ROOT / "src" / "postulo" / "static" / "css" / "app.css").read_text("utf-8")
FONTS = ROOT / "src" / "postulo" / "static" / "fonts" / "geist"


def faces(css: str) -> dict[str, str]:
    """Each `@font-face` family and the address its source names."""
    found = {}
    for block in re.findall(r"@font-face\s*\{([^}]*)\}", css):
        family = re.search(r'font-family:\s*"([^"]+)"', block).group(1)
        found[family] = re.search(r'src:\s*url\("([^"]+)"\)', block).group(1)
    return found


def test_both_faces_are_files_in_this_tree():
    declared = faces(COMPILED)
    assert set(declared) == {"Geist", "Geist Mono"}
    css_directory = ROOT / "src" / "postulo" / "static" / "css"
    for family, address in declared.items():
        assert not re.match(r"[a-z]+:|//", address), f"{family} is fetched from elsewhere"
        file = (css_directory / address).resolve()
        assert file.is_file(), f"{family}: {address} is not there"
        assert file.read_bytes()[:4] == b"wOF2", f"{family} is not a WOFF2 file"


def test_the_licence_travels_with_the_fonts():
    notice = (FONTS / "LICENSE.txt").read_text("utf-8")
    assert "SIL Open Font License" in notice and "Vercel" in notice


def test_the_package_is_pinned_and_the_sync_script_copies_it():
    package = json.loads((ROOT / "package.json").read_text("utf-8"))
    assert re.fullmatch(r"\d+\.\d+\.\d+", package["devDependencies"]["geist"]), "exact"
    sync = (ROOT / "scripts" / "sync-vendor.mjs").read_text("utf-8")
    assert '["geist/dist/fonts/geist-sans/Geist-Variable.woff2"' in sync
    assert '["geist/dist/fonts/geist-mono/GeistMono-Variable.woff2"' in sync
    assert '["geist/LICENSE.txt"' in sync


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
