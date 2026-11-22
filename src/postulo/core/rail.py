"""The figures beside the rail's items (#1197): how many listings wait for a decision, how
many applications and companies there are, and what the calendar holds for the rest of the
week.

Four counts on every page would be four queries on every page, for numbers that change only
when the person changes something. So they are worked out once and kept in the cache, one
entry per person, and every page asks for that entry once -- one cached lookup -- and only
where the shell is drawn: the context carries them lazily, so a fragment htmx swaps in never
asks at all.

**Dropped whenever a record changes.** Saving or deleting anything counted -- a listing or the
person's own status on one, an application, a company, an interview, an appointment, a
reminder -- forgets the owner's entry, once the change is committed: forgotten before, a page
drawn in the meantime could put the old figures back. A cascade or an import that writes a
thousand rows forgets it once, not a thousand times. What no signal reaches -- a queryset
``update``, a listing somebody else owns and shares -- is put right by the entry's lifetime,
which is short, and by the date: the week's count is of the week the entry was made in, and an
entry from another day is not believed.
"""

from __future__ import annotations

import datetime as dt

from django.apps import apps
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.utils import timezone

#: How long an entry is believed at most, whatever happens.
TTL_SECONDS = 600

#: The models whose rows are counted, or decide a count; a change to one drops the owner's
#: entry. As ``app_label.ModelName``, looked up once the apps are ready.
COUNTED_MODELS = (
    "jobs.JobPosting",
    "jobs.ListingStatus",
    "jobs.Company",
    "applications.Application",
    "applications.Interview",
    "applications.Appointment",
    "applications.Reminder",
)


def key(user_id) -> str:
    return f"core:rail-counts:{user_id}"


def counts(user) -> dict[str, int]:
    """The figures for ``user``, by navigation key: from the cache, or counted and kept."""
    from postulo.applications.reports import week_start

    today = timezone.localdate()
    stamp = f"{today.isoformat()}/{week_start(today).isoformat()}"
    held = cache.get(key(user.pk))
    if isinstance(held, dict) and held.get("stamp") == stamp:
        return held["counts"]
    figures = count(user, today)
    cache.set(key(user.pk), {"stamp": stamp, "counts": figures}, TTL_SECONDS)
    return figures


def count(user, today: dt.date) -> dict[str, int]:
    """The four figures, counted now. Nothing here is cached; ``counts`` is the way in."""
    from postulo.applications.models import (
        Application,
        Appointment,
        Interview,
        InterviewOutcome,
        Reminder,
    )
    from postulo.applications.reports import week_start
    from postulo.jobs.models import Company, JobPosting

    # What is left of the week, today included: what has already happened this week is not
    # what wants attention (#1198).
    end = week_start(today) + dt.timedelta(days=7)
    lower = timezone.make_aware(dt.datetime.combine(today, dt.time.min))
    upper = timezone.make_aware(dt.datetime.combine(end, dt.time.min))
    week = {"starts_at__gte": lower, "starts_at__lt": upper}
    calendar = (
        Interview.objects.for_user(user)
        .filter(**week)
        .exclude(outcome__in=(InterviewOutcome.CANCELLED, InterviewOutcome.NO_SHOW))
        .count()
        + Appointment.objects.for_user(user).filter(**week).count()
        + Reminder.objects.for_user(user)
        .filter(retired_at__isnull=True, done_at__isnull=True, due_at__gte=lower, due_at__lt=upper)
        .count()
    )
    return {
        "listings": JobPosting.objects.for_user(user).with_status(user).undecided().count(),
        "applications": Application.objects.for_user(user).count(),
        "calendar": calendar,
        "companies": Company.objects.for_user(user).count(),
    }


# ------------------------------------------------------------------ forgetting

#: The owners whose entries the open transaction will drop as it commits, by connection.
_pending: dict[str, set] = {}


def forget(user_id) -> None:
    """Drop ``user_id``'s entry once the current transaction commits (now, outside one).

    One callback per transaction, holding every owner it touched: the set is the callback's,
    and a callback that is no longer queued -- its transaction rolled back -- is not added to.
    """
    connection = transaction.get_connection()
    alias = connection.alias
    owners = _pending.get(alias)
    queued = owners is not None and any(
        getattr(entry[1], "rail_owners", None) is owners for entry in connection.run_on_commit
    )
    if queued:
        owners.add(user_id)
        return
    owners = {user_id}
    _pending[alias] = owners

    def drop() -> None:
        if _pending.get(alias) is owners:
            del _pending[alias]
        cache.delete_many([key(owner) for owner in owners])

    drop.rail_owners = owners
    transaction.on_commit(drop)


def _changed(sender, instance, **kwargs) -> None:
    owner_id = getattr(instance, "owner_id", None)
    if owner_id is not None:
        forget(owner_id)


def connect() -> None:
    """Listen for every change to what is counted. Called once, as the core app is ready."""
    for label in COUNTED_MODELS:
        model = apps.get_model(label)
        uid = f"core.rail.{label}"
        post_save.connect(_changed, sender=model, dispatch_uid=f"{uid}.save")
        post_delete.connect(_changed, sender=model, dispatch_uid=f"{uid}.delete")
