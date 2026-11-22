"""*Jump to anything*, the command bar, in a browser (#1199).

Ctrl K, "/" and the button open a modal dialog whose box is a combobox: the arrows move
through the listbox, Enter acts on the chosen row, Escape closes it and the focus goes back
where it was. No key is taken from somebody typing in a field, "/" honours the switch that
turns single keys off (WCAG 2.1.4), and with scripts off the button is a link to the search
page. axe passes with the bar open, in both themes, both directions and on a phone, where
the button is a 44-pixel icon.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.e2e.signing_in import sign_in

from .test_accessibility import axe_source, describe, violations_on  # noqa: F401
from .test_reflow import SCROLLS_SIDEWAYS

pytestmark = pytest.mark.e2e

PHONE = {"width": 320, "height": 640}


@pytest.fixture
def records(applicant):
    from postulo.applications.models import Application, Status
    from postulo.jobs.models import Company, JobPosting

    aperture = Company.objects.create(owner=applicant, name="Aperture Science")
    posting = JobPosting.objects.create(owner=applicant, company=aperture, title="Portal Engineer")
    Application.objects.create(owner=applicant, posting=posting, status=Status.APPLIED)
    return aperture


def the_bar(page: Page):
    return page.get_by_role("dialog", name="Jump to anything")


def the_box(page: Page):
    return page.get_by_role("combobox", name="Jump to anything")


def chosen(page: Page) -> str:
    return page.evaluate(
        "() => { const id = document.getElementById('command-q')"
        ".getAttribute('aria-activedescendant'); return id ? document.getElementById(id)"
        ".textContent.replace(/\\s+/g, ' ').trim() : '' }"
    )


def test_ctrl_k_opens_the_bar_and_escape_gives_the_focus_back(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    link = page.locator("main a").first
    link.focus()

    page.keyboard.press("Control+k")
    expect(the_bar(page)).to_have_attribute("open", "")
    expect(the_box(page)).to_be_focused()
    expect(page.get_by_role("listbox", name="Jump to anything")).to_be_visible()
    expect(page.get_by_role("option", name="New application")).to_be_visible()

    page.keyboard.press("Escape")
    expect(the_box(page)).to_be_hidden()
    expect(link).to_be_focused()

    page.keyboard.press("Meta+k")
    expect(the_box(page)).to_be_focused()
    page.keyboard.press("Escape")


def test_the_button_opens_it_and_takes_the_focus_back(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    button = page.get_by_role("button", name="Jump to anything")
    expect(button).to_have_attribute("aria-haspopup", "dialog")
    button.click()
    expect(the_box(page)).to_be_focused()
    expect(page).to_have_url(f"{live_server.url}/")
    page.get_by_role("button", name="Cancel").click()
    expect(the_box(page)).to_be_hidden()
    expect(button).to_be_focused()

    button.focus()
    page.keyboard.press("Enter")
    expect(the_box(page)).to_be_focused()
    page.keyboard.press("Escape")
    expect(button).to_be_focused()


def test_the_arrows_move_and_enter_goes_there(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    page.keyboard.press("Control+k")
    the_box(page).press_sequentially("settings")
    expect(page.get_by_role("option", name="New application")).to_be_hidden()
    expect(page.get_by_role("option", name=re.compile("^Appearance"))).to_be_visible()
    # Typing chooses the first row that matches.
    assert chosen(page).startswith("Appearance")

    page.keyboard.press("ArrowDown")
    assert chosen(page).startswith("Accessibility")
    expect(page.get_by_role("option", name=re.compile("^Accessibility"))).to_have_attribute(
        "aria-selected", "true"
    )
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    # Round from the first to the last.
    assert chosen(page) and not chosen(page).startswith("Appearance")
    page.keyboard.press("ArrowDown")
    assert chosen(page).startswith("Appearance")

    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{live_server.url}/settings/appearance/")


def test_a_record_is_found_as_it_is_typed(page: Page, live_server, records):
    sign_in(page, live_server.url)
    page.keyboard.press("Control+k")
    the_box(page).press_sequentially("aperture")
    record = page.get_by_role("option", name=re.compile("Aperture Science"))
    expect(record.first).to_be_visible()
    expect(page.get_by_role("group", name="Companies")).to_be_visible()
    expect(page.locator("[data-command-status]")).to_contain_text("aperture")
    expect(page.get_by_role("option", name=re.compile("All results for"))).to_be_visible()
    page.wait_for_function(
        "() => document.getElementById('command-q').getAttribute('aria-activedescendant')"
        "?.startsWith('jump-')"
    )

    page.get_by_role("option", name=re.compile("All results for")).click()
    expect(page).to_have_url(f"{live_server.url}/search/?q=aperture")


def test_enter_with_nothing_chosen_is_a_plain_search(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    page.keyboard.press("Control+k")
    the_box(page).press_sequentially("zz")
    expect(page.locator("#command-list [data-command-static]:not([hidden])")).to_have_count(0)
    # Before or after the records answer, there is nothing to choose but the whole search.
    page.wait_for_function("() => document.getElementById('jump-all')")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page).to_have_url(f"{live_server.url}/search/?q=zz")


def test_switching_the_theme_from_the_bar(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}/jobs/industries/")
    page.keyboard.press("Control+k")
    the_box(page).press_sequentially("dark theme")
    expect(page.get_by_role("option", name="Switch to the dark theme")).to_have_attribute(
        "aria-selected", "true"
    )
    page.keyboard.press("Enter")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page).to_have_url(f"{live_server.url}/jobs/industries/")


def test_no_key_is_taken_from_somebody_typing(page: Page, live_server, applicant):
    sign_in(page, live_server.url, "/settings/account/")
    field = page.locator("main input[type=text]").first
    field.fill("")
    field.press_sequentially("a/b")
    expect(field).to_have_value("a/b")
    expect(the_box(page)).to_be_hidden()

    # Ctrl K has a modifier, types nothing, and opens the bar from a field too.
    field.press("Control+k")
    expect(the_box(page)).to_be_focused()
    page.keyboard.press("Escape")
    expect(field).to_be_focused()
    expect(field).to_have_value("a/b")


def test_the_slash_key_opens_it_unless_single_keys_are_off(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    page.locator("body").press("/")
    expect(the_box(page)).to_be_focused()
    page.keyboard.press("Escape")

    page.goto(f"{live_server.url}/settings/accessibility/")
    page.locator("#id_keyboard_shortcuts").uncheck()
    page.get_by_role("button", name="Save").click()
    page.goto(f"{live_server.url}/")
    page.locator("body").press("/")
    expect(the_box(page)).to_be_hidden()
    page.keyboard.press("Control+k")
    expect(the_box(page)).to_be_focused()


def test_on_a_table_page_ctrl_k_opens_the_bar_and_slash_the_tables_box(
    page: Page, live_server, records
):
    sign_in(page, live_server.url, "/jobs/companies/")
    page.locator("body").press("/")
    expect(page.locator("#site-search")).to_be_focused()
    page.locator("body").click(position={"x": 5, "y": 300})
    page.keyboard.press("Control+k")
    expect(the_box(page)).to_be_focused()


def test_on_a_phone_the_icon_opens_the_bar(page: Page, live_server, applicant):
    sign_in(page, live_server.url)
    page.set_viewport_size(PHONE)
    page.goto(f"{live_server.url}/")
    button = page.get_by_role("button", name="Jump to anything")
    box = button.bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    button.click()
    expect(the_box(page)).to_be_focused()
    # 16 pixels at least, or iOS zooms the page when the field takes the focus.
    assert the_box(page).evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16
    assert not page.evaluate(SCROLLS_SIDEWAYS)["reached"]
    page.keyboard.press("Escape")
    expect(button).to_be_focused()


def test_with_scripts_off_the_button_is_a_link_to_the_search_page(
    browser: Browser, live_server, applicant
):
    base = live_server.url
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    try:
        sign_in(page, base)
        link = page.get_by_role("link", name="Jump to anything")
        expect(link).to_be_visible()
        expect(page.locator("#command-bar")).to_be_hidden()
        link.click()
        expect(page).to_have_url(f"{base}/search/")
        page.locator("#search-q").fill("aperture")
        page.locator("#search-q").press("Enter")
        expect(page).to_have_url(f"{base}/search/?q=aperture")
    finally:
        context.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("direction", ["ltr", "rtl"])
def test_the_open_bar_passes_axe(
    live_server,
    page: Page,
    axe_source,  # noqa: F811
    records,
    scheme,
    direction,
):
    page.emulate_media(color_scheme=scheme)
    sign_in(page, live_server.url)
    if direction == "rtl":
        page.evaluate("document.documentElement.dir = 'rtl'")
    found = violations_on(page, axe_source)
    assert not found, describe(f"the closed bar ({scheme}, {direction})", found)
    page.keyboard.press("Control+k")
    the_box(page).press_sequentially("aperture")
    expect(page.get_by_role("option", name=re.compile("Aperture Science")).first).to_be_visible()
    page.keyboard.press("ArrowDown")
    found = violations_on(page, axe_source)
    assert not found, describe(f"the open bar ({scheme}, {direction})", found)


def test_the_open_bar_passes_axe_on_a_phone(live_server, page: Page, axe_source, applicant):  # noqa: F811
    sign_in(page, live_server.url)
    page.set_viewport_size(PHONE)
    page.goto(f"{live_server.url}/")
    page.get_by_role("button", name="Jump to anything").click()
    expect(the_box(page)).to_be_focused()
    assert not page.evaluate(SCROLLS_SIDEWAYS)["reached"]
    found = violations_on(page, axe_source)
    assert not found, describe("the open bar on a phone", found)
