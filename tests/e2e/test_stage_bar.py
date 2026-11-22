"""The stage chip and the stage bar in a real browser (#1195).

What the server draws is in `tests/test_stage_components.py`. What needs a browser is what
assistive technology is told -- the list of stages and the step marked current, the
proportion bar's name -- and how they hold up: on a phone and a desk, in both themes, right
to left, and under forced colours, where the segments keep a border and the words stay.
"""

from __future__ import annotations

import datetime as dt

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.signing_in import sign_in
from tests.e2e.test_accessibility import AXE, describe, violations_on

pytestmark = pytest.mark.e2e


def an_application(applicant, *through):
    from django.utils import timezone

    from postulo.applications.models import Application, Status
    from postulo.applications.services import change_status
    from postulo.jobs.models import Company, JobPosting

    company = Company.objects.create(owner=applicant, name="Aperture Science")
    posting = JobPosting.objects.create(owner=applicant, company=company, title="Test Engineer")
    application = Application.objects.create(owner=applicant, posting=posting, status=Status.DRAFT)
    for status, ago, *reason in through:
        change_status(
            application,
            status,
            occurred_at=timezone.now() - dt.timedelta(days=ago),
            end_reason=reason[0] if reason else "",
        )
    return application


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width,height", [(390, 844), (1280, 900)])
def test_the_progress_bar_names_its_stages_and_the_current_step(
    page: Page, live_server, applicant, scheme, width, height
):
    application = an_application(applicant, ("applied", 20), ("screening", 10))
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": height})
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")

    stages = page.get_by_role("list", name="Stages")
    expect(stages).to_be_visible()
    expect(stages.get_by_role("listitem")).to_have_count(5)
    current = stages.locator('[aria-current="step"]')
    expect(current).to_have_count(1)
    expect(current).to_contain_text("Screening")
    expect(current).to_contain_text("since")
    expect(stages.get_by_role("listitem").last).to_contain_text("not reached")

    chip = page.locator('.stage-chip[data-status="screening"]').first
    expect(chip).to_have_text("Screening")

    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 0, f"the page scrolls sideways by {overflow}px at {width}"
    if not AXE.is_file():
        pytest.skip("axe-core is not installed; run npm ci")
    found = violations_on(page, AXE.read_text(encoding="utf-8"))
    assert not found, describe(f"the application page at {width} ({scheme})", found)


def test_an_ended_bar_closes_on_the_reason(page: Page, live_server, applicant):
    from postulo.applications.models import EndReason

    reason, said = EndReason.choices[0]
    application = an_application(applicant, ("applied", 20), ("rejected", 3, reason))
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")

    stages = page.get_by_role("list", name="Stages")
    expect(stages.get_by_role("listitem")).to_have_count(6)
    current = stages.locator('[aria-current="step"]')
    expect(current).to_contain_text("Rejected")
    expect(current).to_contain_text(str(said))
    expect(stages.locator('[data-stage="offer"]')).to_have_attribute("data-state", "ahead")


def test_under_forced_colours_the_segments_keep_a_border_and_the_words(
    page: Page, live_server, applicant
):
    application = an_application(applicant, ("applied", 20), ("interviewing", 10))
    page.emulate_media(forced_colors="active")
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")

    stages = page.get_by_role("list", name="Stages")
    for stage in ("draft", "interviewing", "offer"):
        segment = stages.locator(f'[data-stage="{stage}"] .stage-segment')
        width = segment.evaluate("el => getComputedStyle(el).borderTopWidth")
        assert width == "1px", f"the {stage} segment has no border under forced colours"
    expect(stages.locator('[aria-current="step"]')).to_contain_text("Interviewing")


def test_right_to_left_the_bar_starts_on_the_right(page: Page, live_server, applicant):
    application = an_application(applicant, ("applied", 20))
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}{application.get_absolute_url()}")
    page.evaluate("document.documentElement.dir = 'rtl'")

    stages = page.get_by_role("list", name="Stages")
    first = stages.locator('[data-stage="draft"]').bounding_box()
    last = stages.locator('[data-stage="offer"]').bounding_box()
    assert first["x"] > last["x"], "Draft is drawn at the start, which is the right"


def test_the_proportion_bar_says_every_stage_and_its_count(page: Page, live_server, applicant):
    applicant.is_staff = applicant.is_superuser = True
    applicant.save()
    sign_in(page, live_server.url)
    page.goto(f"{live_server.url}/server/design/")

    bar = page.get_by_role(
        "img",
        name="Pipeline: Draft 3, Applied 6, Screening 1, Interviewing 3, Offer 1, Ended 16",
    )
    expect(bar).to_be_visible()
    ended = bar.locator('[data-stage="ended"]').bounding_box()
    offer = bar.locator('[data-stage="offer"]').bounding_box()
    assert ended["x"] - (offer["x"] + offer["width"]) >= 8, "Ended stands apart after a gap"
    expect(page.locator(".stage-chip[data-status='acknowledged']")).to_have_attribute(
        "data-stage", "applied"
    )
