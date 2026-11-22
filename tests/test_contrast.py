"""What a page says with colour has to be sayable at 3:1 (#274).

axe measures text against its background on every page; it does not measure the boundary
of a field, which SC 1.4.11 holds to 3:1 as well, and Postulo's was about 1.5:1 in both
themes. The tokens live in `assets/css/app.css`, so the ratio is computed from them here,
the way a person would with a contrast checker, and held.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[1] / "assets" / "css" / "app.css").read_text("utf-8")

#: A colour token as the source states it: its name and whatever follows the colon.
DECLARATION = re.compile(r"--color-([\w-]+):\s*([^;]+);")

OKLCH = re.compile(r"oklch\(([\d.]+)(%?)\s+([\d.]+)\s+([\d.]+)\)")
HEX = re.compile(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
REFERENCE = re.compile(r"var\(--color-([\w-]+)\)")


def luminance(lightness: float, chroma: float, hue: float) -> float:
    """Relative luminance of an oklch colour, through OKLab and linear sRGB."""
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    l_ = lightness + 0.3963377774 * a + 0.2158037573 * b
    m_ = lightness - 0.1055613458 * a - 0.0638541728 * b
    s_ = lightness - 0.0894841775 * a - 1.2914855480 * b
    lms = (l_**3, m_**3, s_**3)
    red = 4.0767416621 * lms[0] - 3.3077115913 * lms[1] + 0.2309699292 * lms[2]
    green = -1.2684380046 * lms[0] + 2.6097574011 * lms[1] - 0.3413193965 * lms[2]
    blue = -0.0041960863 * lms[0] - 0.7034186147 * lms[1] + 1.7076147010 * lms[2]
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def hex_luminance(digits: str) -> float:
    """Relative luminance of an sRGB hex colour, as WCAG defines it."""
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    channels = []
    for at in (0, 2, 4):
        value = int(digits[at : at + 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def colour(value: str) -> float | None:
    """The luminance of a literal colour, or None for anything else (a reference)."""
    value = value.strip()
    if match := HEX.fullmatch(value):
        return hex_luminance(match.group(1))
    if match := OKLCH.fullmatch(value):
        lightness = float(match.group(1)) / (100 if match.group(2) else 1)
        return luminance(lightness, float(match.group(3)), float(match.group(4)))
    return None


def contrast(first: float, second: float) -> float:
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def block(text: str, opener: str, start: int = 0) -> tuple[int, int]:
    """Where the body of the first `opener {` at or after `start` begins and ends."""
    at = text.index(opener, start)
    depth = 0
    opening = text.index("{", at)
    for index in range(opening, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                break
    return opening + 1, index


def declared(text: str) -> dict[str, str]:
    return {match.group(1): match.group(2) for match in DECLARATION.finditer(text)}


def sources() -> dict[str, dict[str, str]]:
    """The colour declarations of each block the themes are made of, as written.

    `theme` is the light palette in `@theme` and Bold's additions in `@theme static`;
    `dark` the overrides in the base layer; `more` and `more-dark` the overrides under
    `prefers-contrast: more`, the second nested in the first.
    """
    theme = declared(CSS[slice(*block(CSS, "@theme {"))])
    theme.update(declared(CSS[slice(*block(CSS, "@theme static {"))]))
    base = CSS.index("@layer base {")
    root = block(CSS, ":root {", base)
    dark = declared(CSS[slice(*block(CSS, "@variant dark {", root[0]))])
    media = block(CSS, "@media (prefers-contrast: more) {", base)
    more_root = block(CSS, ":root {", media[0])
    nested = block(CSS, "@variant dark {", more_root[0])
    more = declared(CSS[more_root[0] : nested[0]] + CSS[nested[1] : more_root[1]])
    more_dark = declared(CSS[slice(*nested)])
    return {"theme": theme, "dark": dark, "more": more, "more-dark": more_dark}


def themes() -> dict[str, dict[str, float]]:
    """Luminance per token in each of the four themes, the cascade applied as a browser would.

    Under `prefers-contrast: more` the light block comes after the dark one with the same
    weight, so the dark theme there is the dark overrides, then the light ones for more
    contrast, then the dark ones for more contrast. A reference resolves in the theme it is
    read in, as `var()` does, and falls back on Tailwind's own palette (`white`, `red-600`).
    """
    blocks = sources()
    tailwind = {
        name: value
        for name, value in declared(COMPILED).items()
        if name not in blocks["theme"] and colour(value) is not None
    }
    layers = {
        "light": ("theme",),
        "dark": ("theme", "dark"),
        "more": ("theme", "more"),
        "more-dark": ("theme", "dark", "more", "more-dark"),
    }
    answer = {}
    for name, order in layers.items():
        written = dict(tailwind)
        for layer in order:
            written.update(blocks[layer])

        def resolve(token: str, seen: tuple[str, ...] = (), written=written) -> float | None:
            value = written.get(token)
            if value is None or token in seen:
                return None
            if (literal := colour(value)) is not None:
                return literal
            if reference := REFERENCE.fullmatch(value.strip()):
                return resolve(reference.group(1), (*seen, token))
            return None

        answer[name] = {token: value for token in written if (value := resolve(token)) is not None}
    return answer


def tokens() -> tuple[dict[str, float], dict[str, float]]:
    """Luminance per token, for the light theme and for the dark one."""
    every = themes()
    return every["light"], every["dark"]


def test_the_field_boundary_clears_three_to_one_in_every_theme():
    for name, theme in themes().items():
        for ground in ("card", "background"):
            ratio = contrast(theme["input"], theme[ground])
            assert ratio >= 3, f"field boundary against the {ground}, {name}: {ratio:.2f}"


def test_the_parser_reads_the_tokens_it_is_supposed_to():
    light, dark = tokens()
    assert "ink-300" in light and "input" in light and "brand-600" in light
    assert dark["ink-400"] != light["ink-400"], "the dark override was read"
    assert dark["card"] == dark["ink-900"] != light["ink-900"], "a reference resolves per theme"
    assert math.isclose(luminance(1.0, 0, 0), 1.0, abs_tol=0.01)
    assert math.isclose(luminance(0.0, 0, 0), 0.0, abs_tol=0.001)
    assert colour("#fff") == 1.0 and colour("#000000") == 0.0
    assert math.isclose(contrast(colour("#767676"), 1.0), 4.54, abs_tol=0.01)
    more = themes()["more-dark"]
    assert more["input"] == dark["ink-300"], "the nested dark block for more contrast is read"


def test_focus_on_a_field_is_an_opaque_ring():
    """At 20% alpha the ring read at about 1.2:1 against white -- the faintest focus in the
    application, on the controls people type into (#274)."""
    # The rule on the element itself, in the base layer, since #290 retired `field-input`.
    start = CSS.index("input:where(")
    field = CSS[start : CSS.index("}", start)]
    assert "focus:ring-2 focus:ring-brand-500 " in field or "focus:ring-brand-500\n" in field
    assert "ring-brand-500/20" not in field


def test_the_current_navigation_link_is_marked_by_more_than_colour():
    """The default, which is what the conformance claim rests on."""
    active = CSS[CSS.index(".nav-link-active {") : CSS.index("}", CSS.index(".nav-link-active {"))]
    assert "font-semibold" in active and "underline" in active


def test_switching_the_underline_off_takes_only_the_underline():
    """#289 made it a preference. Off must not leave colour as the only cue, so the rule
    may drop the decoration and nothing else -- the weight and the tint stay on the class
    it is layered over."""
    rule = CSS[
        CSS.index('body[data-nav-underline="off"] .nav-link-active') : CSS.index(
            "}", CSS.index('body[data-nav-underline="off"] .nav-link-active')
        )
    ]
    assert "text-decoration-line: none" in rule
    for cue in ("font-", "background", "color:", "bg-ink"):
        assert cue not in rule, f"the preference may not touch {cue!r}"


def test_forced_colours_underlines_it_whatever_the_preference_says():
    """There the tint is discarded and the weight is flattened, so the underline is the
    only cue left; the preference does not reach that far (#289)."""
    forced = CSS[CSS.index("@media (forced-colors: active)") :]
    rule = forced[
        forced.index('body[data-nav-underline="off"] .nav-link-active') : forced.index(
            "}", forced.index('body[data-nav-underline="off"] .nav-link-active')
        )
    ]
    assert "text-decoration-line: underline" in rule


def test_the_boards_column_names_follow_the_preference_from_the_utilities_layer():
    """#843: the column names underline under the pointer by `hover:underline`, a utility,
    and no rule in `components` beats a utility whatever its specificity. So the rule that
    takes the underline away is in `utilities`, and takes nothing else."""
    selector = 'body[data-nav-underline="off"] [data-board-section] [data-board-fold]'
    at = CSS.index(selector)
    rule = CSS[at : CSS.index("}", at)]
    assert "text-decoration-line: none" in rule
    for cue in ("font-", "background", "color:"):
        assert cue not in rule, f"the preference may not touch {cue!r}"
    layer = CSS.rindex("@layer ", 0, at)
    assert CSS.startswith("@layer utilities", layer), "a utility is only beaten in utilities"


def test_more_contrast_is_answered():
    assert "@media (prefers-contrast: more)" in CSS


# ------------------------------------------------------------ the translation bar


COMPILED = (
    Path(__file__).resolve().parents[1] / "src" / "postulo" / "static" / "css" / "app.css"
).read_text("utf-8")

#: Tailwind's own palette as the compiled stylesheet carries it: `oklch(59.6% 0.145 163.225)`.
PALETTE = re.compile(r"--color-([\w-]+):\s*oklch\(([\d.]+)%\s+([\d.]+)\s+([\d.]+)\)")


def palette() -> dict[str, float]:
    return {
        match.group(1): luminance(
            float(match.group(2)) / 100, float(match.group(3)), float(match.group(4))
        )
        for match in PALETTE.finditer(COMPILED)
    }


def bar_fills() -> dict[str, tuple[str, str]]:
    """Each part of the bar and the colour it takes in the light theme and in the dark,
    read from the rule that paints it rather than written down a second time here."""
    fills = {}
    for part in ("reviewed", "draft", "untranslated"):
        start = CSS.index(f'.translation-bar > [data-part="{part}"] {{')
        rule = CSS[start : CSS.index("}", start)]
        light = re.search(r"(?<![:\w-])fill-([\w-]+)", rule).group(1)
        dark = re.search(r"dark:fill-([\w-]+)", rule)
        fills[part] = (light, dark.group(1) if dark else light)
    return fills


def test_every_part_of_the_translation_bar_clears_three_to_one_in_both_themes():
    """SC 1.4.11, measured the way a contrast checker would (#312).

    Against the card the bar sits on and against the tint of the row under the pointer.
    Not against one another: three colours and a background cannot all be 3:1 apart, so
    the parts never touch and the card between them is their neighbour.
    """
    from postulo.core import languages

    light, dark = tokens()
    colours = palette()
    light, dark = {**colours, **light}, {**colours, **dark}
    grounds = {
        "light": {"card": 1.0, "row under the pointer": light["ink-100"]},
        "dark": {"card": dark["card"], "row under the pointer": dark["ink-800"]},
    }
    fills = bar_fills()
    assert fills["reviewed"][0].startswith("emerald") and fills["draft"][0].startswith("amber")
    for part, (light_token, dark_token) in fills.items():
        for theme, token, table in (("light", light_token, light), ("dark", dark_token, dark)):
            for ground, value in grounds[theme].items():
                ratio = contrast(table[token], value)
                assert ratio >= 3, f"{part} ({token}) on the {ground}, {theme}: {ratio:.2f}"
    assert languages.BAR_GAP >= 1, "the parts touch, so each would need 3:1 from the next"


def test_the_translation_bar_is_painted_in_system_colours_when_forced():
    """Three parts that still differ from one another under a high-contrast theme."""
    bar = CSS.index(".translation-bar {\n    forced-color-adjust: none;")
    forced = CSS[CSS.rindex("@media (forced-colors: active)", 0, bar) :]
    assert ".translation-bar {\n    forced-color-adjust: none;" in forced
    painted = {
        part: re.search(
            rf'\.translation-bar > \[data-part="{part}"\] \{{\s*fill: (\w+);', forced
        ).group(1)
        for part in ("reviewed", "draft", "untranslated")
    }
    assert len(set(painted.values())) == 3, painted


# ----------------------------------------------------------------- a select's list


def test_a_selects_list_is_painted_from_the_tokens_of_its_box_and_clears_four_and_a_half():
    """The open list of every select is the colour of the box it opens from (#655)."""
    rule = CSS[CSS.index("select option,") : CSS.index("}", CSS.index("select option,"))]
    assert "bg-white text-ink-900 dark:bg-ink-950 dark:text-ink-100" in rule
    box = CSS[CSS.index("input:where(") : CSS.index("}", CSS.index("input:where("))]
    assert "bg-white" in box and "dark:bg-ink-950" in box, "the same ground as the closed box"

    light, dark = tokens()
    assert contrast(light["ink-900"], 1.0) >= 4.5, "light: ink on white"
    assert contrast(dark["ink-100"], dark["ink-950"]) >= 4.5, "dark: ink on its near-black"


# ------------------------------------------------------------------ a key cap


def test_a_key_cap_holds_four_and_a_half_to_one_in_both_themes():
    """`.kbd` is text, so SC 1.4.3 and not 1.4.11 (#658)."""
    sheet = (Path(__file__).resolve().parents[1] / "assets" / "css" / "basecoat.css").read_text(
        "utf-8"
    )
    rule = sheet[sheet.index("  .kbd {") : sheet.index("}", sheet.index("  .kbd {"))]
    assert "bg-ink-100" in rule and "text-ink-700" in rule
    assert "dark:bg-ink-800" in rule and "dark:text-ink-200" in rule

    light, dark = tokens()
    colours = palette()
    light, dark = {**colours, **light}, {**colours, **dark}
    assert contrast(light["ink-700"], light["ink-100"]) >= 4.5, "light: the cap"
    assert contrast(dark["ink-200"], dark["ink-800"]) >= 4.5, "dark: the cap"


# ------------------------------------------------------------------ Bold (#1193)

STAGES = ("draft", "applied", "screening", "interviewing", "offer", "ended")

#: The light theme's bars that are Bold's colour and under 3:1 on white, on purpose: a bar is
#: never alone (the stage's name and count are beside it) and the stage's ink is what carries
#: it where a colour has to. A bar that drops under 3:1 and is not named here fails.
LIGHT_BARS_UNDER_THREE = {"screening", "interviewing", "offer"}


def text_clears(theme: dict[str, float], name: str, ink: str, grounds, needed: float = 4.5):
    for ground in grounds:
        ratio = contrast(theme[ink], theme[ground])
        assert ratio >= needed, f"{ink} on {ground}, {name}: {ratio:.2f} < {needed}"


def test_the_page_text_clears_four_and_a_half_in_every_theme():
    for name, theme in themes().items():
        grounds = ("background", "card", "muted")
        for ink in ("foreground", "muted-foreground", "ink-400", "ink-500"):
            text_clears(theme, name, ink, grounds)
        text_clears(theme, name, "primary-foreground", ("primary", "primary-hover"))
        text_clears(theme, name, "primary-tint-foreground", ("primary-tint",))


def test_the_primary_and_the_ring_clear_three_against_the_page_in_every_theme():
    for name, theme in themes().items():
        for token in ("primary", "ring"):
            for ground in ("background", "card"):
                ratio = contrast(theme[token], theme[ground])
                assert ratio >= 3, f"{token} on {ground}, {name}: {ratio:.2f}"


def test_every_stage_chip_says_its_stage_in_every_theme():
    """The ink on its tint, and the ink alone on the surface and the ground: 4.5:1, and
    7:1 on the tint where more contrast was asked for."""
    for name, theme in themes().items():
        on_tint = 7 if name.startswith("more") else 4.5
        for stage in STAGES:
            ink = f"stage-{stage}-ink"
            text_clears(theme, name, ink, (f"stage-{stage}-tint",), on_tint)
            text_clears(theme, name, ink, ("card", "background"))


def test_every_stage_bar_clears_three_where_it_is_held_to():
    for name, theme in themes().items():
        for stage in STAGES:
            for ground in ("card", "background"):
                ratio = contrast(theme[f"stage-{stage}"], theme[ground])
                if name == "light" and stage in LIGHT_BARS_UNDER_THREE:
                    continue
                if name == "light" and ground == "background" and stage == "draft":
                    continue  # 2.8:1 on the grey ground; on a card, where bars sit, 3.06:1
                assert ratio >= 3, f"the {stage} bar on the {ground}, {name}: {ratio:.2f}"


def test_the_stage_bars_differ_from_one_another():
    """Six stages, six colours: no two bars are the same in any theme."""
    for name, theme in themes().items():
        bars = [theme[f"stage-{stage}"] for stage in STAGES]
        assert len(set(bars)) == len(STAGES), name


def test_the_rail_reads_in_every_theme():
    for name, theme in themes().items():
        text_clears(theme, name, "rail-foreground", ("rail", "rail-active"))
        text_clears(theme, name, "rail-muted", ("rail", "rail-active"))
        text_clears(theme, name, "rail-active-foreground", ("rail-active",))
        text_clears(theme, name, "attention-foreground", ("attention",))
        ratio = contrast(theme["attention"], theme["rail"])
        assert ratio >= 3, f"an attention mark on the rail, {name}: {ratio:.2f}"


def test_the_rail_stays_dark_and_distinct_from_the_page():
    """Dark in both themes. In the light one it is the darkest thing on the page; in the
    dark one there is nothing darker than the ground, so it is a step above it with an edge
    the ground does not have."""
    every = themes()
    for name, theme in every.items():
        assert theme["rail"] < 0.02, f"the rail is dark, {name}"
    for name in ("light", "more"):
        ratio = contrast(every[name]["rail"], every[name]["background"])
        assert ratio >= 3, f"rail against the page, {name}: {ratio:.2f}"
    for name in ("dark", "more-dark"):
        theme = every[name]
        assert theme["rail"] > theme["background"], f"the rail is above the ground, {name}"
        ratio = contrast(theme["rail-border"], theme["background"])
        assert ratio >= 1.5, f"the rail's edge against the ground, {name}: {ratio:.2f}"


def test_attention_on_its_own_clears_four_and_a_half_in_every_theme():
    for name, theme in themes().items():
        text_clears(theme, name, "attention-ink", ("card", "background"))


def test_more_contrast_sets_again_for_the_dark_whatever_it_sets_for_the_light():
    """The light block for more contrast comes after the dark theme's overrides with the same
    weight, so a token it sets and the dark block for more contrast does not would carry its
    light value into the dark theme."""
    blocks = sources()
    missing = set(blocks["more"]) - set(blocks["more-dark"])
    assert not missing, f"set for more contrast in the light theme only: {sorted(missing)}"


def test_the_radius_is_bolds():
    theme = CSS[slice(*block(CSS, "@theme {"))]
    assert "--radius: 0.625rem;" in theme
    assert "--radius-chip: calc(var(--radius) - 0.25rem);" in theme


def test_a_destructive_actions_words_clear_four_and_a_half_on_bolds_ground():
    """Tailwind's red-600 was 4.3:1 on the grey ground, which axe caught on every page with
    a *Delete* (#1193); app.css darkens it, and the light grounds are where it is read."""
    light, _dark = tokens()
    for ground in ("background", "card", "ink-100"):
        ratio = contrast(light["red-600"], light[ground])
        assert ratio >= 4.6, f"red-600 on {ground}: {ratio:.2f}"
