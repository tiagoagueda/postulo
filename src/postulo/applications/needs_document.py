"""The live applications that need a document next (#1202).

The Documents screen and Today both show a short list of applications where a document is
likely wanted soon, each saying why and linking to the thing to do about it. Three reasons,
in the order one application is given them when more than one applies:

- **An interview coming up.** Bring the CV that was sent, which is offered for download;
  where none is on file, a follow-up note goes out after it, written from the person's own
  follow-up letter template when they keep one (*After the interview* in the demo).
- **An answer due.** An offer whose answer-by date is close, and no letter recorded since the
  offer arrived -- an acceptance, a counter-offer, a polite no all start as one.
- **A draft with nothing attached.** No CV, letter or file on it yet.

"Soon" is the person's *closing soon* notice (`Profile.closing_notice_days`, read through
`jobs.closing.notice_days_for`): the warning somebody wants before a listing closes is the
warning they want before an interview or an answer, and a second number to set would be a
second answer to the same question. Drafts carry no window, because a draft with nothing on
it needs its document whenever it is sent; they come after the dated rows, soonest deadline
first.

**Bounded.** One statement reads the applications with every fact the reasons need
annotated on them -- the soonest interview and answer in the window, whether a letter came
after the offer, whether anything is attached, the latest CV sent and when -- and one more
reads the follow-up template, only when a row wants it. The person's profile is the third.
`tests/test_needs_document.py` pins the count, so a new reason cannot quietly add a query
per row.

Appointments at the employment service (#888) belong to no application, so none of them can
make one need a document; only interviews do.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from django.db import models
from django.db.models import Exists, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from postulo.documents.kinds import DocumentKind

from .models import Application, Interview, InterviewOutcome, Offer, Status, open_condition

#: The kinds a rendered or uploaded letter is filed as.
LETTER_KINDS = (DocumentKind.COVER_LETTER, DocumentKind.MOTIVATION_LETTER)


class Reason(models.TextChoices):
    """Why an application is on the list. The value is stable; templates may switch on it."""

    INTERVIEW_CV = "interview_cv", _("Interview coming up: bring the CV you sent.")
    INTERVIEW_FOLLOW_UP = (
        "interview_follow_up",
        _("Interview coming up: a follow-up note goes out after it."),
    )
    ANSWER_NO_LETTER = (
        "answer_no_letter",
        _("An answer to the offer is due and no letter is recorded."),
    )
    DRAFT_EMPTY = "draft_empty", _("No CV or letter attached yet.")


@dataclass(frozen=True)
class NeedsDocument:
    """One row: the application, why it is here, and where to go about it."""

    application: Application
    #: A :class:`Reason` value.
    reason: str
    #: The reason in the active language, as one sentence.
    text: str
    #: What the link does, in the active language: *Download the sent CV*, *Attach a CV*.
    action: str
    #: Where the action is: a real page, the application's own.
    url: str
    #: What makes it soon: the interview's start (aware), the answer date, or the draft's
    #: deadline or else its listing's closing date (dates); nothing for an undated draft.
    when: dt.datetime | dt.date | None = None
    #: When the CV being offered was sent, for *Bring the CV you sent on 31 Aug*.
    sent_on: dt.datetime | None = None
    #: The follow-up letter template the note would be written from, by name.
    template_name: str = ""


def _candidates(user, now: dt.datetime, today: dt.date, days: int):
    """The person's open applications that might need a document, with the facts annotated."""
    from postulo.documents.models import RenderedDocument, UploadedDocument

    soonest_interview = (
        Interview.objects.filter(
            owner=user,
            application=OuterRef("pk"),
            outcome=InterviewOutcome.SCHEDULED,
            starts_at__gte=now,
            starts_at__lte=now + dt.timedelta(days=days),
        )
        .order_by("starts_at")
        .values("starts_at")[:1]
    )
    offers_due = Offer.objects.filter(
        owner=user,
        application=OuterRef("pk"),
        answer_by__gte=today,
        answer_by__lte=today + dt.timedelta(days=days),
    ).order_by("answer_by", "-created_at")
    rendered = RenderedDocument.objects.filter(owner=user, application=OuterRef("pk"))
    uploaded = UploadedDocument.objects.filter(owner=user, applications=OuterRef("pk"))
    letter_since_offer = Q(kind__in=LETTER_KINDS, created_at__gte=OuterRef("answer_offer_at"))
    latest_cv = rendered.filter(kind=DocumentKind.CV).order_by("-created_at", "-pk")
    latest_cv_upload = uploaded.filter(kind=DocumentKind.CV).order_by("-created_at", "-pk")
    return (
        Application.objects.for_user(user)
        .filter(open_condition())
        .select_related("posting", "posting__company")
        .annotate(
            soon_interview_at=Subquery(soonest_interview),
            answer_by_due=Subquery(offers_due.values("answer_by")[:1]),
            answer_offer_at=Subquery(offers_due.values("created_at")[:1]),
        )
        .annotate(
            rendered_letter_since_offer=Exists(rendered.filter(letter_since_offer)),
            uploaded_letter_since_offer=Exists(uploaded.filter(letter_since_offer)),
            rendered_anything=Exists(rendered),
            uploaded_anything=Exists(uploaded),
            sent_cv_id=Subquery(latest_cv.values("pk")[:1]),
            sent_cv_at=Subquery(latest_cv.values("created_at")[:1]),
            sent_cv_upload_id=Subquery(latest_cv_upload.values("pk")[:1]),
            sent_cv_upload_at=Subquery(latest_cv_upload.values("created_at")[:1]),
        )
        .filter(
            Q(soon_interview_at__isnull=False)
            | Q(
                status=Status.OFFER,
                answer_by_due__isnull=False,
                rendered_letter_since_offer=False,
                uploaded_letter_since_offer=False,
            )
            | Q(status=Status.DRAFT, rendered_anything=False, uploaded_anything=False)
        )
    )


def _follow_up_template(user):
    """The person's follow-up letter template, if they keep one: the newest."""
    from postulo.documents.models import CoverLetter, LetterKind

    return (
        CoverLetter.objects.for_user(user)
        .filter(is_template=True, kind=LetterKind.FOLLOW_UP)
        .order_by("-updated_at", "-pk")
        .only("pk", "name")
        .first()
    )


def _sent_cv(application) -> tuple[str, dt.datetime | None]:
    """The URL and date of the latest CV sent with this application, rendered or uploaded."""
    rendered_at, uploaded_at = application.sent_cv_at, application.sent_cv_upload_at
    if application.sent_cv_id and (uploaded_at is None or rendered_at >= uploaded_at):
        return reverse("documents:rendered_download", args=[application.sent_cv_id]), rendered_at
    if application.sent_cv_upload_id:
        return (
            reverse("documents:upload_download", args=[application.sent_cv_upload_id]),
            uploaded_at,
        )
    return "", None


def needs_document(user, *, at: dt.datetime | None = None, limit: int | None = None):
    """The person's live applications that need a document next, soonest first.

    A list of :class:`NeedsDocument`, at most one per application. ``at`` is the moment
    "soon" is measured from (now by default); ``limit`` keeps the first so many.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return []
    from postulo.jobs.closing import notice_days_for
    from postulo.notifications.service import zone_for

    days = notice_days_for(user)
    now = at or timezone.now()
    zone = zone_for(user)
    today = timezone.localtime(now, zone).date()

    rows: list[NeedsDocument] = []
    template = None
    template_read = False
    for application in _candidates(user, now, today, days):
        send = reverse("documents:send", args=[application.pk])
        if application.soon_interview_at is not None:
            url, sent_on = _sent_cv(application)
            if url:
                rows.append(
                    NeedsDocument(
                        application=application,
                        reason=Reason.INTERVIEW_CV,
                        text=str(Reason.INTERVIEW_CV.label),
                        action=str(_("Download the sent CV")),
                        url=url,
                        when=application.soon_interview_at,
                        sent_on=sent_on,
                    )
                )
                continue
            if not template_read:
                template, template_read = _follow_up_template(user), True
            rows.append(
                NeedsDocument(
                    application=application,
                    reason=Reason.INTERVIEW_FOLLOW_UP,
                    text=str(Reason.INTERVIEW_FOLLOW_UP.label),
                    action=(
                        str(_("Write from “%(template)s”") % {"template": template.name})
                        if template
                        else str(_("Write a follow-up note"))
                    ),
                    url=send,
                    when=application.soon_interview_at,
                    template_name=template.name if template else "",
                )
            )
        elif application.status == Status.OFFER and application.answer_by_due is not None:
            # Only here without a letter since the offer: the query let no other offer in.
            rows.append(
                NeedsDocument(
                    application=application,
                    reason=Reason.ANSWER_NO_LETTER,
                    text=str(Reason.ANSWER_NO_LETTER.label),
                    action=str(_("Write a letter")),
                    url=send,
                    when=application.answer_by_due,
                )
            )
        else:
            rows.append(
                NeedsDocument(
                    application=application,
                    reason=Reason.DRAFT_EMPTY,
                    text=str(Reason.DRAFT_EMPTY.label),
                    action=str(_("Attach a CV")),
                    url=send,
                    when=application.deadline or application.posting.closes_at,
                )
            )

    def order(row: NeedsDocument):
        when = row.when
        if when is None:
            return (1, dt.datetime.max.replace(tzinfo=dt.UTC), -row.application.pk)
        if not isinstance(when, dt.datetime):
            when = dt.datetime.combine(when, dt.time.min, tzinfo=zone)
        return (0, when, row.application.pk)

    rows.sort(key=order)
    return rows[:limit] if limit is not None else rows
