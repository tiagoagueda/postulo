"""The main navigation, measured: the rail down the side, and the bar a phone gets (#1197, #912).

`test_reflow.py` holds the one property the old *Menu* disclosure was fenced for -- nothing
scrolls sideways at 320 and every destination is reachable. This holds the rest of what
the navigation promises, which a document cannot answer and a browser can:

* **The rail is one column at the side**, from `md` up, in the three languages the reflow
  walk is taken in, and the page beside it never scrolls sideways; folded to its icons
  between `md` and `lg`, each name is its tooltip.
* **Nothing on a page is behind the bar**: the page scrolls clear of it, a link focused at
  the foot of the window lands above it, and the failure alert sits on top of it.
* **Its targets are a thumb's**, 44 pixels where there is room and never under 24, and it
  keeps them under the text-spacing override.
* **The bar is five slots on one row** (#1198, revising #912): two items, a central *New*,
  one more and *More*, which holds the rest with Settings and Help. Nothing scrolls, and
  every item is still reachable, by Tab and by a tap, with scripts or without.
* **The page you are on is marked by more than colour**, in the rail and in the bar.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from .test_accessibility import (  # noqa: F401
    axe_source,
    describe,
    furnished,
    sign_in,
    violations_on,
)
from .test_reflow import LANGUAGES, SCROLLS_SIDEWAYS
from .test_text_spacing import ADOPT, TEXT_SPACING

pytestmark = pytest.mark.e2e

#: A phone: the width most of them report.
PHONE = {"width": 390, "height": 740}

#: The widths at which the navigation is the rail: each breakpoint's first pixel, the laptop
#: the rest of the suite uses, and a desktop.
ROW_WIDTHS = (768, 1024, 1280, 1440)

#: The bar's five slots (#1198): its links, *New*'s button and *More*'s.
SLOTS = (
    "[data-phone-bar] > a.phone-bar-link, [data-phone-bar] [data-new-menu] > button,"
    " [data-phone-bar] [data-bar-more] > button"
)

#: The width of 400% zoom, where the bar has least room.
NARROW = {"width": 320, "height": 740}

#: The languages the bar is checked in: the interface's own, and the one whose words for the
#: navigation are the longest of the catalogues -- Estonian's *Kandideerimised*.
BAR_LANGUAGES = ("en", "et")

#: Every label in the bar that does not fit its slot: wider than its own box, or out past
#: the slot's edges. A label wraps between its words and never inside one, so a slot is at
#: least as wide as its longest word -- this is what says so.
LABELS_THAT_SPILL = """() => {
  const out = [];
  const labels = document.querySelectorAll('[data-phone-bar] .phone-bar-label');
  for (const label of labels) {
    if (!label.getClientRects().length) continue;
    const slot = label.closest('a, button').getBoundingClientRect();
    const box = label.getBoundingClientRect();
    if (label.scrollWidth > label.clientWidth + 1
        || box.left < slot.left - 1 || box.right > slot.right + 1) {
      out.push({text: label.textContent, needs: label.scrollWidth, box: label.clientWidth});
    }
  }
  return out;
}"""


def bar_top(page: Page) -> float:
    return page.locator("[data-phone-bar]").bounding_box()["y"]


def set_language(furnished, language: str) -> None:  # noqa: F811
    from postulo.accounts.models import Profile

    Profile.objects.filter(user=furnished["applicant"]).update(language=language)


#: The rail as a person sees it: whether it is a column at the inline-start edge of the
#: window, as tall as the window, and whether the page starts past it.
THE_RAIL = """() => {
  const rail = document.querySelector('[data-site-header]');
  const box = rail.getBoundingClientRect();
  const rtl = getComputedStyle(document.documentElement).direction === 'rtl';
  const main = document.querySelector('main').getBoundingClientRect();
  const links = [...rail.querySelectorAll('[data-nav-main] a[data-nav]')];
  const lefts = new Set(links.map((a) => Math.round(a.getBoundingClientRect().left)));
  return {
    fixed: getComputedStyle(rail).position === 'fixed',
    edge: rtl ? Math.round(innerWidth - box.right) : Math.round(box.left),
    tall: Math.round(box.height) >= innerHeight - 1,
    width: Math.round(box.width),
    columns: lefts.size,
    clear: rtl ? main.right <= box.left + 1 : main.left >= box.right - 1,
  };
}"""


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_rail_is_one_column_at_the_side(
    live_server,
    page: Page,
    browser: Browser,
    furnished,  # noqa: F811
    language,
):
    """With scripts and without: fixed to the inline-start edge, the window's height, every
    item in one column, the page beside it and never under it, and nothing that scrolls the
    page sideways -- 4.5rem folded to its icons until `xl`, 15rem from there (#1197)."""
    base = live_server.url
    set_language(furnished, language)
    sign_in(page, base)
    scriptless = browser.new_context(java_script_enabled=False)
    bare = scriptless.new_page()
    sign_in(bare, base)
    try:
        for shown in (page, bare):
            for width in ROW_WIDTHS:
                shown.set_viewport_size({"width": width, "height": 800})
                shown.goto(f"{base}/applications/")
                rail = shown.evaluate(THE_RAIL)
                where = f"{width}px, {language}, scripts {'on' if shown is page else 'off'}"
                assert rail["fixed"] and rail["edge"] == 0 and rail["tall"], (where, rail)
                assert rail["columns"] == 1 and rail["clear"], (where, rail)
                assert rail["width"] == (72 if width < 1280 else 240), (where, rail)
                assert not shown.evaluate(SCROLLS_SIDEWAYS)["reached"], where
    finally:
        scriptless.close()


def test_folded_each_name_is_a_tooltip_and_still_the_name(live_server, page: Page, furnished):  # noqa: F811
    """Between `md` and `xl` the words are visually hidden and each link's name is shown as a
    tooltip beside it on hover and on focus; from `xl` the words are drawn and no tooltip is."""
    base = live_server.url
    sign_in(page, base)
    page.set_viewport_size({"width": 900, "height": 800})
    page.goto(f"{base}/applications/")
    link = page.locator('[data-nav-main] a[data-nav="companies"]')
    assert link.locator(".rail-label").evaluate("el => el.getBoundingClientRect().width") <= 1
    expect(page.get_by_role("link", name="Companies")).to_have_count(1)
    link.focus()
    tip = page.locator("#rail-tip-companies")
    expect(tip).to_be_visible()
    assert "Companies" in tip.inner_text()
    assert tip.bounding_box()["x"] >= link.bounding_box()["x"] + link.bounding_box()["width"] - 1

    page.set_viewport_size({"width": 1440, "height": 800})
    page.goto(f"{base}/applications/")
    link = page.locator('[data-nav-main] a[data-nav="companies"]')
    expect(link.locator(".rail-label")).to_be_visible()
    link.focus()
    expect(page.locator("#rail-tip-companies")).to_be_hidden()


def test_nothing_on_a_page_ends_up_behind_the_bar(live_server, page: Page, furnished):  # noqa: F811
    base = live_server.url
    sign_in(page, base)
    page.set_viewport_size(PHONE)
    page.goto(f"{base}/career/")

    # The height the script measured is the height the bar has.
    height = page.locator("[data-phone-bar]").bounding_box()["height"]
    measured = page.evaluate(
        "() => getComputedStyle(document.documentElement).getPropertyValue('--bottom-bar-height')"
    )
    assert abs(float(measured.strip().removesuffix("px")) - height) <= 1, (measured, height)

    # The last line of the page scrolls clear of it.
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.locator("footer [data-powered]")).to_be_in_viewport()
    version = page.locator("footer [data-powered]").bounding_box()
    assert version["y"] + version["height"] <= bar_top(page), "the footer ends under the bar"

    # A link lying behind the bar is scrolled clear of it when focus lands on it (SC 2.4.11).
    # Set up rather than hoped for: a link somewhere off the screen is centred by the browser
    # when it takes focus, whatever the page says, so the case that needs
    # `scroll-padding-bottom` is the one already inside the window and under the bar.
    last = page.locator("main a:visible").last
    top = last.evaluate("el => el.getBoundingClientRect().top + window.scrollY")
    page.evaluate("y => window.scrollTo(0, y)", top - (PHONE["height"] - 30))
    expect(last).to_be_in_viewport()
    box = last.bounding_box()
    assert box["y"] + box["height"] > bar_top(page), "the link should start out under the bar"
    last.focus()
    expect(last).to_be_focused()
    box = last.bounding_box()
    assert box["y"] + box["height"] <= bar_top(page), "a focused link is under the bar"

    # And the failure alert sits on top of it rather than over it.
    page.evaluate(
        "() => { document.querySelector('[data-htmx-alert]').textContent = 'It failed.' }"
    )
    alert = page.locator(".page-alert")
    expect(alert).to_be_visible()
    box = alert.bounding_box()
    assert box["y"] + box["height"] <= bar_top(page), "the alert is behind the bar"


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_bar_is_a_thumbs_size_and_keeps_it_under_the_spacing_override(
    live_server,
    page: Page,
    furnished,  # noqa: F811
    language,
):

    base = live_server.url
    set_language(furnished, language)
    sign_in(page, base)

    for width in (PHONE["width"], NARROW["width"]):
        page.set_viewport_size({"width": width, "height": 740})
        page.goto(f"{base}/applications/")
        slots = page.locator(SLOTS)
        expect(slots).to_have_count(5)
        for index in range(slots.count()):
            box = slots.nth(index).bounding_box()
            assert box["width"] >= 44 and box["height"] >= 44, (width, index, box)
        assert not page.evaluate(LABELS_THAT_SPILL), width

    # The criterion's override, on a phone: every word still fits its slot, the page does not
    # scroll sideways (the bar may, in its own box), and the page still clears the bar at
    # whatever height it grew to.
    page.set_viewport_size({"width": PHONE["width"], "height": 740})
    page.goto(f"{base}/applications/")
    page.evaluate(ADOPT, TEXT_SPACING)
    # A fixed wait on purpose: the time the ResizeObserver gets to re-measure the bar into
    # `--bottom-bar-height` under the override, read below against the bar's own height.
    page.wait_for_timeout(200)
    assert not page.evaluate(LABELS_THAT_SPILL)
    assert not page.evaluate(SCROLLS_SIDEWAYS)["reached"]
    slots = page.locator(SLOTS)
    for index in range(slots.count()):
        box = slots.nth(index).bounding_box()
        assert box["width"] >= 24 and box["height"] >= 24, (index, box)
    height = page.locator("[data-phone-bar]").bounding_box()["height"]
    measured = page.evaluate(
        "() => getComputedStyle(document.documentElement).getPropertyValue('--bottom-bar-height')"
    )
    assert abs(float(measured.strip().removesuffix("px")) - height) <= 1, (measured, height)


# ------------------------------------------------------------ the bar scrolls (#912)

#: The bar as a person sees it: whether it is fixed, how many slots and rows it has, and
#: whether it is wider inside than out.
THE_BAR = """() => {
  const nav = document.querySelector('[data-phone-bar]');
  const slots = [...nav.children].filter((c) => c.getClientRects().length);
  const middles = slots.map((a) => {
    const box = a.getBoundingClientRect();
    return Math.round(box.top + box.height / 2);
  });
  return {
    fixed: getComputedStyle(nav).position === 'fixed',
    drawn: nav.getClientRects().length > 0,
    slots: slots.length,
    rows: new Set(middles).size,
    inside: nav.scrollWidth,
    outside: nav.clientWidth,
  };
}"""


@pytest.mark.parametrize("language", BAR_LANGUAGES)
def test_the_bar_is_five_slots_on_one_row_that_never_scrolls(
    live_server,
    page: Page,
    furnished,  # noqa: F811
    language,
):
    """At 320, in the longest words of the catalogues, the bar is five slots on one row and
    has nothing to scroll (#1198). #912 asked the same one row of every item and let the bar
    scroll sideways to keep it; five slots and *More* keep it without scrolling."""
    base = live_server.url
    set_language(furnished, language)
    sign_in(page, base)
    page.set_viewport_size(NARROW)
    page.goto(f"{base}/")
    bar = page.evaluate(THE_BAR)
    assert bar["fixed"] and bar["slots"] == 5 and bar["rows"] == 1, bar
    assert bar["inside"] <= bar["outside"] + 1, f"the bar scrolls in {language}: {bar}"
    assert not page.evaluate(SCROLLS_SIDEWAYS)["reached"]
    # *New* is in the middle, 68 by 48 where there is room for it.
    new = page.locator("[data-phone-bar] [data-new-menu] > button")
    expect(new).to_have_accessible_name(re.compile("."))
    page.set_viewport_size(PHONE)
    box = new.bounding_box()
    assert round(box["width"]) == 68 and round(box["height"]) == 48, box
    middle = box["x"] + box["width"] / 2
    assert abs(middle - PHONE["width"] / 2) <= 2, "New is the bar's middle"


def test_every_item_is_reachable_by_tab_and_by_a_tap(live_server, page: Page, furnished):  # noqa: F811
    """#912's promise, kept by #1198: on a phone every item is one tap away, or two through
    *More*; Tab walks the bar's slots in the order they are drawn; and the rail's list is not
    drawn, so nothing is reached twice. From `md` the rail has every item and the bar none."""
    from postulo.core import navigation

    base = live_server.url
    sign_in(page, base)
    page.set_viewport_size(PHONE)
    page.goto(f"{base}/applications/")
    expect(page.locator("[data-nav-main]")).to_be_hidden()
    bar = page.locator("[data-phone-bar]")
    shown = [key for key in navigation.DEFAULT_ORDER if bar.locator(f'a[data-nav="{key}"]').count()]
    assert sorted(shown) == sorted(navigation.DEFAULT_ORDER)

    slots = page.locator(SLOTS)
    slots.first.focus()
    for index in range(1, 5):
        page.keyboard.press("Tab")
        expect(slots.nth(index)).to_be_focused()

    more = bar.locator("[data-bar-more]")
    more.locator(":scope > button").click()
    expect(more.locator('[data-nav="companies"]')).to_be_visible()
    expect(more.get_by_role("link", name="Settings")).to_be_visible()
    expect(more.get_by_role("link", name="Help")).to_be_visible()
    more.locator('[data-nav="companies"]').click()
    expect(page).to_have_url(f"{base}/jobs/companies/")

    page.set_viewport_size({"width": 768, "height": 800})
    expect(bar).to_be_hidden()
    expect(page.locator("[data-nav-main]")).to_be_visible()


def test_new_opens_its_menu_from_the_middle_of_the_bar(live_server, page: Page, furnished):  # noqa: F811
    """The same *New* as the rail's, from the bar: its panel opens above it, inside the
    window, and goes where its rows say."""
    base = live_server.url
    sign_in(page, base)
    page.set_viewport_size(NARROW)
    page.goto(f"{base}/applications/")
    trigger = page.locator("[data-phone-bar] [data-new-menu] > button")
    trigger.click()
    panel = page.locator("[data-phone-bar] [data-new-menu] > [popover]")
    expect(panel).to_be_visible()
    box = panel.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= NARROW["width"] + 1, box
    assert box["y"] + box["height"] <= trigger.bounding_box()["y"] + 1, "above the bar"
    panel.get_by_role("menuitem", name="Company").click()
    expect(page).to_have_url(f"{base}/jobs/companies/new/")


def test_the_page_you_are_on_is_marked_by_more_than_colour(live_server, page: Page, furnished):  # noqa: F811
    """In the bar, under its *More* and in the rail: the weight and the underline as well as
    the shade, and `aria-current` for a screen reader."""
    base = live_server.url
    sign_in(page, base)
    page.set_viewport_size(PHONE)
    cues = """el => {
        const style = getComputedStyle(el);
        return {weight: Number(style.fontWeight), line: style.textDecorationLine};
    }"""

    page.goto(f"{base}/")
    here = page.locator('[data-phone-bar] > a[data-nav="dashboard"]')
    expect(here).to_have_attribute("aria-current", "page")
    marked = here.locator(".phone-bar-label").evaluate(cues)
    assert marked["weight"] >= 600 and "underline" in marked["line"], marked
    other = page.locator('[data-phone-bar] > a[data-nav="listings"] .phone-bar-label')
    other = other.evaluate(cues)
    assert other["weight"] < 600 and "underline" not in other["line"], other

    # A page under *More*: *More* in the weight, and the row inside it marked as well.
    page.goto(f"{base}/jobs/companies/")
    more = page.locator("[data-phone-bar] [data-bar-more] > button")
    assert more.evaluate(cues)["weight"] >= 600, "More holds the page"
    more.click()
    inside = page.locator('[data-bar-more] [data-nav="companies"]')
    expect(inside).to_have_attribute("aria-current", "page")
    marked = inside.evaluate(cues)
    assert marked["weight"] >= 600 and "underline" in marked["line"], marked

    # And in the rail, the same three cues (#1197).
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"{base}/jobs/companies/")
    here = page.locator('[data-nav-main] a[data-nav="companies"]')
    expect(here).to_have_attribute("aria-current", "page")
    marked = here.evaluate(cues)
    assert marked["weight"] >= 600 and "underline" in marked["line"], marked


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_bar_has_no_violations(live_server, page: Page, axe_source, furnished, scheme):  # noqa: F811
    """The accessibility walk runs at 1280, where there is no bar to read. So the bar is read
    here, at a phone's width and at 320, where it scrolls, in both themes -- on the page of
    its first item and of one further along."""
    page.emulate_media(color_scheme=scheme)
    base = live_server.url
    sign_in(page, base)
    failures = []
    for size in (PHONE, NARROW):
        page.set_viewport_size(size)
        for path in ("/applications/", "/jobs/companies/"):
            page.goto(f"{base}{path}")
            found = violations_on(page, axe_source)
            if found:
                failures.append(describe(f"{path} at {size['width']} ({scheme})", found))
    assert not failures, "\n\n".join(failures)


def test_the_bar_works_with_scripts_off(live_server, browser: Browser, furnished):  # noqa: F811
    """With nothing to measure the bar, it is still five slots on one row, the page's padding
    falls back to the stylesheet's answer, which is never less than the bar, and *More* and
    *New* open: each is a popover the browser opens by itself."""
    base = live_server.url
    context = browser.new_context(java_script_enabled=False, viewport=NARROW)
    page = context.new_page()
    try:
        sign_in(page, base)
        page.goto(f"{base}/career/")
        bar = page.evaluate(THE_BAR)
        assert bar["slots"] == 5 and bar["rows"] == 1, bar
        assert not page.evaluate(SCROLLS_SIDEWAYS)["reached"]
        padding = page.evaluate("() => parseFloat(getComputedStyle(document.body).paddingBottom)")
        assert padding >= page.locator("[data-phone-bar]").bounding_box()["height"]

        more = page.locator("[data-phone-bar] [data-bar-more]")
        more.locator(":scope > button").click()
        expect(more.locator(":scope > [popover]")).to_be_visible()
        more.locator('[data-nav="companies"]').click()
        expect(page).to_have_url(f"{base}/jobs/companies/")

        page.locator("[data-phone-bar] [data-new-menu] > button").click()
        expect(page.locator("[data-phone-bar] [data-new-menu] > [popover]")).to_be_visible()
    finally:
        context.close()


def test_the_source_link_is_the_mark_alone_on_a_phone_and_keeps_its_name(
    live_server,
    page: Page,
    furnished,  # noqa: F811
):
    """Mark and words on a laptop; on a phone the mark alone, 24 pixels and still named (#837)."""
    link = page.locator("footer [data-source]")

    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"{live_server.url}/accounts/login/")
    expect(link.locator("svg[data-brand=forgejo]")).to_be_visible()
    expect(link.get_by_text("Source code")).to_be_visible()

    page.set_viewport_size(PHONE)
    page.goto(f"{live_server.url}/accounts/login/")
    expect(link.locator("svg[data-brand=forgejo]")).to_be_visible()
    box = link.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24, box
    expect(page.locator("footer").get_by_role("link", name="Source code")).to_be_visible()
    assert link.get_attribute("title") == "Source code"


def test_the_help_link_is_the_icon_alone_on_a_phone_and_keeps_its_name(
    live_server,
    page: Page,
    furnished,  # noqa: F811
):
    """The book and the word on a laptop; on a phone the book, 24 pixels, still named (#838)."""
    link = page.locator("footer [data-help]")

    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(f"{live_server.url}/accounts/login/")
    expect(link.locator("svg[data-icon=book-text]")).to_be_visible()
    expect(link.get_by_text("Help")).to_be_visible()

    page.set_viewport_size(PHONE)
    page.goto(f"{live_server.url}/accounts/login/")
    expect(link.locator("svg[data-icon=book-text]")).to_be_visible()
    box = link.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24, box
    expect(page.locator("footer").get_by_role("link", name="Help")).to_be_visible()
