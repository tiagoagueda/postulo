"""How far a person's applications at a company got (#1201).

`CompanyQuerySet.with_furthest_stage(user)` annotates ``furthest_stage_rank``,
``furthest_stage`` and ``stage_counts``, for the Companies pipeline that groups companies by
it. What is held:

* **ended ranks below live**: a company with one rejection and one draft still open is at
  *Draft*, and only a company where everything ended is *Ended*;
* **no application yet** is its own answer, below every stage;
* **the counts per stage** gather statuses as the stages do;
* **sharing** (#896): a shared company shows the reader's own applications there, never its
  owner's, and a company that is not shared is not in their list at all;
* **the companies list** reads it in its one query: the count does not grow with the rows.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from postulo.applications import stages
from postulo.applications.models import Application, Status
from postulo.applications.stages import Stage
from postulo.jobs.models import Company, JobPosting, Share

pytestmark = pytest.mark.django_db

LIST = "jobs:company_list"


def applied(owner, company, *statuses: str) -> None:
    for index, status in enumerate(statuses):
        posting = JobPosting.objects.create(owner=owner, company=company, title=f"Role {index}")
        Application.objects.create(owner=owner, posting=posting, status=status)


def furthest(user, company) -> Company:
    return Company.objects.visible_to(user).with_furthest_stage(user).get(pk=company.pk)


def bar(company) -> dict[str, int]:
    return {str(stage): count for stage, count in stages.counted(company.stage_counts)}


@pytest.fixture
def company(user):
    return Company.objects.create(owner=user, name="Aperture Science")


def test_a_company_with_no_application_is_no_application_yet(user, company):
    row = furthest(user, company)
    assert row.furthest_stage == ""
    assert row.furthest_stage_rank == stages.NO_APPLICATION_RANK
    assert set(bar(row).values()) == {0}, "every stage, at nought"


def test_the_furthest_live_application_is_the_company_stage(user, company):
    applied(user, company, Status.APPLIED, Status.INTERVIEWING, Status.ACKNOWLEDGED)
    row = furthest(user, company)
    assert row.furthest_stage == Stage.INTERVIEWING
    assert row.furthest_stage_rank == stages.RANK[Stage.INTERVIEWING]


def test_an_ended_application_ranks_below_a_live_one_even_a_draft(user, company):
    applied(user, company, Status.REJECTED, Status.GHOSTED, Status.DRAFT)
    assert furthest(user, company).furthest_stage == Stage.DRAFT


def test_a_company_where_everything_ended_is_ended(user, company):
    applied(user, company, Status.REJECTED, Status.WITHDRAWN)
    row = furthest(user, company)
    assert row.furthest_stage == Stage.ENDED
    assert stages.NO_APPLICATION_RANK < row.furthest_stage_rank < stages.RANK[Stage.DRAFT]


def test_an_accepted_offer_is_the_offer_stage(user, company):
    applied(user, company, Status.REJECTED, Status.ACCEPTED)
    assert furthest(user, company).furthest_stage == Stage.OFFER


def test_the_counts_gather_statuses_as_the_stages_do(user, company):
    applied(
        user,
        company,
        Status.APPLIED,
        Status.ACKNOWLEDGED,
        Status.ASSESSMENT,
        Status.REJECTED,
        Status.GHOSTED,
        Status.WITHDRAWN,
    )
    assert bar(furthest(user, company)) == {
        "draft": 0,
        "applied": 2,
        "screening": 0,
        "interviewing": 1,
        "offer": 0,
        "ended": 3,
    }
    assert [stage for stage, _count in stages.counted(None)] == list(Stage)


def test_companies_order_by_how_far_they_got(user):
    names = {
        "Offered": (Status.OFFER, Status.REJECTED),
        "Mixed": (Status.REJECTED, Status.SCREENING),
        "Ended": (Status.GHOSTED,),
        "Untouched": (),
        "Drafted": (Status.DRAFT,),
    }
    for name, statuses in names.items():
        applied(user, Company.objects.create(owner=user, name=name), *statuses)

    rows = (
        Company.objects.visible_to(user)
        .with_furthest_stage(user)
        .order_by("-furthest_stage_rank", "name")
    )
    assert [(row.name, row.furthest_stage) for row in rows] == [
        ("Offered", "offer"),
        ("Mixed", "screening"),
        ("Drafted", "draft"),
        ("Ended", "ended"),
        ("Untouched", ""),
    ]


# ------------------------------------------------------------------------------ sharing


def test_a_shared_company_counts_only_the_readers_applications(user, other_user):
    """The owner is interviewing there; the reader only drafted. Each sees their own."""
    theirs = Company.objects.create(owner=other_user, name="Black Mesa")
    Share.objects.create(company=theirs, grantee_user=user, scope=Share.Scope.READ)
    applied(other_user, theirs, Status.INTERVIEWING, Status.OFFER)
    applied(user, theirs, Status.DRAFT, Status.REJECTED)

    mine = furthest(user, theirs)
    assert mine.furthest_stage == Stage.DRAFT
    assert bar(mine)["offer"] == 0 and bar(mine)["interviewing"] == 0
    assert sum(bar(mine).values()) == 2

    owners = furthest(other_user, theirs)
    assert owners.furthest_stage == Stage.OFFER
    assert sum(bar(owners).values()) == 2


def test_a_shared_company_without_the_readers_applications_is_no_application_yet(user, other_user):
    theirs = Company.objects.create(owner=other_user, name="Black Mesa")
    Share.objects.create(company=theirs, grantee_user=user, scope=Share.Scope.READ)
    applied(other_user, theirs, Status.OFFER)

    assert furthest(user, theirs).furthest_stage == ""


def test_a_company_not_shared_is_not_in_the_readers_list(client, user, other_user, company):
    hidden = Company.objects.create(owner=other_user, name="Black Mesa")
    applied(other_user, hidden, Status.OFFER)
    applied(user, company, Status.SCREENING)
    client.force_login(user)

    rows = list(client.get(reverse(LIST)).context["companies"])
    assert [(row.name, row.furthest_stage) for row in rows] == [("Aperture Science", "screening")]


# ------------------------------------------------------------------- the companies list


#: What drawing the companies list asks, whatever the number of rows (#1201), the rail's
#: figures read from the cache among them (#1197).
LIST_QUERIES = 24


def list_queries(client, django_assert_num_queries) -> list[Company]:
    # The rail's figures are counted once and then kept (#1197): pinned is a page that finds
    # them kept, one cached read, which LIST_QUERIES counts.
    client.get(reverse(LIST))
    with django_assert_num_queries(LIST_QUERIES):
        response = client.get(reverse(LIST))
    assert response.status_code == 200
    return list(response.context["companies"])


def test_the_list_reads_the_furthest_stage_without_a_query_per_row(
    client, user, other_user, company, django_assert_num_queries
):
    client.force_login(user)
    applied(user, company, Status.APPLIED)
    rows = list_queries(client, django_assert_num_queries)
    assert [row.furthest_stage for row in rows] == ["applied"]

    shared = Company.objects.create(owner=other_user, name="Black Mesa")
    Share.objects.create(company=shared, grantee_user=user, scope=Share.Scope.READ)
    applied(user, shared, Status.OFFER, Status.REJECTED)
    for index in range(5):
        applied(
            user,
            Company.objects.create(owner=user, name=f"Company {index}"),
            Status.SCREENING,
            Status.GHOSTED,
        )
    rows = list_queries(client, django_assert_num_queries)
    assert len(rows) == 7
    assert {row.name: row.furthest_stage for row in rows}["Black Mesa"] == "offer"
