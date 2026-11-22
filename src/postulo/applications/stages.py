"""The six stages an application passes through, and which statuses each gathers (#1191).

A *stage* is a status as the pipeline draws it. Eleven statuses are more than a board, a
bar or a chip can tell apart at a glance, so the redesign groups them into six, each with a
colour of its own: Draft; Applied (with Acknowledged); Screening; Interviewing (with
Assessment); Offer (with Accepted); Ended (Rejected, Withdrawn, Ghosted).

**This module is the one place that grouping is written down.** The stage chip and bar,
the board's columns, *days in stage* (#1200) and a company's furthest stage (#1201) all read
it, in Python through `of` and in SQL through `expression`, so that no screen can come to
group a status differently from another.

Two orders matter, and they are not the same:

* `Stage` itself is in the order the stages are **drawn**, left to right: Ended last, after
  a gap, because it is where an application stops rather than a step after an offer.
* `RANK` is how **far** a stage got, for comparing applications: an ended application
  ranks below every live one, even a draft, because a company with a draft still open is
  further along with you than one where everything has ended.

*Accepted* is an offer taken, not an application that ended without being won, which is
what `END_STATUSES` means and what the Ended stage holds. *Assessment* is a step of the
interviews. The canvas draws neither; this is where they were put.
"""

from __future__ import annotations

from django.db import models
from django.db.models import Case, IntegerField, Value, When
from django.utils.translation import gettext_lazy as _

from .models import Status


class Stage(models.TextChoices):
    """The six stages, in the order they are drawn."""

    DRAFT = "draft", _("Draft")
    APPLIED = "applied", _("Applied")
    SCREENING = "screening", _("Screening")
    INTERVIEWING = "interviewing", _("Interviewing")
    OFFER = "offer", _("Offer")
    ENDED = "ended", _("Ended")


#: The stage of every status. Every status is in exactly one, which a test holds.
STAGE_OF_STATUS: dict[str, Stage] = {
    Status.DRAFT: Stage.DRAFT,
    Status.APPLIED: Stage.APPLIED,
    Status.ACKNOWLEDGED: Stage.APPLIED,
    Status.SCREENING: Stage.SCREENING,
    Status.INTERVIEWING: Stage.INTERVIEWING,
    Status.ASSESSMENT: Stage.INTERVIEWING,
    Status.OFFER: Stage.OFFER,
    Status.ACCEPTED: Stage.OFFER,
    Status.REJECTED: Stage.ENDED,
    Status.WITHDRAWN: Stage.ENDED,
    Status.GHOSTED: Stage.ENDED,
}

#: How far each stage got: higher is further. Ended is below every live stage.
RANK: dict[str, int] = {
    Stage.ENDED: 0,
    Stage.DRAFT: 1,
    Stage.APPLIED: 2,
    Stage.SCREENING: 3,
    Stage.INTERVIEWING: 4,
    Stage.OFFER: 5,
}

#: The rank of a company none of whose applications are the person's: below them all.
NO_APPLICATION_RANK = -1


def of(status: str) -> Stage:
    """The stage of ``status``. An unknown status raises `KeyError`."""
    return STAGE_OF_STATUS[status]


def statuses(stage: str) -> list[str]:
    """The statuses ``stage`` gathers, in the order of `Status`."""
    return [status for status in Status.values if STAGE_OF_STATUS[status] == stage]


def expression(field: str = "status") -> Case:
    """The stage of the status in ``field``, in SQL. A blank status has the blank stage.

    ``field`` may run through a relation (``"to_status"`` on a timeline entry,
    ``"application__status"``), as any lookup does.
    """
    return Case(
        *(When(**{f"{field}__in": statuses(stage)}, then=Value(str(stage))) for stage in Stage),
        default=Value(""),
        output_field=models.CharField(),
    )


def rank_expression(field: str = "status") -> Case:
    """How far the status in ``field`` got, in SQL: `RANK` of its stage."""
    return Case(
        *(When(**{f"{field}__in": statuses(stage)}, then=Value(RANK[stage])) for stage in Stage),
        default=Value(NO_APPLICATION_RANK),
        output_field=IntegerField(),
    )


def stage_of_rank(rank: int | None) -> str:
    """The stage a rank stands for, or ``""`` for a company with no application yet."""
    for stage, value in RANK.items():
        if value == rank:
            return str(stage)
    return ""


def counted(counts: dict | None) -> list[tuple[Stage, int]]:
    """``counts`` -- a company's ``stage_counts`` -- as every stage and its number, in the
    order they are drawn. ``None``, what a company with no application carries, is all
    zeros."""
    counts = counts or {}
    return [(stage, int(counts.get(str(stage)) or 0)) for stage in Stage]


#: The stages an application passes through on its way, without the one where it stops.
LIVE: tuple[Stage, ...] = tuple(stage for stage in Stage if stage != Stage.ENDED)
