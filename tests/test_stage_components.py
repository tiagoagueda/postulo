"""The stage chip and the stage bar (#1195).

Every Bold screen draws an application's stage the same two ways, and both read the
grouping in `postulo.applications.stages`:

* **the chip**, `<c-stage-chip>`, is the status's own words on its stage's colours. It
  replaced the ad hoc status badges, so it says what they said;
* **the bar**, `<c-stage-bar>`, in its *progress* form for one application -- stages reached
  filled, the current one marked `aria-current="step"`, each with when it was entered, and
  an ended one grey after the last stage reached with an Ended step carrying the reason --
  and its *proportion* form for a set of them, whose text alternative says every stage and
  its count.

What is held besides: the progress form reads the timeline once at most, and nothing when
the entries are already in hand.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest
from django.db import connection
from django.template import Context, engines
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from postulo.applications import stage_bar
from postulo.applications.models import Application, EndReason, Status
from postulo.applications.services import change_status
from postulo.jobs.models import Company, JobPosting

pytestmark = pytest.mark.django_db


def render(source: str, **context) -> str:
    return engines["django"].engine.from_string(source).render(Context(context))


@pytest.fixture
def company(user):
    return Company.objects.create(owner=user, name="Aperture Science")


def an_application(owner, company, *through, title="Test Engineer") -> Application:
    """An application recorded as a draft and moved through ``through`` (status, days ago)."""
    posting = JobPosting.objects.create(owner=owner, company=company, title=title)
    application = Application.objects.create(owner=owner, posting=posting, status=Status.DRAFT)
    for status, ago, *reason in through:
        change_status(
            application,
            status,
            occurred_at=timezone.now() - dt.timedelta(days=ago),
            end_reason=reason[0] if reason else "",
        )
    return Application.objects.get(pk=application.pk)


def steps_of(html: str) -> list[tuple[str, str]]:
    return re.findall(r'class="stage-step" data-stage="(\w+)" data-state="(\w+)"', html)


# --------------------------------------------------------------------------- the chip


@pytest.mark.parametrize(
    ("status", "stage"),
    [
        (Status.DRAFT, "draft"),
        (Status.ACKNOWLEDGED, "applied"),
        (Status.ASSESSMENT, "interviewing"),
        (Status.ACCEPTED, "offer"),
        (Status.GHOSTED, "ended"),
    ],
)
def test_a_chip_says_the_status_in_its_stages_colours(status, stage):
    html = render('{% cotton stage-chip :status="status" / %}', status=status)
    label = dict(Status.choices)[status]
    assert f'data-stage="{stage}"' in html
    assert f'data-status="{status}"' in html
    assert f">{label}</span>" in html, "the words are the status's own, as the badge's were"


def test_a_chip_takes_the_words_it_is_given():
    html = render('{% cotton stage-chip status="offer" label="Offered!" / %}')
    assert ">Offered!</span>" in html


def test_the_old_status_badge_is_gone_and_the_pages_draw_the_chip(client, user, company):
    application = an_application(user, company, (Status.APPLIED, 3))
    client.force_login(user)
    for url in (
        application.get_absolute_url(),
        reverse("applications:list"),
        application.posting.get_absolute_url(),
        company.get_absolute_url(),
    ):
        html = client.get(url).content.decode()
        assert 'class="stage-chip" data-stage="applied" data-status="applied">Applied<' in html, url


# ------------------------------------------------------------------ the progress form


def test_progress_fills_what_was_reached_and_rings_where_it_stands(user, company):
    application = an_application(
        user, company, (Status.APPLIED, 30), (Status.ACKNOWLEDGED, 25), (Status.SCREENING, 20)
    )
    html = render('{% cotton stage-bar :application="application" / %}', application=application)

    assert 'aria-label="Stages"' in html
    assert steps_of(html) == [
        ("draft", "reached"),
        ("applied", "reached"),
        ("screening", "current"),
        ("interviewing", "ahead"),
        ("offer", "ahead"),
    ], "a live application draws no Ended step"
    assert html.count('aria-current="step"') == 1
    assert re.search(r'data-stage="screening" data-state="current" aria-current="step"', html)
    assert "since " in html and "not reached" in html


def test_progress_dates_each_stage_from_when_it_was_entered(user, company):
    application = an_application(
        user, company, (Status.APPLIED, 30), (Status.ACKNOWLEDGED, 25), (Status.INTERVIEWING, 10)
    )
    steps = {step.stage: step for step in stage_bar.progress(application)}

    def day(step):
        return timezone.localdate(step.at)

    today = timezone.localdate()
    assert day(steps["applied"]) == today - dt.timedelta(days=30), "Acknowledged enters nothing"
    assert day(steps["interviewing"]) == today - dt.timedelta(days=10)
    assert steps["screening"].state == "reached" and steps["screening"].at is None, "passed over"
    assert steps["offer"].at is None


def test_progress_of_a_draft_counts_from_when_it_was_recorded(user, company):
    application = an_application(user, company)
    (draft, *rest) = stage_bar.progress(application)
    assert draft.state == "current" and draft.at == application.created_at
    assert {step.state for step in rest} == {"ahead"}


def test_an_ended_bar_is_grey_after_the_last_stage_and_ends_with_the_reason(user, company):
    application = an_application(
        user,
        company,
        (Status.APPLIED, 30),
        (Status.INTERVIEWING, 20),
        (Status.REJECTED, 5, EndReason.choices[0][0]),
    )
    html = render('{% cotton stage-bar :application="application" / %}', application=application)

    assert steps_of(html) == [
        ("draft", "reached"),
        ("applied", "reached"),
        ("screening", "reached"),
        ("interviewing", "reached"),
        ("offer", "ahead"),
        ("ended", "current"),
    ]
    ended = html[html.index('data-stage="ended"') :]
    assert 'aria-current="step"' in ended
    assert ">Rejected</span>" in ended, "the Ended step says what it ended as"
    assert f'class="stage-step-note">{EndReason.choices[0][1]}</span>' in ended


def test_an_ending_with_no_reason_and_no_known_stage_still_draws(user, company):
    posting = JobPosting.objects.create(owner=user, company=company, title="Imported")
    application = Application.objects.create(owner=user, posting=posting, status=Status.GHOSTED)
    steps = stage_bar.progress(application)
    assert [step.state for step in steps] == ["ahead"] * 5 + ["current"]
    assert steps[-1].label == "Ghosted" and steps[-1].note == ""


def test_progress_asks_once_and_not_at_all_when_the_entries_are_in_hand(user, company):
    application = an_application(user, company, (Status.APPLIED, 3), (Status.SCREENING, 1))
    with CaptureQueriesContext(connection) as asked:
        stage_bar.progress(application)
    assert len(asked) == 1

    loaded = Application.objects.with_status_log().get(pk=application.pk)
    with CaptureQueriesContext(connection) as asked:
        stage_bar.progress(loaded)
    assert len(asked) == 0


def test_the_application_page_draws_the_bar_without_another_query(client, user, company):
    application = an_application(user, company, (Status.APPLIED, 3), (Status.SCREENING, 1))
    client.force_login(user)
    html = client.get(application.get_absolute_url()).content.decode()
    assert 'data-form="progress"' in html
    with CaptureQueriesContext(connection) as asked:
        client.get(application.get_absolute_url())
    rows = 'SELECT "applications_applicationevent"."id"'
    assert len([q for q in asked if q["sql"].startswith(rows)]) == 1, (
        "the timeline is read once, and the bar reads the same rows"
    )


def test_the_status_card_swap_carries_the_bar(client, user, company):
    application = an_application(user, company, (Status.APPLIED, 3))
    client.force_login(user)
    response = client.post(
        reverse("applications:status", args=[application.pk]),
        {"status": Status.SCREENING},
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="status-card",
    )
    html = response.content.decode()
    assert re.search(r'data-stage="screening" data-state="current" aria-current="step"', html)


# ---------------------------------------------------------------- the proportion form


def test_proportion_says_every_stage_and_its_count():
    counts = {"draft": 3, "applied": 3, "screening": 1, "interviewing": 3, "offer": 1, "ended": 16}
    html = render('{% cotton stage-bar :counts="counts" label="Pipeline" / %}', counts=counts)
    assert 'role="img"' in html
    assert (
        'aria-label="Pipeline: Draft 3, Applied 3, Screening 1, Interviewing 3, Offer 1, Ended 16"'
        in html
    )
    assert 'data-form="proportion"' in html
    assert re.search(r'class="stage-segment grow-59" data-stage="ended" data-apart', html), (
        "Ended is as wide as its share and stands apart"
    )
    assert 'class="stage-segment grow-4" data-stage="screening"' in html
    assert 'class="stage-legend" aria-hidden="true"' in html


def test_proportion_gathers_statuses_and_leaves_out_empty_segments():
    bar = stage_bar.proportion({"applied": 1, "acknowledged": 2, "rejected": 1, "withdrawn": 1})
    assert [(s.stage, s.count) for s in bar["segments"]] == [
        ("draft", 0),
        ("applied", 3),
        ("screening", 0),
        ("interviewing", 0),
        ("offer", 0),
        ("ended", 2),
    ]
    assert bar["summary"] == (
        "Draft 0, Applied 3, Screening 0, Interviewing 0, Offer 0, Ended 2"
    ), "a stage with none is still said"

    html = render('{% cotton stage-bar :counts="counts" :legend="False" / %}', counts={"offer": 2})
    assert html.count('class="stage-segment') == 1
    assert "data-apart" not in html, "nothing to stand apart from"
    assert "stage-legend" not in html


def test_proportion_of_nothing_is_an_empty_track():
    html = render('{% cotton stage-bar :counts="counts" / %}', counts=None)
    assert 'data-stage=""' in html
    assert 'aria-label="Draft 0, Applied 0, Screening 0, Interviewing 0, Offer 0, Ended 0"' in html


def test_proportion_takes_a_companys_stage_counts(user, company):
    an_application(user, company, (Status.APPLIED, 3))
    an_application(user, company, (Status.REJECTED, 1), title="Other")
    counts = Company.objects.with_furthest_stage(user).get(pk=company.pk).stage_counts
    bar = stage_bar.proportion(counts, "Aperture Science")
    assert bar["summary"].startswith("Aperture Science: Draft 0, Applied 1,")
    assert bar["summary"].endswith("Ended 1")


# ------------------------------------------------------------------------ the gallery


def test_the_design_gallery_shows_both(client):
    from django.contrib.auth import get_user_model

    staff = get_user_model().objects.create_user(
        email="admin@example.org",
        password="a-fairly-long-password-42",
        username="admin-one",
        is_staff=True,
        is_superuser=True,
    )
    client.force_login(staff)
    html = client.get(reverse("server:design")).content.decode()
    assert 'class="stage-chip"' in html
    assert 'data-form="progress"' in html and 'data-form="proportion"' in html
