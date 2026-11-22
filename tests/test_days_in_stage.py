"""How long an application has been in its stage, read from its timeline (#1200).

The six stages are written down once, in `postulo.applications.stages`, and held here too:
every status is in exactly one, they are drawn in the order the pipeline reads, and an
ended application ranks below every live one.

*Days in stage* is `ApplicationQuerySet.with_stage_entered`, which annotates
``stage_entered_at`` -- the newest timeline entry that moved the application into its stage
from another -- and the ``days_in_stage`` filter, which counts calendar days to it where the
person is. What is held:

* **moving within a stage is not entering it**: *Applied* to *Acknowledged*, *Interviewing*
  to *Assessment*;
* **back and forth** counts from the move back;
* **same-day changes** count from the last of them, and are zero days;
* **a reason learnt after an ending** is an entry from a status to itself, and starts nothing;
* **no history** -- created at its status, imported, or a row the log never saw move --
  counts from when it was recorded;
* **the person's time zone** decides the day;
* **the board** reads it in the query it already makes: the count does not grow with the cards.
"""

from __future__ import annotations

import datetime as dt
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from postulo.applications import stages
from postulo.applications.models import END_STATUSES, Application, Status
from postulo.applications.services import change_status, create_application
from postulo.applications.stages import Stage
from postulo.core.templatetags.postulo import days_in_stage
from postulo.jobs.models import Company, JobPosting

pytestmark = pytest.mark.django_db

LIST = "applications:list"


@pytest.fixture
def company(user):
    return Company.objects.create(owner=user, name="Aperture Science")


def days_ago(days: float) -> dt.datetime:
    return timezone.now() - dt.timedelta(days=days)


def an_application(owner, company, status=Status.DRAFT, title="Test Engineer") -> Application:
    posting = JobPosting.objects.create(owner=owner, company=company, title=title)
    return Application.objects.create(owner=owner, posting=posting, status=status)


def moved(application, *steps) -> Application:
    """``application`` moved through ``steps``, each a status and how many days ago."""
    for status, ago in steps:
        change_status(application, status, occurred_at=days_ago(ago))
    return application


def entered(application) -> dt.datetime:
    return Application.objects.with_stage_entered().get(pk=application.pk).stage_entered_at


# ------------------------------------------------------------------------ the six stages


def test_every_status_is_in_exactly_one_stage():
    assert set(stages.STAGE_OF_STATUS) == set(Status.values)
    gathered = [status for stage in Stage for status in stages.statuses(stage)]
    assert sorted(gathered) == sorted(Status.values), "no status in two stages, none in none"


def test_the_stages_are_the_six_the_redesign_draws_in_its_order():
    assert list(Stage.values) == ["draft", "applied", "screening", "interviewing", "offer", "ended"]
    assert stages.statuses(Stage.APPLIED) == [Status.APPLIED, Status.ACKNOWLEDGED]
    assert stages.statuses(Stage.INTERVIEWING) == [Status.INTERVIEWING, Status.ASSESSMENT]
    assert stages.statuses(Stage.OFFER) == [Status.OFFER, Status.ACCEPTED]


def test_ended_is_the_endings_nobody_won():
    assert set(stages.statuses(Stage.ENDED)) == END_STATUSES


def test_an_ended_stage_ranks_below_every_live_one():
    live = [stage for stage in Stage if stage != Stage.ENDED]
    assert all(stages.RANK[Stage.ENDED] < stages.RANK[stage] for stage in live)
    assert [stages.RANK[stage] for stage in live] == sorted(stages.RANK[stage] for stage in live)
    assert stages.NO_APPLICATION_RANK < stages.RANK[Stage.ENDED]
    assert stages.stage_of_rank(stages.NO_APPLICATION_RANK) == ""
    assert all(stages.stage_of_rank(stages.RANK[stage]) == stage for stage in Stage)


def test_the_stage_in_sql_is_the_stage_in_python(user, company):
    for status in Status.values:
        an_application(user, company, status=status, title=status)
    for application in Application.objects.with_stage():
        assert application.stage == stages.of(application.status)


# ------------------------------------------------------------------- entering a stage


def test_it_counts_from_the_move_into_its_stage(user, company):
    application = moved(an_application(user, company), (Status.APPLIED, 9))
    assert entered(application) == application.events.get(to_status=Status.APPLIED).occurred_at


def test_a_move_within_a_stage_is_not_entering_it(user, company):
    application = moved(
        an_application(user, company),
        (Status.APPLIED, 20),
        (Status.ACKNOWLEDGED, 12),
    )
    assert days_in_stage(entered(application)) == 20

    interviewing = moved(
        an_application(user, company, title="Second"),
        (Status.APPLIED, 30),
        (Status.INTERVIEWING, 15),
        (Status.ASSESSMENT, 10),
        (Status.INTERVIEWING, 5),
    )
    assert days_in_stage(entered(interviewing)) == 15


def test_back_and_forth_counts_from_the_move_back(user, company):
    application = moved(
        an_application(user, company),
        (Status.APPLIED, 30),
        (Status.SCREENING, 20),
        (Status.APPLIED, 6),
    )
    assert days_in_stage(entered(application)) == 6

    reopened = moved(
        an_application(user, company, title="Reopened"),
        (Status.APPLIED, 40),
        (Status.REJECTED, 30),
        (Status.SCREENING, 3),
    )
    assert days_in_stage(entered(reopened)) == 3, "a company that came back weeks later"


def test_same_day_changes_count_from_the_last_and_are_zero_days(user, company):
    morning = timezone.now().replace(hour=9, minute=0, second=0, microsecond=0)
    application = an_application(user, company)
    change_status(application, Status.APPLIED, occurred_at=morning)
    change_status(application, Status.SCREENING, occurred_at=morning + dt.timedelta(hours=1))
    change_status(application, Status.INTERVIEWING, occurred_at=morning + dt.timedelta(hours=2))

    assert entered(application) == morning + dt.timedelta(hours=2)
    assert days_in_stage(entered(application), timezone.localdate(morning)) == 0


def test_changes_at_the_same_moment_are_read_in_the_order_they_were_written(user, company):
    moment = days_ago(4)
    application = an_application(user, company)
    for status in (Status.APPLIED, Status.SCREENING, Status.APPLIED):
        change_status(application, status, occurred_at=moment)

    assert entered(application) == moment
    newest = application.events.filter(to_status=Status.APPLIED).order_by("-pk").first()
    assert newest.from_status == Status.SCREENING


def test_a_reason_learnt_after_the_ending_starts_nothing(user, company):
    application = moved(an_application(user, company), (Status.APPLIED, 30), (Status.REJECTED, 8))
    change_status(application, Status.REJECTED, end_reason="pay", occurred_at=days_ago(1))

    assert days_in_stage(entered(application)) == 8


def test_an_ending_after_another_ending_is_still_the_ended_stage(user, company):
    application = moved(an_application(user, company), (Status.APPLIED, 30), (Status.GHOSTED, 10))
    change_status(application, Status.REJECTED, occurred_at=days_ago(2))

    assert days_in_stage(entered(application)) == 10


# --------------------------------------------------------------------- with no history


def test_created_at_its_status_counts_from_when_it_was_recorded(user, company):
    application = an_application(user, company, status=Status.SCREENING)
    Application.objects.filter(pk=application.pk).update(created_at=days_ago(11))

    assert not application.events.exists()
    assert days_in_stage(entered(application)) == 11


def test_a_draft_counts_from_when_it_was_recorded(user, company):
    application = create_application(
        user,
        company=company,
        posting_data={"title": "Draft only"},
        application_data={"status": Status.DRAFT},
    )
    assert entered(application) == Application.objects.get(pk=application.pk).created_at


def test_an_application_recorded_as_sent_counts_from_the_date_given(user, company):
    """What `create_application` writes: a move from *Draft* on the date it was sent."""
    application = create_application(
        user,
        company=company,
        posting_data={"title": "Imported"},
        application_data={"status": Status.APPLIED},
        applied_at=days_ago(45),
    )
    assert days_in_stage(entered(application)) == 45


def test_an_imported_row_the_log_never_saw_move_counts_from_when_it_was_recorded(user, company):
    """A row whose status moved without an entry -- a restore, a migration -- is not read
    off an older entry into some other stage."""
    application = moved(an_application(user, company), (Status.APPLIED, 30))
    Application.objects.filter(pk=application.pk).update(
        status=Status.OFFER, created_at=days_ago(50)
    )
    assert days_in_stage(entered(application)) == 50


def test_it_composes_and_annotates_once(user, company):
    moved(an_application(user, company), (Status.APPLIED, 3))
    queryset = Application.objects.for_user(user).with_stage_entered().with_stage_entered()
    assert queryset.with_display_data().with_activity().get().stage_entered_at is not None


# --------------------------------------------------------------------------- the filter


def test_days_are_counted_in_the_persons_time_zone():
    late = dt.datetime(2026, 3, 9, 23, 30, tzinfo=dt.UTC)
    with timezone.override(zoneinfo.ZoneInfo("Europe/Lisbon")):
        assert days_in_stage(late, dt.date(2026, 3, 10)) == 1, "the evening before"
    with timezone.override(zoneinfo.ZoneInfo("Pacific/Auckland")):
        # Half past eleven in London is already the 10th in Auckland.
        assert days_in_stage(late, dt.date(2026, 3, 10)) == 0


def test_no_date_is_nothing_and_a_date_ahead_is_zero():
    assert days_in_stage(None) == ""
    assert days_in_stage("") == ""
    assert days_in_stage(timezone.now() + dt.timedelta(days=3)) == 0
    assert days_in_stage(dt.date(2026, 1, 1), dt.date(2026, 1, 31)) == 30


def test_the_filter_works_in_a_template(user, company):
    from django.template import Context, Template

    moved(an_application(user, company), (Status.APPLIED, 7))
    application = Application.objects.with_stage_entered().get()
    rendered = Template(
        "{% load postulo %}{{ application.stage_entered_at|days_in_stage }}"
    ).render(Context({"application": application}))
    assert rendered == "7"


# ---------------------------------------------------------------------------- the board


def board_queries(client, django_assert_num_queries, expected: int):
    # The rail's figures are counted once and then kept (#1197): what is pinned is a page
    # that finds them kept, which costs the one cached read counted in `expected`.
    client.get(f"{reverse(LIST)}?view=board")
    with django_assert_num_queries(expected):
        response = client.get(f"{reverse(LIST)}?view=board")
    assert response.status_code == 200
    return response


#: What drawing the board asks, whatever the number of cards (#1200), the rail's figures read
#: from the cache among them (#1197).
BOARD_QUERIES = 12


def test_the_board_reads_days_in_stage_without_a_query_per_card(
    client, user, company, django_assert_num_queries
):
    client.force_login(user)
    moved(an_application(user, company), (Status.APPLIED, 5))
    response = board_queries(client, django_assert_num_queries, BOARD_QUERIES)
    cards = [card for column in response.context["columns"] for card in column["applications"]]
    assert [days_in_stage(card.stage_entered_at) for card in cards] == [5]

    for index in range(6):
        moved(
            an_application(user, company, title=f"More {index}"),
            (Status.APPLIED, 9),
            (Status.SCREENING, index),
        )
    response = board_queries(client, django_assert_num_queries, BOARD_QUERIES)
    cards = [card for column in response.context["columns"] for card in column["applications"]]
    assert sorted(days_in_stage(card.stage_entered_at) for card in cards) == [0, 1, 2, 3, 4, 5, 5]
