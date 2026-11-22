"""The application page records what happened without moving (#257).

`tests/test_application_swaps.py` says the server sends the right fragments. What it cannot
say is whether the page stays where it was, whether the timeline actually grew, and where
focus went when a control removed itself — three questions only a browser answers, and the
three the issue is actually about.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.signing_in import sign_in

pytestmark = pytest.mark.e2e


@pytest.fixture
def application(applicant):
    from postulo.applications.models import Application, Status
    from postulo.jobs.models import Company, JobPosting

    company = Company.objects.create(owner=applicant, name="Aperture Science")
    posting = JobPosting.objects.create(
        owner=applicant, company=company, title="Test Engineer", description="x" * 4000
    )
    return Application.objects.create(owner=applicant, posting=posting, status=Status.APPLIED)


@pytest.fixture
def reminders(applicant, application):
    from django.utils import timezone

    from postulo.applications.models import Reminder

    return [
        Reminder.objects.create(
            owner=applicant,
            application=application,
            summary=f"Chase them {number}",
            due_at=timezone.now(),
        )
        for number in range(2)
    ]


def test_recording_a_status_does_not_take_the_reader_back_to_the_top(
    page: Page, live_server, application
):
    """The failure the issue names: returned to the top of a page you were reading the
    middle of, because the answer was a fresh render of the whole thing.

    Measured from the moment the request goes out rather than from before the click, because
    Playwright scrolls an element into view before clicking it -- so a scroll set up by the
    test is undone by the test's own click, and comparing across it proves nothing. What is
    actually claimed is that *the swap* does not move the page, and that is what is read:
    the position when the request left, against the position once the swap has settled.
    """
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")
    page.evaluate(
        "document.addEventListener('htmx:beforeRequest',"
        " () => { window.__scrollAtRequest = window.scrollY; })"
    )
    page.locator("#status-card select[name=status]").select_option("interviewing")

    page.locator("#status-card").get_by_role("button", name="Record").click()
    expect(page.locator("#timeline")).to_contain_text("Interviewing")

    sent = page.evaluate("window.__scrollAtRequest")
    assert sent is not None, "no htmx request went out, so the form did a page load"
    assert page.evaluate("window.scrollY") == sent, "the swap moved the page"


def test_an_ending_and_its_reason_come_back_in_the_swapped_card(
    page: Page, live_server, application
):
    """The card is the region a status change swaps, which is why how an application ended
    is drawn in it (#239): anywhere else it would go on saying what was true before the
    button was pressed. The stage is read from the timeline, the reason from the entry."""
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")
    card = page.locator("#status-card")
    expect(card.locator("[data-ending]")).to_have_count(0)

    card.locator("select[name=status]").select_option("rejected")
    # The label names the select and the button built for it (#301): the select is the
    # form's control, and the one a value is set on.
    why = card.get_by_label("Why it ended").and_(card.locator("select"))
    why.select_option("pay")
    card.get_by_role("button", name="Record").click()

    expect(page.locator("#timeline")).to_contain_text("Why: The pay")
    expect(card.locator("[data-end-reason]")).to_have_text("The pay")
    expect(card.locator("[data-last-stage]")).to_have_text("Applied")
    # And the form under it is empty again, ready for the next thing to record.
    expect(card.get_by_label("Why it ended").and_(card.locator("select"))).to_have_value("")
    expect(card.get_by_role("combobox", name="Why it ended")).to_have_count(1)


def test_a_page_load_would_have_moved_it(page: Page, live_server, application):
    """The check on the check above: without the script the position is not kept.

    Two tests that each pass alone are how a test comes to assert something that was never
    at risk. This one fails if a swap and a page load are indistinguishable here.
    """
    page.context.add_init_script("window.htmx = undefined;")
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")
    page.locator("#status-card select[name=status]").select_option("interviewing")
    page.mouse.wheel(0, 400)
    # `mouse.wheel` does not wait for the scroll; the masthead is marked `data-scrolled` by
    # app.js once `scrollY` is past zero, so that is the page saying it has moved.
    expect(page.locator("header[data-site-header]")).to_have_attribute("data-scrolled", "")
    scrolled = page.evaluate("window.scrollY")

    page.locator("#status-card").get_by_role("button", name="Record").click()
    expect(page.locator("#timeline")).to_contain_text("Interviewing")

    # Not always exactly the top: Chromium may restore the old offset onto the new page while
    # it is still being parsed, clamped to however tall the page was then -- 40 pixels once
    # the stage bar (#1195) made the card taller. What matters is that it was not kept.
    assert scrolled > 0 and page.evaluate("window.scrollY") < scrolled / 2, (
        "a reload does not keep the position"
    )


def test_an_entry_appears_in_the_timeline_and_the_form_empties(
    page: Page, live_server, application
):
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")
    page.locator("#event-form input[name=summary]").fill("Spoke to the recruiter")

    page.locator("#event-form").get_by_role("button", name="Add entry").click()

    expect(page.locator("#timeline")).to_contain_text("Spoke to the recruiter")
    expect(page.locator("#event-form input[name=summary]")).to_have_value("")


def test_ticking_a_reminder_hands_focus_to_the_next_one(page: Page, live_server, reminders):
    """#227's rule, and the reminder tick is exactly its shape: the control removes itself.

    Without this the next Tab starts again at the skip link, which for somebody working
    through a list by keyboard is the whole list over again.
    """
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{reminders[0].application.get_absolute_url()}")
    # The ticks, not every button in the block: since #238 each row also carries a menu
    # with *Put off until tomorrow* and *next week* in it, and those are not what swaps.
    ticks = page.locator("#reminders button.btn[data-focus-after]")
    expect(ticks).to_have_count(2)

    ticks.first.click()

    expect(ticks).to_have_count(1)
    # `to_be_focused` retries, which is what this needs: focus is handed over when the swap
    # *settles*, a beat after the markup arrives, so reading `activeElement` straight after
    # the text appears reads it too early and calls it lost when it was not yet given.
    # It is also the only way to wait for it here -- the content security policy forbids
    # `unsafe-eval`, and `wait_for_function` evaluates its predicate as a string.
    expect(ticks.first).to_be_focused()


def test_ticking_the_last_reminder_lands_on_the_region_rather_than_nowhere(
    page: Page, live_server, application, applicant
):
    from django.utils import timezone

    from postulo.applications.models import Reminder

    Reminder.objects.create(
        owner=applicant, application=application, summary="The only one", due_at=timezone.now()
    )
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")

    page.locator("#reminders button").first.click()

    expect(page.locator("#reminders")).to_contain_text("None outstanding")
    expect(page.locator("#reminders")).to_be_focused()


def test_putting_a_reminder_off_keeps_focus_on_its_actions_trigger(
    page: Page, live_server, reminders
):
    """#520: the menu item that was pressed is swapped away with its row; htmx restores
    focus only to an id, so without a named landing it fell to `<body>`."""
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{reminders[0].application.get_absolute_url()}")
    trigger = page.locator(f"#reminder-{reminders[0].pk}-actions")
    trigger.focus()
    page.keyboard.press("Enter")
    page.locator(f"#reminder-{reminders[0].pk}-actions + [popover]").get_by_role(
        "menuitem", name="Put off until tomorrow"
    ).focus()
    page.keyboard.press("Enter")

    expect(page.locator(f"#reminder-{reminders[0].pk}-actions")).to_be_focused()


def test_with_no_script_the_page_still_works(page: Page, live_server, application, context):
    """The standing rule (#134, #136). An `hx-post` on a real form is progressive by
    construction, and this is the test that keeps it so."""
    context.add_init_script("window.htmx = undefined;")
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")
    page.locator("#status-card select[name=status]").select_option("offer")

    page.locator("#status-card").get_by_role("button", name="Record").click()

    expect(page.locator("#timeline")).to_contain_text("Offer")
    application.refresh_from_db()
    assert application.status == "offer"
