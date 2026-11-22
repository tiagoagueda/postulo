"""The live applications that need a document next (#1202).

Each reason on its own, the window that follows the *closing soon* notice, what keeps an
application off the list, whose applications are read, the order, the bounded number of
queries, and the template tag a page uses to draw it.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.core.files.base import ContentFile
from django.template import Context, Template
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from postulo.applications.models import Application, Interview, InterviewOutcome, Offer, Status
from postulo.applications.needs_document import Reason, needs_document
from postulo.documents.models import CoverLetter, LetterKind, RenderedDocument, UploadedDocument
from postulo.jobs.models import Company, JobPosting

pytestmark = pytest.mark.django_db

NOW = dt.datetime(2026, 10, 5, 9, 0, tzinfo=dt.UTC)


def make_application(user, status=Status.APPLIED, title="Platform Engineer", **fields):
    company = Company.objects.create(owner=user, name=f"{title} Ltd")
    posting = JobPosting.objects.create(owner=user, company=company, title=title)
    return Application.objects.create(owner=user, posting=posting, status=status, **fields)


def interview(application, days=2, outcome=InterviewOutcome.SCHEDULED):
    starts = NOW + dt.timedelta(days=days)
    return Interview.objects.create(
        owner=application.owner,
        application=application,
        starts_at=starts,
        ends_at=starts + dt.timedelta(hours=1),
        outcome=outcome,
    )


def rendered(application, kind="cv", at=None):
    document = RenderedDocument.objects.create(
        owner=application.owner,
        title="Sent",
        kind=kind,
        application=application,
        file=ContentFile(b"%PDF-1.7 sent", name="sent.pdf"),
    )
    if at is not None:
        RenderedDocument.objects.filter(pk=document.pk).update(created_at=at)
        document.refresh_from_db()
    return document


def uploaded(application, kind="cv"):
    upload = UploadedDocument.objects.create(
        owner=application.owner,
        title="Designed CV",
        kind=kind,
        file=ContentFile(b"%PDF-1.7 mine", name="cv.pdf"),
    )
    application.sent_uploads.add(upload)
    return upload


def offer(application, answer_in_days=2, at=None):
    made = Offer.objects.create(
        owner=application.owner,
        application=application,
        answer_by=NOW.date() + dt.timedelta(days=answer_in_days),
    )
    if at is not None:
        Offer.objects.filter(pk=made.pk).update(created_at=at)
    return made


def rows(user):
    return needs_document(user, at=NOW)


# ------------------------------------------------------------------ the reasons


def test_an_interview_coming_up_offers_the_cv_that_was_sent(user):
    application = make_application(user, Status.INTERVIEWING)
    interview(application, days=2)
    sent = rendered(application, at=NOW - dt.timedelta(days=30))

    [row] = rows(user)

    assert row.application == application
    assert row.reason == Reason.INTERVIEW_CV
    assert row.text == str(Reason.INTERVIEW_CV.label)
    assert row.url == reverse("documents:rendered_download", args=[sent.pk])
    assert row.when == NOW + dt.timedelta(days=2)
    assert row.sent_on == sent.created_at


def test_a_cv_sent_as_a_file_is_offered_when_nothing_was_rendered(user):
    application = make_application(user, Status.SCREENING)
    interview(application)
    upload = uploaded(application)

    [row] = rows(user)

    assert row.reason == Reason.INTERVIEW_CV
    assert row.url == reverse("documents:upload_download", args=[upload.pk])


def test_without_a_cv_on_file_the_interview_asks_for_a_follow_up_from_the_template(user):
    application = make_application(user, Status.INTERVIEWING)
    interview(application)
    CoverLetter.objects.create(
        owner=user,
        name="After the interview",
        kind=LetterKind.FOLLOW_UP,
        body="Thank you.",
        is_template=True,
    )

    [row] = rows(user)

    assert row.reason == Reason.INTERVIEW_FOLLOW_UP
    assert row.template_name == "After the interview"
    assert "After the interview" in row.action
    assert row.url == reverse("documents:send", args=[application.pk])


def test_without_a_follow_up_template_the_note_is_still_asked_for(user):
    application = make_application(user, Status.INTERVIEWING)
    interview(application)

    [row] = rows(user)

    assert row.reason == Reason.INTERVIEW_FOLLOW_UP
    assert row.template_name == ""
    assert row.url == reverse("documents:send", args=[application.pk])


def test_an_answer_due_with_no_letter_asks_for_one(user):
    application = make_application(user, Status.OFFER)
    rendered(application, kind="cover_letter", at=NOW - dt.timedelta(days=40))
    offer(application, answer_in_days=1, at=NOW - dt.timedelta(days=2))

    [row] = rows(user)

    assert row.reason == Reason.ANSWER_NO_LETTER
    assert row.text == str(Reason.ANSWER_NO_LETTER.label)
    assert row.when == NOW.date() + dt.timedelta(days=1)
    assert row.url == reverse("documents:send", args=[application.pk])


def test_a_letter_recorded_since_the_offer_answers_it(user):
    application = make_application(user, Status.OFFER)
    offer(application, at=NOW - dt.timedelta(days=2))
    rendered(application, kind="cover_letter", at=NOW - dt.timedelta(days=1))

    assert rows(user) == []


def test_an_answer_due_after_the_application_moved_on_is_not_asked_for(user):
    application = make_application(user, Status.ACCEPTED)
    offer(application)

    assert rows(user) == []


def test_a_draft_with_nothing_attached_asks_for_a_cv(user):
    application = make_application(user, Status.DRAFT, deadline=NOW.date())

    [row] = rows(user)

    assert row.reason == Reason.DRAFT_EMPTY
    assert row.text == str(Reason.DRAFT_EMPTY.label)
    assert row.when == NOW.date()
    assert row.url == reverse("documents:send", args=[application.pk])


@pytest.mark.parametrize("attach", [rendered, uploaded])
def test_a_draft_with_something_attached_is_left_alone(user, attach):
    attach(make_application(user, Status.DRAFT))

    assert rows(user) == []


# ------------------------------------------------------------------ the window


def test_soon_is_the_closing_soon_notice(user):
    application = make_application(user, Status.INTERVIEWING)
    interview(application, days=5)
    offer(make_application(user, Status.OFFER, title="Other"), answer_in_days=5)
    assert user.profile.closing_notice_days == 3
    assert rows(user) == []

    user.profile.closing_notice_days = 7
    user.profile.save()

    assert {row.reason for row in rows(user)} == {
        Reason.INTERVIEW_FOLLOW_UP,
        Reason.ANSWER_NO_LETTER,
    }


@pytest.mark.parametrize("outcome", [InterviewOutcome.CANCELLED, InterviewOutcome.DONE])
def test_an_interview_that_is_not_ahead_does_not_count(user, outcome):
    interview(make_application(user, Status.INTERVIEWING), outcome=outcome)
    interview(make_application(user, Status.INTERVIEWING, title="Past"), days=-1)

    assert rows(user) == []


def test_ended_and_quietly_sent_applications_are_not_listed(user):
    interview(make_application(user, Status.REJECTED))
    make_application(user, Status.APPLIED, title="Sent, nothing coming")

    assert rows(user) == []


# ------------------------------------------------------------------ scope and order


def test_only_the_persons_own_applications_are_read(user, other_user):
    make_application(other_user, Status.DRAFT)
    interview(make_application(other_user, Status.INTERVIEWING, title="Theirs"))

    assert rows(user) == []
    assert len(needs_document(other_user, at=NOW)) == 2


def test_nobody_signed_in_gets_nothing():
    from django.contrib.auth.models import AnonymousUser

    assert needs_document(AnonymousUser()) == []
    assert needs_document(None) == []


def test_soonest_first_one_row_each_undated_drafts_last(user):
    undated = make_application(user, Status.DRAFT, title="Undated")
    later = make_application(user, Status.INTERVIEWING, title="Later")
    interview(later, days=2)
    sooner = make_application(user, Status.OFFER, title="Sooner")
    interview(sooner, days=1)
    offer(sooner, answer_in_days=2)
    dated = make_application(user, Status.DRAFT, title="Dated", deadline=NOW.date())

    listed = rows(user)

    assert [row.application for row in listed] == [dated, sooner, later, undated]
    assert listed[1].reason == Reason.INTERVIEW_FOLLOW_UP
    assert [row.application for row in needs_document(user, at=NOW, limit=2)] == [dated, sooner]


def test_the_queries_do_not_grow_with_the_rows(user, django_assert_num_queries):
    for number in range(3):
        with_cv = make_application(user, Status.INTERVIEWING, title=f"CV {number}")
        interview(with_cv)
        rendered(with_cv)
        interview(make_application(user, Status.INTERVIEWING, title=f"Note {number}"))
        offer(make_application(user, Status.OFFER, title=f"Offer {number}"))
        make_application(user, Status.DRAFT, title=f"Draft {number}")
    user.refresh_from_db()  # nothing cached: the profile is read as a page would read it

    with django_assert_num_queries(3):
        listed = rows(user)
        for row in listed:
            str(row.application)  # the posting and its company come with the row

    assert len(listed) == 12


# ------------------------------------------------------------------ for a template


def test_the_template_tag_hands_a_page_the_rows(user):
    make_application(user, Status.DRAFT, title="Draft for the page")
    request = RequestFactory().get("/")
    request.user = user

    with timezone.override(dt.UTC):
        html = Template(
            "{% load postulo %}{% needs_document 5 as rows %}"
            "{% for row in rows %}{{ row.reason }}|{{ row.action }}|{{ row.url }}{% endfor %}"
        ).render(Context({"request": request}))

    application = Application.objects.get(owner=user)
    assert html == f"draft_empty|Attach a CV|{reverse('documents:send', args=[application.pk])}"
