"""The figures beside the rail's items (#1197): what they count, that they are kept per
person in the cache, and that a change to what they count drops them."""

from __future__ import annotations

import datetime as dt
import re

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from postulo.applications.models import Application, Interview, Reminder, Status
from postulo.core import rail
from postulo.jobs.models import Company, JobPosting

pytestmark = pytest.mark.django_db


@pytest.fixture
def furnished(user):
    company = Company.objects.create(owner=user, name="Aperture")
    Company.objects.create(owner=user, name="Black Mesa")
    applied = JobPosting.objects.create(owner=user, company=company, title="Engineer")
    JobPosting.objects.create(owner=user, company=company, title="Tester")
    application = Application.objects.create(owner=user, posting=applied, status=Status.APPLIED)
    soon = timezone.now() + dt.timedelta(minutes=5)
    Reminder.objects.create(owner=user, application=application, summary="Chase", due_at=soon)
    Reminder.objects.create(
        owner=user, application=application, summary="Done", due_at=soon, done_at=timezone.now()
    )
    Reminder.objects.create(
        owner=user,
        application=application,
        summary="Next month",
        due_at=timezone.now() + dt.timedelta(days=40),
    )
    Interview.objects.create(
        owner=user,
        application=application,
        starts_at=soon,
        ends_at=soon + dt.timedelta(hours=1),
    )
    return application


def figures(html: str) -> dict[str, str]:
    found = {}
    for key, inside in re.findall(r'<a [^>]*data-nav="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        figure = re.search(r'class="rail-count figures"[^>]*>(\d+)<', inside)
        if figure:
            found[key] = figure[1]
    return found


@pytest.fixture
def committed_alone():
    """Each test's changes are in the test's own transaction, which never commits: what the
    fixtures queued there would otherwise take the changes below as already queued."""
    rail._pending.clear()


def test_the_rail_draws_the_four_figures_and_says_them_in_words(client, user, furnished):
    client.force_login(user)
    html = client.get(reverse("documents:cv_list")).content.decode()

    # One listing undecided (the other has an application), one application, two companies,
    # and for the rest of the week the interview and the reminder not yet done -- the one
    # done and the one next month are not counted.
    assert figures(html) == {
        "listings": "1",
        "applications": "1",
        "calendar": "2",
        "companies": "2",
    }
    assert 'data-nav="dashboard"' in html and 'data-nav="documents"' in html
    # The bare number is hidden from a screen reader, and the name says it in words.
    tip = re.search(r'<span id="rail-tip-listings"[^>]*>(.*?)</span></span>', html, re.S)
    assert "Listings" in tip[1] and "1 to decide" in tip[1]
    assert "2 this week" in html and "2 in all" in html


def test_the_figures_are_one_cached_lookup_once_counted(user, furnished, django_assert_num_queries):
    cache.delete(rail.key(user.pk))
    first = rail.counts(user)
    # Kept: what a page asks afterwards is the cache's one read, whatever the backend.
    with django_assert_num_queries(1):
        assert rail.counts(user) == first


def test_a_change_to_what_is_counted_drops_the_owner_s_figures(
    user, other_user, furnished, committed_alone, django_capture_on_commit_callbacks
):
    rail.counts(user)
    rail.counts(other_user)
    assert cache.get(rail.key(user.pk)) is not None

    with django_capture_on_commit_callbacks(execute=True):
        Company.objects.create(owner=user, name="Cave Johnson Inc.")
    assert cache.get(rail.key(user.pk)) is None
    assert cache.get(rail.key(other_user.pk)) is not None, "nobody else's"
    assert rail.counts(user)["companies"] == 3

    rail._pending.clear()
    with django_capture_on_commit_callbacks(execute=True):
        furnished.delete()
    assert rail.counts(user)["applications"] == 0


def test_a_transaction_that_writes_many_rows_drops_the_figures_once(
    user, furnished, committed_alone, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks() as callbacks:
        for number in range(5):
            Company.objects.create(owner=user, name=f"Company {number}")
    assert len(callbacks) == 1


def test_figures_from_another_day_are_not_believed(user, furnished):
    rail.counts(user)
    held = cache.get(rail.key(user.pk))
    held["stamp"] = "2000-01-01/1999-12-27"
    held["counts"]["companies"] = 99
    cache.set(rail.key(user.pk), held)
    assert rail.counts(user)["companies"] == 2


def test_a_fragment_never_asks_for_them(client, user, furnished):
    """The context carries them lazily: a page without the rail costs nothing."""
    client.force_login(user)
    cache.delete(rail.key(user.pk))
    client.get(reverse("applications:list"), headers={"HX-Request": "true"})
    assert cache.get(rail.key(user.pk)) is None
    client.get(reverse("applications:list"))
    assert cache.get(rail.key(user.pk)) is not None


def test_another_person_s_records_are_not_counted(client, user, other_user, furnished):
    client.force_login(other_user)
    html = client.get(reverse("documents:cv_list")).content.decode()
    assert figures(html) == {
        "listings": "0",
        "applications": "0",
        "calendar": "0",
        "companies": "0",
    }
