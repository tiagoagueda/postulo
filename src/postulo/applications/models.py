"""Applications: what you did about a posting, and what came of it.

Two ideas carry most of the weight here.

The **status** field is what you sort and filter by. The **event log** is what actually
happened, in order, and is never rewritten. Storing both is deliberate: a status alone
cannot tell you that a company took five weeks to reply, and a log alone makes a board
view expensive. When they disagree, the log is right.

Nothing here deletes history. Withdrawing, being rejected, or being ghosted are all
outcomes worth keeping, because the interesting questions in a job search — which
sources convert, how long employers take, where applications die — can only be answered
from the failures.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import (
    BooleanField,
    Case,
    DecimalField,
    Exists,
    F,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce, Now
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.formats import number_format
from django.utils.html import format_html_join
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext

from postulo.core.htmlstrings import sentence
from postulo.core.language_field import LanguageField
from postulo.core.models import OwnedModel, Tag
from postulo.jobs.models import Contact, JobPosting, SalaryPeriod, currency_code


class Status(models.TextChoices):
    """Where an application stands.

    ``GHOSTED`` earns its place: an employer that simply stops replying is the single
    most common ending, and recording it as "rejected" would misrepresent both the
    employer and your own response-rate figures.
    """

    DRAFT = "draft", _("Draft")
    APPLIED = "applied", _("Applied")
    ACKNOWLEDGED = "acknowledged", _("Acknowledged")
    SCREENING = "screening", _("Screening")
    INTERVIEWING = "interviewing", _("Interviewing")
    ASSESSMENT = "assessment", _("Assessment")
    OFFER = "offer", _("Offer")
    ACCEPTED = "accepted", _("Accepted")
    REJECTED = "rejected", _("Rejected")
    WITHDRAWN = "withdrawn", _("Withdrawn")
    GHOSTED = "ghosted", _("Ghosted")


#: The icon beside each status where one is chosen from a list (#301, #315): on the
#: board's cards, whose list is what moves a card by keyboard, by touch and with a screen
#: reader. Out of the Lucide set, and a second cue beside the word, never the only one.
STATUS_ICONS = {
    Status.DRAFT: "pencil",
    Status.APPLIED: "send",
    Status.ACKNOWLEDGED: "mail-check",
    Status.SCREENING: "search",
    Status.INTERVIEWING: "users",
    Status.ASSESSMENT: "clipboard-check",
    Status.OFFER: "handshake",
    Status.ACCEPTED: "circle-check",
    Status.REJECTED: "circle-x",
    Status.WITHDRAWN: "circle-minus",
    Status.GHOSTED: "ghost",
}


def status_options() -> list[tuple[str, str, str]]:
    """Every status as its value, its label and its icon, in the order of `Status`."""
    return [(value, label, STATUS_ICONS.get(value, "")) for value, label in Status.choices]


#: Statuses where the outcome is still undecided.
OPEN_STATUSES = frozenset(
    {
        Status.DRAFT,
        Status.APPLIED,
        Status.ACKNOWLEDGED,
        Status.SCREENING,
        Status.INTERVIEWING,
        Status.ASSESSMENT,
        Status.OFFER,
    }
)


def open_condition() -> Q:
    """What *open* means, as one condition (#1114).

    Written once and used three times: `open()` filters by it, `closed()` excludes by it, and
    the dashboard counts by it inside one statement that counts other things as well, where
    a queryset method cannot be used. One condition, so the three cannot come to disagree.
    """
    return Q(status__in=list(OPEN_STATUSES))


#: Statuses an application can go quiet in: open, and actually sent.
QUIET_STATUSES = frozenset(OPEN_STATUSES - {Status.DRAFT})

#: The statuses a person can give a number of days of their own (#1099), in the board's order.
QUIET_SETTABLE_STATUSES = (
    Status.APPLIED,
    Status.SCREENING,
    Status.INTERVIEWING,
    Status.ASSESSMENT,
    Status.OFFER,
)

#: The bounds of any number of days before an application counts as quiet: the profile's own
#: column's, so a number for one status is held to what the usual number is held to.
QUIET_DAYS_MIN = 1
QUIET_DAYS_MAX = 365


def quiet_days_from(value, allowed) -> dict[str, int] | None:
    """A mapping of keys to days, kept to the keys ``allowed`` and the bounds; or None.

    The one reading of a stored or imported mapping (#1099): the form writes only what this
    keeps, the importer believes only what this keeps, and the rule reads only what this
    keeps, so a key that stopped being a status or a channel is passed over everywhere at
    once. None for something that is not a mapping at all.
    """
    if not isinstance(value, dict):
        return None
    return {
        key: days
        for key, days in value.items()
        if key in allowed and type(days) is int and QUIET_DAYS_MIN <= days <= QUIET_DAYS_MAX
    }


@dataclass(frozen=True)
class QuietRule:
    """How many days of silence make one person's application *quiet* (#1099).

    One number for everything used to be the whole rule. Now a status can have its own, and
    what the application was applied through can have its own, and the order is fixed: the
    status's number, else the channel's, else the usual one. An empty mapping means none of
    that, and the rule is the single number it always was -- the same SQL, word for word.
    """

    days: int
    by_status: dict = field(default_factory=dict)
    by_channel: dict = field(default_factory=dict)

    @classmethod
    def of(cls, after) -> QuietRule:
        """A rule from a rule, or from the bare number every caller used to pass."""
        return after if isinstance(after, QuietRule) else cls(days=after)

    @property
    def varies(self) -> bool:
        """Whether any application is held to a number other than the usual one."""
        return any(
            days != self.days for days in (*self.by_status.values(), *self.by_channel.values())
        )

    def days_for(self, status: str, channel: str) -> tuple[int, str]:
        """The days for one application, and which setting gave them: status, channel, usual."""
        if status in self.by_status:
            return self.by_status[status], "status"
        if channel and channel in self.by_channel:
            return self.by_channel[channel], "channel"
        return self.days, "usual"

    def silence(self, now) -> Q:
        """Nothing for as long as this rule asks of each row, as one condition.

        A disjunction over the numbers set, each guarded by the ones that win over it, so a
        status's number shadows a channel's and both shadow the usual one. It stays inside
        the one statement: no query per status, per channel, per person or per row.
        """

        def before(days: int) -> Q:
            return Q(last_activity_at__lt=now - timezone.timedelta(days=days))

        statuses = {key: days for key, days in self.by_status.items() if key in QUIET_STATUSES}
        channels = dict(self.by_channel)
        if not statuses and not channels:
            return before(self.days)
        either = Q()
        for status, days in sorted(statuses.items()):
            either |= Q(status=status) & before(days)
        not_by_status = ~Q(status__in=sorted(statuses)) if statuses else Q()
        for channel, days in sorted(channels.items()):
            either |= not_by_status & Q(channel=channel) & before(days)
        usual = not_by_status & before(self.days)
        if channels:
            usual &= ~Q(channel__in=sorted(channels))
        return either | usual


def quiet_condition(after_days: int | QuietRule, at=None) -> Q:
    """What *gone quiet* means, as one condition (#231).

    Open, actually sent, nothing for as many days as the rule asks of it, and nothing planned
    -- no reminder ahead, no interview waiting for an outcome. Written once and used twice:
    `quiet()` filters by it and `with_quiet_flag()` marks rows with it, so a board badge
    saying *quiet* and a dashboard block listing the quiet ones can never come to disagree.
    ``after_days`` is a `QuietRule`, or the one number for every application (#1099).

    It reads the annotations `with_activity` makes, so it is only meaningful on a queryset
    that has been through it. Both callers do that themselves.
    """
    now = at or timezone.now()
    return (
        Q(status__in=list(QUIET_STATUSES))
        & QuietRule.of(after_days).silence(now)
        & Q(has_future_reminder=False)
        & Q(has_unsettled_interview=False)
    )


#: Statuses that mean the application was actually sent (#222).
#:
#: `applied_at` used to be written only on the literal *Applied*, so anybody who recorded a
#: reply they already had — straight to *Interviewing*, or to *Rejected* — had an application
#: that counted nowhere: not in the sent figure, the reply times, the sources, the months, or
#: the report an employment office reads. Reaching any of these says it went out, whatever it
#: was called by the time it was written down.
#:
#: *Withdrawn* is the one that does not: a draft abandoned before it was ever sent ends there,
#: and stamping it would invent an application. Withdrawing something already sent keeps the
#: date it already has.
SENT_STATUSES = frozenset(set(Status.values) - {Status.DRAFT, Status.WITHDRAWN})

#: The order columns appear on the board, left to right.
BOARD_STATUSES = (
    Status.DRAFT,
    Status.APPLIED,
    Status.ACKNOWLEDGED,
    Status.SCREENING,
    Status.INTERVIEWING,
    Status.ASSESSMENT,
    Status.OFFER,
)

#: The statuses an application *ends* at without having been won (#239). *Accepted* is
#: settled too, and is not here: nobody asks why an application that was accepted ended.
END_STATUSES = frozenset({Status.REJECTED, Status.WITHDRAWN, Status.GHOSTED})


class EndReason(models.TextChoices):
    """Why an application ended, where somebody knows (#239).

    Listings have kept a reason for being discarded since they existed; a rejection and a
    withdrawal had none, so the funnel could say where applications stop and never why.
    Six, deliberately few: a list long enough to be exact is a list nobody picks from, and
    *Other* with the note beside it takes whatever the five do not.

    The reason is a column of the **timeline entry** that ended the application, not of the
    application. An application can end, reopen and end again, for a different reason each
    time, and a field on the row would keep only the last and say nothing of when.
    """

    PAY = "pay", _("The pay")
    LOCATION = "location", _("The location")
    NOT_A_MATCH = "not_a_match", _("Not a match")
    FILLED_INTERNALLY = "filled_internally", _("Filled internally")
    MY_CHOICE = "my_choice", _("My own choice")
    OTHER = "other", _("Other")


class Channel(models.TextChoices):
    COMPANY_SITE = "company_site", _("Company website")
    JOB_BOARD = "job_board", _("Job board")
    #: The listings of the public employment service the person is registered with, so
    #: the report can say how many came from the office's own board -- which is the
    #: number the office asks first (#202).
    EMPLOYMENT_SERVICE = "employment_service", _("Public employment service")
    EMAIL = "email", _("Email")
    REFERRAL = "referral", _("Referral")
    RECRUITER = "recruiter", _("Recruiter")
    EVENT = "event", _("Event or fair")
    OTHER = "other", _("Other")


class Priority(models.IntegerChoices):
    LOW = 1, _("Low")
    NORMAL = 2, _("Normal")
    HIGH = 3, _("High")


class ApplicationQuerySet(models.QuerySet):
    def for_user(self, user) -> ApplicationQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(owner=user)

    def open(self) -> ApplicationQuerySet:
        return self.filter(open_condition())

    def closed(self) -> ApplicationQuerySet:
        return self.exclude(open_condition())

    def with_display_data(self) -> ApplicationQuerySet:
        """Load what every list and board template reads, in one round trip."""
        return (
            self.select_related("posting", "posting__company")
            .prefetch_related("tags")
            .with_next_interview()
        )

    def with_salary_order(self) -> ApplicationQuerySet:
        """Annotate a yearly figure to sort salaries by, within a currency (#224).

        Sorting on the raw number put an hourly rate below every annual one and mixed
        currencies together, so the column ordered by nothing anybody would recognise. The
        figures are brought to a year here; the *currency* is sorted on first, because
        turning one into another needs a rate, a rate needs the network, and a wrong rate
        would be a number Postulo invented and then showed as a fact.

        The hours and days are the conventional full-time year -- 1,680 hours, 220 days --
        not anybody's actual contract. It is for ordering a column, not for pay.
        """
        yearly = Case(
            When(posting__salary_period=SalaryPeriod.HOUR, then=Value(1680)),
            When(posting__salary_period=SalaryPeriod.DAY, then=Value(220)),
            When(posting__salary_period=SalaryPeriod.MONTH, then=Value(12)),
            default=Value(1),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
        return self.annotate(
            salary_year_max=F("posting__salary_max") * yearly,
            salary_year_min=F("posting__salary_min") * yearly,
        )

    def with_table_data(self) -> ApplicationQuerySet:
        """Annotate what the optional table columns show: the last activity and the next reminder.

        Subqueries rather than joins, for the same reason as the interview: they compose.
        """
        queryset = self.with_salary_order()
        next_reminder = (
            Reminder.objects.filter(application=OuterRef("pk"), done_at__isnull=True)
            .order_by("due_at")
            .values("due_at")[:1]
        )
        return queryset.with_activity().annotate(next_reminder_at=Subquery(next_reminder))

    def with_activity(self, at=None) -> ApplicationQuerySet:
        """Annotate ``last_activity_at`` and ``has_future_reminder``, once.

        The last activity is the latest timeline entry, falling back to the date applied
        and then the date recorded, so every application has one. Annotations already
        present are left alone, so this composes with ``with_display_data``.
        """
        queryset = self
        present = self.query.annotations
        if "last_activity_at" not in present:
            last_event = (
                ApplicationEvent.objects.filter(application=OuterRef("pk"))
                .order_by("-occurred_at")
                .values("occurred_at")[:1]
            )
            queryset = queryset.annotate(
                last_activity_at=Coalesce(Subquery(last_event), F("applied_at"), F("created_at"))
            )
        if "has_future_reminder" not in present:
            ahead = Reminder.objects.filter(
                application=OuterRef("pk"), done_at__isnull=True, due_at__gt=at or Now()
            )
            queryset = queryset.annotate(has_future_reminder=Exists(ahead))
        if "next_interview_at" not in present:
            queryset = queryset.with_next_interview(at=at)
        if "has_unsettled_interview" not in present:
            # Any interview still marked *scheduled*, whether or not its time has passed.
            # `next_interview_at` deliberately stops at the ones still ahead, because it is
            # what the "next interview" column shows -- but an interview that happened
            # yesterday and has not been given an outcome is an application waiting on
            # somebody, which is the opposite of one gone quiet (#224).
            waiting = Interview.objects.filter(
                application=OuterRef("pk"), outcome=InterviewOutcome.SCHEDULED
            )
            queryset = queryset.annotate(has_unsettled_interview=Exists(waiting))
        return queryset

    def quiet(self, after_days: int | QuietRule, at=None) -> ApplicationQuerySet:
        """Open, sent, nothing for ``after_days`` days (or what the rule asks), nothing planned.

        The one predicate behind every mention of *quiet*: the dashboard block, the board
        badge, the table filter, the figures and the notifier all call this.
        """
        now = at or timezone.now()
        return self.with_activity(at=now).filter(quiet_condition(after_days, at=now))

    def with_quiet_flag(self, after_days: int | QuietRule, at=None) -> ApplicationQuerySet:
        """Annotate ``is_quiet`` rather than asking a second query which rows are (#231).

        The board drew its badge by running `quiet()` over the whole set and comparing
        primary keys -- which is the same four subqueries a second time, on a page that had
        already annotated all of them. The condition is the same object either way, so the
        badge cannot come to mean something the block and the filter do not.
        """
        now = at or timezone.now()
        return self.with_activity(at=now).annotate(
            is_quiet=Case(
                When(quiet_condition(after_days, at=now), then=Value(True)),
                default=Value(False),
                output_field=BooleanField(),
            )
        )

    def with_stage(self) -> ApplicationQuerySet:
        """Annotate ``stage``: the stage its status is in (`applications.stages`, #1191)."""
        if "stage" in self.query.annotations:
            return self
        from . import stages

        return self.annotate(stage=stages.expression("status"))

    def with_stage_entered(self) -> ApplicationQuerySet:
        """Annotate ``stage_entered_at``: when the application entered the stage it is in (#1200).

        Read from the timeline, which is the truth: the newest status entry that moved it
        *into* its stage from another. Moving within a stage -- *Applied* to *Acknowledged*,
        *Interviewing* to *Assessment* -- is not entering it, so the count goes on; nor is
        an entry from a status to itself, which is a reason learnt after an ending
        (`services._say_why`). Moving away and back counts from the move back.

        An application whose timeline has no such entry -- created at its status, or brought
        in without a history -- counts from when it was recorded. One subquery, so the
        board's cards cost nothing each; `days_in_stage` turns it into days.
        """
        if "stage_entered_at" in self.query.annotations:
            return self
        from . import stages

        entered = (
            ApplicationEvent.objects.filter(application=OuterRef("pk"))
            .exclude(to_status="")
            .alias(to_stage=stages.expression("to_status"))
            .alias(from_stage=stages.expression("from_status"))
            .filter(to_stage=OuterRef("stage"))
            .exclude(from_stage=F("to_stage"))
            .order_by("-occurred_at", "-pk")
            .values("occurred_at")[:1]
        )
        return self.with_stage().annotate(
            stage_entered_at=Coalesce(Subquery(entered), F("created_at"))
        )

    def with_status_log(self) -> ApplicationQuerySet:
        """Load each application's status entries beside it, in one query for the page.

        How an application ended is read from its timeline (#239), and a list that asked
        each row for its own would ask once per row. Kept under a name of its own rather
        than as ``events``, so a caller that wants the whole timeline still gets all of it.
        """
        entries = ApplicationEvent.objects.exclude(to_status="")
        return self.prefetch_related(models.Prefetch("events", entries, to_attr="status_log"))

    def with_next_interview(self, at=None) -> ApplicationQuerySet:
        """Annotate ``next_interview_at``: the start of the soonest interview still ahead.

        A subquery rather than a join with ``Min``, so it composes with any other
        annotation without multiplying rows. ``at`` is the moment "ahead" is measured from,
        so that a caller reasoning about another one -- and a test -- gets a straight answer
        instead of the database's clock.
        """
        upcoming = (
            Interview.objects.filter(
                application=OuterRef("pk"),
                outcome=InterviewOutcome.SCHEDULED,
                ends_at__gte=at or Now(),
            )
            .order_by("starts_at")
            .values("starts_at")[:1]
        )
        return self.annotate(next_interview_at=Subquery(upcoming))


class Application(OwnedModel):
    """One attempt at one posting."""

    posting = models.ForeignKey(
        JobPosting,
        on_delete=models.CASCADE,
        related_name="applications",
        verbose_name=_("posting"),
    )
    status = models.CharField(
        _("status"), max_length=20, choices=Status, default=Status.DRAFT, db_index=True
    )
    channel = models.CharField(_("applied through"), max_length=20, choices=Channel, blank=True)
    priority = models.IntegerField(_("priority"), choices=Priority, default=Priority.NORMAL)

    applied_at = models.DateTimeField(
        _("applied on"),
        null=True,
        blank=True,
        help_text=_("Set automatically the first time the status becomes “Applied”."),
    )
    deadline = models.DateField(_("deadline"), null=True, blank=True)
    closed_at = models.DateTimeField(_("closed on"), null=True, blank=True)

    contact = models.ForeignKey(
        Contact,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="applications",
        verbose_name=_("main contact"),
    )
    #: Which part of the employer this was aimed at (#138).
    #:
    #: **The finer attachment enriches the existing one rather than replacing it.** The
    #: posting keeps its company and that column stays required, so every application has
    #: exactly one employer however this is set -- which is what makes the whole structure
    #: safe to switch off. Were the employer link itself polymorphic instead, turning the
    #: plugin off would leave applications attached to departments with no company to fall
    #: back to, and a plugin toggle that breaks a page is not a toggle.
    #:
    #: `SET_NULL` for the same reason a contact is: a team being renamed out of existence
    #: must not take the attempt with it.
    department = models.ForeignKey(
        "jobs.Department",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="applications",
        verbose_name=_("department"),
        help_text=_("Which part of the employer this was for, if you know."),
    )
    #: Who put the person forward (#239). *Referral* has been a channel since the
    #: beginning and nothing recorded who, so a search could say that referrals work and
    #: never whose did. Any of the owner's contacts -- a referrer is as often a friend at
    #: another company, or at none, as somebody at this one. `SET_NULL` for the reason the
    #: main contact is: the person going must not take the attempt with them.
    referred_by = models.ForeignKey(
        Contact,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="referrals",
        verbose_name=_("referred by"),
    )
    #: The recruitment agency it went through, where one did (#239). **The posting's
    #: company stays the employer**: an agency is deliberately not a kind of company
    #: (`jobs.CompanyKind`), because its listings are applied to like anybody's, and this
    #: is how a search run mostly through two agencies can be compared by agency without
    #: the employer ever becoming one. Any of the owner's companies may be named, so a
    #: stored row is never invalid; the form *offers* the intermediaries first -- companies
    #: in NACE division 78 and the public employment service (`jobs.roles`) -- and keeps
    #: the rest behind "Show every company" (#671).
    through_agency = models.ForeignKey(
        "jobs.Company",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="placements",
        verbose_name=_("through agency"),
    )
    tags = models.ManyToManyField(
        Tag, blank=True, related_name="applications", verbose_name=_("tags")
    )
    sent_links = models.ManyToManyField(
        "resume.Link",
        blank=True,
        related_name="sent_with",
        verbose_name=_("links sent"),
        help_text=_("Portfolios, profiles and videos you pointed them at."),
    )
    sent_uploads = models.ManyToManyField(
        "documents.UploadedDocument",
        blank=True,
        related_name="applications",
        verbose_name=_("files sent"),
        help_text=_("Files you already had, as opposed to documents Postulo rendered."),
    )
    #: When the silence on this application was last announced to its owner. Compared with
    #: the last activity, so a silence is announced once and a new one is announced again.
    quiet_announced_at = models.DateTimeField(_("quiet announced on"), null=True, blank=True)

    objects = ApplicationQuerySet.as_manager()

    class Meta:
        verbose_name = _("application")
        verbose_name_plural = _("applications")
        ordering = ("-created_at",)
        indexes = [models.Index(fields=("owner", "status"))]

    def __str__(self) -> str:
        return f"{self.posting.title} — {self.posting.company.name}"

    def get_absolute_url(self) -> str:
        return reverse("applications:detail", args=[self.pk])

    def clean(self) -> None:
        """A department has to belong to the employer this application was sent to.

        Anywhere in that employer's *group*, not only at the company on the posting: an
        application through the Irish arm can be for the group's engineering team, and
        refusing that would make the tree decorative. Anywhere outside it is a mistake, and
        one worth naming rather than silently clearing.
        """
        super().clean()
        if self.department_id is None or self.posting_id is None:
            return
        allowed = {company.pk for company in self.posting.company.group_members()}
        if self.department.company_id not in allowed:
            raise ValidationError(
                {
                    "department": _(
                        "%(department)s is at %(company)s, which is not part of the same "
                        "employer as this posting."
                    )
                    % {
                        "department": self.department.name,
                        "company": self.department.company.name,
                    }
                }
            )

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def ending(self):
        """How this ended -- where it had got to, and why -- or nothing while it has not.

        Read from the timeline every time and stored nowhere (#239): the log is the truth,
        and a column kept beside it would be a second account of the same thing.
        """
        from . import endings

        return endings.of(self)

    @property
    def company(self):
        return self.posting.company

    @property
    def group(self):
        """The employer at the top of the chain. The same company where there is no tree."""
        return self.posting.company.group

    @property
    def days_since_applied(self) -> int | None:
        """How long this has been outstanding, for the "chase it up" nudge."""
        if self.applied_at is None:
            return None
        return (timezone.now() - self.applied_at).days

    @property
    def days_since_activity(self) -> int | None:
        """Days since anything happened, when the queryset annotated the last activity."""
        last = getattr(self, "last_activity_at", None)
        if last is None:
            return None
        return (timezone.now() - last).days


class EventKind(models.TextChoices):
    STATUS_CHANGE = "status_change", _("Status change")
    NOTE = "note", _("Note")
    EMAIL_SENT = "email_sent", _("Email sent")
    EMAIL_RECEIVED = "email_received", _("Email received")
    CALL = "call", _("Call")
    INTERVIEW = "interview", _("Interview")
    INTERVIEW_SCHEDULED = "interview_scheduled", _("Interview scheduled")
    INTERVIEW_CANCELLED = "interview_cancelled", _("Interview cancelled")
    INTERVIEW_NO_SHOW = "interview_no_show", _("Interview no-show")
    ASSESSMENT = "assessment", _("Assessment or test")
    OFFER = "offer", _("Offer received")
    REJECTION = "rejection", _("Rejection received")
    FOLLOW_UP = "follow_up", _("Followed up")
    OTHER = "other", _("Other")


#: Kinds the record writes for itself. Offering them to be typed would let the log
#: contradict the field or the interview they describe.
SYSTEM_EVENT_KINDS = frozenset(
    {
        EventKind.STATUS_CHANGE,
        EventKind.INTERVIEW_SCHEDULED,
        EventKind.INTERVIEW_CANCELLED,
        EventKind.INTERVIEW_NO_SHOW,
    }
)


class ApplicationEventQuerySet(models.QuerySet):
    def for_user(self, user) -> ApplicationEventQuerySet:
        """Scope through the parent application.

        Events carry no owner of their own: duplicating it would create a second source
        of truth that could drift out of step with the application it belongs to.
        """
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(application__owner=user)


class ApplicationEvent(models.Model):
    """One thing that happened, recorded once and never edited away.

    Events are append-only by convention rather than by database constraint: the
    interface offers no way to alter one, because a timeline you can quietly rewrite is
    worth very little when you are trying to work out what went wrong.
    """

    application = models.ForeignKey(
        Application, on_delete=models.CASCADE, related_name="events", verbose_name=_("application")
    )
    kind = models.CharField(_("type"), max_length=20, choices=EventKind, default=EventKind.NOTE)
    occurred_at = models.DateTimeField(_("happened on"), default=timezone.now, db_index=True)
    summary = models.CharField(_("summary"), max_length=250, blank=True)
    body = models.TextField(_("details"), blank=True)

    from_status = models.CharField(_("from status"), max_length=20, choices=Status, blank=True)
    to_status = models.CharField(_("to status"), max_length=20, choices=Status, blank=True)
    #: Why the application ended, on the entry that says it did (#239). Empty on every
    #: other entry, and on an ending nobody gave a reason for -- which is most of them,
    #: because an employer that says why is the exception. The note that goes with *Other*
    #: is this entry's own ``body``.
    end_reason = models.CharField(_("why it ended"), max_length=20, choices=EndReason, blank=True)
    #: The interview this entry was written for, when settling one wrote it (#448). What the
    #: counters go by instead of the moment: an interview that is moved or settled again
    #: keeps what was logged, and is still one interview. Cleared if the interview is
    #: deleted, so the entry stays in the log.
    interview = models.ForeignKey(
        "applications.Interview",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="events",
        verbose_name=_("interview"),
    )

    #: Who wrote it when it was not the person at the keyboard: "API token laptop-agent".
    #: Blank means the person themselves, which is nearly always.
    actor = models.CharField(_("recorded by"), max_length=120, blank=True)

    created_at = models.DateTimeField(_("recorded on"), auto_now_add=True)

    objects = ApplicationEventQuerySet.as_manager()

    class Meta:
        verbose_name = _("event")
        verbose_name_plural = _("events")
        ordering = ("-occurred_at", "-pk")
        indexes = [
            # The hottest subquery in the project: *the latest entry for this application*,
            # which the table, the board, the dashboard and "gone quiet" all ask, once per
            # row. Ordered descending because that is the direction it is read in, and both
            # columns together because an index on `application` alone still leaves the
            # database sorting the entries it found (#231).
            models.Index(fields=("application", "-occurred_at"), name="event_latest_per_app"),
        ]

    def __str__(self) -> str:
        return self.summary or self.get_kind_display()


def _mint_uid() -> str:
    """A calendar identifier: minted once, never changed, so a sync recognises the meeting."""
    return f"{uuid.uuid4()}@postulo"


mint_uid = _mint_uid


class ReminderQuerySet(models.QuerySet):
    def for_user(self, user) -> ReminderQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(owner=user)

    def outstanding(self) -> ReminderQuerySet:
        """Not done, and not retired by the plugin that placed it (#887)."""
        return self.filter(done_at__isnull=True, retired_at__isnull=True)

    def due(self, at=None) -> ReminderQuerySet:
        """Outstanding reminders whose moment has arrived."""
        return self.outstanding().filter(due_at__lte=at or timezone.now())


class Reminder(OwnedModel):
    """A nudge to do something about an application on a particular day."""

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="reminders",
        null=True,
        blank=True,
        verbose_name=_("application"),
    )
    summary = models.CharField(_("what to do"), max_length=250)
    due_at = models.DateTimeField(_("when"), db_index=True)
    done_at = models.DateTimeField(_("done on"), null=True, blank=True)
    #: When its falling due was announced through the person's notifiers, if it was.
    notified_at = models.DateTimeField(_("notified on"), null=True, blank=True)
    #: Stable across edits and across an export, so a task a calendar was given once is
    #: found again and not made a second time (#661).
    uid = models.CharField(_("calendar identifier"), max_length=64, default=_mint_uid)
    #: The plugin that placed it, by name: blank for a reminder a person made, or read from a
    #: calendar file. Drawn beside the entry, so the person sees where it came from (#887).
    source = models.CharField(_("placed by"), max_length=60, blank=True)
    #: What the plugin said about it, shown with it. A person's own reminders have none.
    note = models.TextField(_("note"), blank=True)
    #: When the plugin that placed it ended it, or was removed. A retired entry is kept and
    #: neither drawn nor announced; the plugin placing it again brings it back (#887).
    retired_at = models.DateTimeField(_("retired on"), null=True, blank=True)
    #: Who last made, changed, moved, ticked or unticked it, when that was not the person
    #: themselves: an API token, a calendar file, a plugin keeping a phone's task list in step.
    #: Blank for the person's own hand. Drawn beside it in words, as a timeline entry's actor
    #: is, so a reminder ticked off by a phone says so (#331). Written by the services in
    #: `applications.services` and nowhere else.
    actor = models.CharField(_("changed by"), max_length=120, blank=True)

    objects = ReminderQuerySet.as_manager()

    class Meta:
        verbose_name = _("reminder")
        verbose_name_plural = _("reminders")
        ordering = ("due_at",)
        indexes = [
            # *Has this application anything planned* -- outstanding, soonest first. Asked
            # per application by `with_activity` and by the quiet predicate (#231).
            models.Index(fields=("application", "done_at", "due_at"), name="reminder_next_per_app"),
        ]
        constraints = [
            # Per calendar, which is per person, as an interview's is.
            models.UniqueConstraint(fields=("owner", "uid"), name="reminder_uid_per_owner"),
        ]

    def __str__(self) -> str:
        return self.summary

    @property
    def is_done(self) -> bool:
        return self.done_at is not None

    @property
    def is_overdue(self) -> bool:
        return not self.is_done and self.due_at <= timezone.now()

    def complete(self) -> None:
        """Tick it off now, with nobody named. What a test sets a scene with; everything
        Postulo itself does goes through `complete_reminder`, which records who did (#331)."""
        if self.done_at is None:
            self.done_at = timezone.now()
            self.save(update_fields=["done_at", "updated_at"])


class InterviewKind(models.TextChoices):
    PHONE = "phone", _("Phone screen")
    VIDEO = "video", _("Video call")
    ONSITE = "onsite", _("On site")
    PANEL = "panel", _("Panel")
    ASSESSMENT = "assessment", _("Assessment or test")
    OTHER = "other", _("Other")


class InterviewOutcome(models.TextChoices):
    SCHEDULED = "scheduled", _("Scheduled")
    DONE = "done", _("Held")
    CANCELLED = "cancelled", _("Cancelled")
    NO_SHOW = "no_show", _("They did not show up")


#: Outcomes under which the meeting is over, one way or another.
SETTLED_OUTCOMES = frozenset(
    {InterviewOutcome.DONE, InterviewOutcome.CANCELLED, InterviewOutcome.NO_SHOW}
)


class InterviewQuerySet(models.QuerySet):
    def for_user(self, user) -> InterviewQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(owner=user)

    def scheduled(self) -> InterviewQuerySet:
        """Interviews nobody has recorded an outcome for yet."""
        return self.filter(outcome=InterviewOutcome.SCHEDULED)

    def upcoming(self, at=None) -> InterviewQuerySet:
        """Scheduled interviews that have not finished yet, soonest first."""
        return (
            self.scheduled().filter(ends_at__gte=at or timezone.now()).order_by("starts_at", "pk")
        )

    def awaiting_outcome(self, at=None) -> InterviewQuerySet:
        """Scheduled interviews whose time has passed: the person should say how it went."""
        return self.scheduled().filter(ends_at__lt=at or timezone.now())

    def with_display_data(self) -> InterviewQuerySet:
        return self.select_related(
            "application", "application__posting", "application__posting__company"
        ).prefetch_related("contacts")


class Interview(OwnedModel):
    """A meeting with the other side: a start, an end, a place, the people, and a kind.

    A timeline entry says an interview *happened*; this says one *will*, which is what a
    calendar, a reminder and a "coming up" list all need. The log stays the truth about
    what took place: scheduling one writes an entry, and so does settling it.
    """

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="interviews",
        verbose_name=_("application"),
    )
    kind = models.CharField(
        _("type"), max_length=20, choices=InterviewKind, default=InterviewKind.VIDEO
    )
    starts_at = models.DateTimeField(_("starts"), db_index=True)
    ends_at = models.DateTimeField(_("ends"))
    location = models.CharField(
        _("where"),
        max_length=500,
        blank=True,
        help_text=_("An address, or the link to the call."),
    )
    contacts = models.ManyToManyField(
        Contact, blank=True, related_name="interviews", verbose_name=_("who you are meeting")
    )
    notes = models.TextField(_("preparation notes"), blank=True)
    outcome = models.CharField(
        _("outcome"),
        max_length=20,
        choices=InterviewOutcome,
        default=InterviewOutcome.SCHEDULED,
        db_index=True,
    )
    #: Stable across edits, so a calendar that imported the meeting once can find it again.
    uid = models.CharField(_("calendar identifier"), max_length=64, default=_mint_uid)
    #: The nudge made when it was scheduled, if one was. Cancelling the interview settles it.
    reminder = models.OneToOneField(
        Reminder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interview",
        verbose_name=_("reminder"),
    )

    objects = InterviewQuerySet.as_manager()

    class Meta:
        verbose_name = _("interview")
        verbose_name_plural = _("interviews")
        ordering = ("starts_at", "pk")
        indexes = [
            # The other half of *anything planned*: the soonest meeting nobody has recorded
            # an outcome for. `next_interview_at` annotates it on every row of the table and
            # every card on the board (#231).
            models.Index(
                fields=("application", "outcome", "starts_at"), name="interview_next_per_app"
            ),
        ]
        constraints = [
            # Unique per calendar, which is per person: two people importing the same
            # archive each keep the identifier their own calendar already knows.
            models.UniqueConstraint(fields=("owner", "uid"), name="interview_uid_per_owner"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} — {self.application}"

    def get_absolute_url(self) -> str:
        return reverse("applications:interview_detail", args=[self.pk])

    @property
    def is_scheduled(self) -> bool:
        return self.outcome == InterviewOutcome.SCHEDULED

    @property
    def is_settled(self) -> bool:
        return self.outcome in SETTLED_OUTCOMES

    @property
    def is_over(self) -> bool:
        """Whether its time has passed, whatever was recorded about it."""
        return self.ends_at < timezone.now()

    def _people(self):
        """The names, joined with the language's own separator, each isolated for bidi."""
        names = [(person.name,) for person in self.contacts.all()]
        if not names:
            return None
        separator = pgettext("separator between the names of the people at an interview", ", ")
        return format_html_join(separator, "<bdi>{}</bdi>", names)

    @property
    def with_people(self) -> str:
        """ "with Ana, Rui", to follow a place on the interview list; empty with nobody."""
        people = self._people()
        if people is None:
            return ""
        return sentence(
            pgettext(
                "introduces the people at an interview, after its place; {people} is their names",
                "with {people}",
            ),
            people=people,
        )

    @property
    def with_people_line(self) -> str:
        """ "With Ana, Rui", a line of its own on the application page; empty with nobody."""
        people = self._people()
        if people is None:
            return ""
        return sentence(
            pgettext(
                "introduces the people at an interview, on a line of its own; "
                "{people} is their names",
                "With {people}",
            ),
            people=people,
        )

    @property
    def awaits_outcome(self) -> bool:
        return self.is_scheduled and self.is_over

    @property
    def is_link(self) -> bool:
        """Whether the place is somewhere to click rather than somewhere to go."""
        return self.location.startswith(("http://", "https://"))

    @property
    def duration(self):
        return self.ends_at - self.starts_at


class AppointmentHow(models.TextChoices):
    """How an appointment with an employment service is held (#888)."""

    IN_PERSON = "in_person", _("In person")
    PHONE = "phone", _("By phone")
    VIDEO = "video", _("By video")


class AppointmentQuerySet(models.QuerySet):
    def for_user(self, user) -> AppointmentQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(owner=user)

    def with_display_data(self) -> AppointmentQuerySet:
        return self.select_related("company", "contact", "reminder")

    def upcoming(self, at=None) -> AppointmentQuerySet:
        """Appointments that have not finished yet, soonest first."""
        return self.filter(ends_at__gte=at or timezone.now()).order_by("starts_at", "pk")


class Appointment(OwnedModel):
    """A meeting with an adviser at a public employment service, typed by hand (#888).

    A person registered with France Travail, the Bundesagentur für Arbeit or IEFP has meetings
    with an adviser, and no service publishes a job seeker's own appointments, so there is
    nowhere to read them from. An :class:`Interview` is about an application and its outcome,
    stages and timeline mean nothing here; this is a date, a place and the adviser, with what
    was said afterwards.

    It belongs to a company of the kind *Public employment service*, and to the adviser as a
    contact at that company when they are recorded. It is a kind of its own on the calendar,
    in the diary feed and in the report addressed to the adviser (*meetings attended*).
    """

    company = models.ForeignKey(
        "jobs.Company",
        on_delete=models.CASCADE,
        related_name="appointments",
        verbose_name=_("employment service"),
    )
    #: The adviser, when recorded. They may move on or be erased; the appointment stays.
    contact = models.ForeignKey(
        "jobs.Contact",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointments",
        verbose_name=_("adviser"),
    )
    starts_at = models.DateTimeField(_("starts"), db_index=True)
    ends_at = models.DateTimeField(_("ends"), null=True, blank=True)
    how = models.CharField(
        _("how"), max_length=20, choices=AppointmentHow, default=AppointmentHow.IN_PERSON
    )
    place = models.CharField(
        _("where"),
        max_length=500,
        blank=True,
        help_text=_("An address, a telephone number or the link to the call."),
    )
    notes = models.TextField(_("preparation notes"), blank=True)
    outcome_notes = models.TextField(_("what was agreed"), blank=True)
    #: Whether the meeting took place, for the report's *meetings attended*. Nothing is
    #: assumed from the date: a meeting in the past is attended only when somebody says so.
    attended = models.BooleanField(_("attended"), default=False)
    #: Stable across edits, so a calendar that imported the meeting once can find it again.
    uid = models.CharField(_("calendar identifier"), max_length=64, default=_mint_uid)
    #: The nudge made when it was entered, if one was. Moving the appointment moves it.
    reminder = models.OneToOneField(
        Reminder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointment",
        verbose_name=_("reminder"),
    )

    objects = AppointmentQuerySet.as_manager()

    class Meta:
        verbose_name = _("appointment")
        verbose_name_plural = _("appointments")
        ordering = ("starts_at", "pk")
        constraints = [
            models.UniqueConstraint(fields=("owner", "uid"), name="appointment_uid_per_owner"),
        ]

    def __str__(self) -> str:
        when = formats.date_format(timezone.localtime(self.starts_at), "DATETIME_FORMAT")
        return f"{self.company.name} — {when}"

    def get_absolute_url(self) -> str:
        return reverse("applications:appointment_update", args=[self.pk])

    @property
    def is_link(self) -> bool:
        """Whether the place is somewhere to click rather than somewhere to go."""
        return self.place.startswith(("http://", "https://"))

    @property
    def is_over(self) -> bool:
        return (self.ends_at or self.starts_at) < timezone.now()

    @property
    def length(self):
        return (self.ends_at - self.starts_at) if self.ends_at else None


class SubscriptionColour(models.TextChoices):
    """The tones a subscribed calendar may be drawn in (#1098).

    The calendar's own palette (`agenda.TONES`), so every one already holds 4.5:1 against
    its ground in both themes; the values are the stylesheet's names and the words are the
    tags'. Grey first, the default: it is the one no kind of the person's own is drawn in.
    """

    GREY = "grey", _("Grey")
    BLUE = "sky", _("Blue")
    TEAL = "teal", _("Teal")
    AMBER = "amber", _("Amber")
    ROSE = "rose", _("Rose")
    VIOLET = "violet", _("Violet")


class SubscriptionInterval(models.IntegerChoices):
    """How often a subscribed calendar is read again, in minutes: the sync connections' words."""

    HOURLY = 60, _("Every hour")
    FOUR_HOURS = 240, _("Every four hours")
    DAILY = 1440, _("Once a day")


class CalendarSubscriptionQuerySet(models.QuerySet):
    def for_user(self, user) -> CalendarSubscriptionQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(owner=user)


class CalendarSubscription(OwnedModel):
    """A calendar somebody else keeps, read again on an interval and drawn read-only (#1098).

    An employment office's appointments, a training provider's sessions, a calendar a career
    coach shares: they keep changing, and importing a file once (#661) does not follow them.
    The scheduler reads the address again every ``interval`` minutes and replaces what it held
    (`SubscribedEvent`); nothing read here is ever written anywhere else unless the person turns
    one entry into an appointment or an interview of their own.

    **The address is a secret.** A shared calendar's address usually carries the token that
    opens it, so it is kept encrypted as a connection's password is (`plugins.secrets`), shown
    back only as its site (`shown_address`), never logged, and left out of the export, which
    carries no connection's secrets either.
    """

    name = models.CharField(_("name"), max_length=120)
    address_encrypted = models.TextField(_("address"), blank=True, editable=False)
    colour = models.CharField(
        _("colour"), max_length=10, choices=SubscriptionColour, default=SubscriptionColour.GREY
    )
    interval = models.PositiveIntegerField(
        _("read it again"), choices=SubscriptionInterval, default=SubscriptionInterval.HOURLY
    )
    #: When it was last read, whether or not that worked: what the interval counts from.
    fetched_at = models.DateTimeField(_("last read"), null=True, blank=True)
    last_ok_at = models.DateTimeField(_("last worked"), null=True, blank=True)
    last_error = models.TextField(_("last error"), blank=True)
    #: What the last reading that worked left out, and why, in the person's words.
    left_out = models.JSONField(_("left out"), default=dict, blank=True)

    objects = CalendarSubscriptionQuerySet.as_manager()

    class Meta:
        verbose_name = _("calendar subscription")
        verbose_name_plural = _("calendar subscriptions")
        ordering = ("name", "pk")

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("applications:subscription_list")

    @property
    def address(self) -> str:
        """The address in full, for the fetch and nothing else. Empty when it cannot be read."""
        from postulo.plugins.secrets import TEXT_PREFIX, SecretsUnreadable, decrypt_text

        if not self.address_encrypted.startswith(TEXT_PREFIX):
            return ""
        try:
            return decrypt_text(self.address_encrypted)
        except SecretsUnreadable:
            return ""

    @address.setter
    def address(self, value: str) -> None:
        from postulo.plugins.secrets import encrypt_text

        self.address_encrypted = encrypt_text(value) if value else ""

    @property
    def shown_address(self) -> str:
        """The address as a page shows it: its site, and nothing of the path that opens it."""
        from urllib.parse import urlsplit

        address = self.address
        if not address:
            return ""
        parts = urlsplit(address)
        host = parts.hostname or ""
        return f"{parts.scheme}://{host}/…" if host else "…"


class SubscribedEventQuerySet(models.QuerySet):
    def for_user(self, user) -> SubscribedEventQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(subscription__owner=user)


class SubscribedEvent(models.Model):
    """One event of a subscribed calendar, as it was last read (#1098).

    Replaced whole on every reading that works, so it is never edited: the calendar it came
    from is where it changes. Exactly one way of saying when is set, as in `ical_reader`: a
    moment (``starts_at``, and ``ends_at`` where it lasts) or a whole ``day``.
    """

    subscription = models.ForeignKey(
        CalendarSubscription,
        on_delete=models.CASCADE,
        related_name="events",
        verbose_name=_("calendar subscription"),
    )
    #: The identifier the calendar gave it, as it gave it.
    uid = models.CharField(_("calendar identifier"), max_length=255, blank=True)
    summary = models.CharField(_("summary"), max_length=250, blank=True)
    location = models.CharField(_("where"), max_length=500, blank=True)
    description = models.TextField(_("description"), blank=True)
    starts_at = models.DateTimeField(_("starts"), db_index=True)
    ends_at = models.DateTimeField(_("ends"), null=True, blank=True)
    #: A whole day, where the calendar gave a date and no time; ``starts_at`` is then its
    #: midnight in the zone the reading was made in, which is only for sorting.
    day = models.DateField(_("day"), null=True, blank=True)
    cancelled = models.BooleanField(_("cancelled"), default=False)

    objects = SubscribedEventQuerySet.as_manager()

    class Meta:
        verbose_name = _("subscribed event")
        verbose_name_plural = _("subscribed events")
        ordering = ("starts_at", "pk")

    def __str__(self) -> str:
        return self.summary or str(_("(untitled)"))

    def get_absolute_url(self) -> str:
        return reverse("applications:subscribed_event", args=[self.pk])

    @property
    def all_day(self) -> bool:
        return self.day is not None


class SuggestionStatus(models.TextChoices):
    PENDING = "pending", _("Waiting for review")
    ACCEPTED = "accepted", _("Accepted")
    DECLINED = "declined", _("Declined")


class SuggestionQuerySet(models.QuerySet):
    def for_user(self, user) -> SuggestionQuerySet:
        if user is None or not getattr(user, "is_authenticated", False):
            return self.none()
        return self.filter(owner=user)

    def pending(self) -> SuggestionQuerySet:
        return self.filter(status=SuggestionStatus.PENDING)

    def matched(self) -> SuggestionQuerySet:
        return self.filter(application__isnull=False)

    def unmatched(self) -> SuggestionQuerySet:
        return self.filter(application__isnull=True)


class Suggestion(OwnedModel):
    """Something a plugin thinks happened, waiting for a person to say whether it did.

    Nothing a plugin infers from outside — a mailbox, a calendar — is written into the
    record on a guess. It waits here, and accepting it writes it through the same
    services a person's own typing goes through, with the plugin named as the actor.

    ``external_id`` is what the source calls the thing it read. It makes filing
    idempotent per person and source, which is how a mailbox read every five minutes
    stops suggesting the same message for ever, whether it was accepted or declined.
    """

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="suggestions",
        verbose_name=_("application"),
        help_text=_("Empty when the source could not tell which application it is about."),
    )
    source = models.CharField(_("suggested by"), max_length=60)
    external_id = models.CharField(_("identifier at the source"), max_length=250, blank=True)

    kind = models.CharField(_("type"), max_length=20, choices=EventKind, default=EventKind.NOTE)
    summary = models.CharField(_("what it says"), max_length=250)
    body = models.TextField(_("detail"), blank=True)
    occurred_at = models.DateTimeField(_("happened"), default=timezone.now)
    suggested_status = models.CharField(
        _("suggested status"),
        max_length=20,
        choices=Status,
        blank=True,
        help_text=_("When accepting should also move the application."),
    )
    #: Dates an invitation offered, as text, for whoever schedules the interview.
    proposed_dates = models.JSONField(_("dates offered"), default=list, blank=True)
    #: Whatever the source wants to show the person: a sender, a subject, a folder.
    context = models.JSONField(_("context"), default=dict, blank=True)

    status = models.CharField(
        _("status"), max_length=20, choices=SuggestionStatus, default=SuggestionStatus.PENDING
    )
    event = models.ForeignKey(
        "applications.ApplicationEvent",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="from_suggestions",
        verbose_name=_("timeline entry"),
    )
    reviewed_at = models.DateTimeField(_("reviewed on"), null=True, blank=True)

    objects = SuggestionQuerySet.as_manager()

    class Meta:
        verbose_name = _("suggestion")
        verbose_name_plural = _("suggestions")
        ordering = ("-occurred_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=("owner", "source", "external_id"),
                condition=~models.Q(external_id=""),
                name="suggestion_once_per_source_id",
            ),
        ]
        indexes = [models.Index(fields=("owner", "status"))]

    def __str__(self) -> str:
        return self.summary

    @property
    def is_pending(self) -> bool:
        return self.status == SuggestionStatus.PENDING


#: What a year of each period is, for putting two offers beside each other (#237). The
#: same conventional full-time year `with_salary_order` uses to sort a column (#224): 1,680
#: hours, 220 days, twelve months. Not anybody's actual contract -- it makes two figures
#: comparable, it does not make either of them pay.
YEARLY_UNITS = {
    SalaryPeriod.HOUR: 1680,
    SalaryPeriod.DAY: 220,
    SalaryPeriod.MONTH: 12,
    SalaryPeriod.YEAR: 1,
}


#: The money and its period as one pattern per period, so a catalogue sets the order and
#: the case of the period's in-sentence form itself (#392).
_OFFER_TERMS = {
    SalaryPeriod.YEAR: _("%(figure)s %(currency)s per year"),
    SalaryPeriod.MONTH: _("%(figure)s %(currency)s per month"),
    SalaryPeriod.DAY: _("%(figure)s %(currency)s per day"),
    SalaryPeriod.HOUR: _("%(figure)s %(currency)s per hour"),
}


class Offer(OwnedModel):
    """What was actually offered, as against what was advertised (#237).

    The moment a search has the most at stake was the one Postulo recorded least: *offer*
    was a status and a timeline kind, and the only money in the record was the posting's
    advertised range, which is often not what arrives. One row per offer, several per
    application because offers get revised, each revision written on the timeline by the
    service that makes it so the log stays the account of what happened.

    **No score and no recommendation.** The comparison page puts offers side by side with
    the amounts brought to a year within a currency, and stops there. Which one to take is
    not a sum, and a page that pretended it was would be wrong in the way that matters.
    """

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="offers",
        verbose_name=_("application"),
    )
    base_amount = models.DecimalField(
        _("base pay"), max_digits=12, decimal_places=2, null=True, blank=True
    )
    currency = models.CharField(
        _("currency"),
        max_length=3,
        blank=True,
        validators=[currency_code],
        help_text=_("A three-letter ISO 4217 code, such as EUR, GBP or USD."),
    )
    period = models.CharField(
        _("period"), max_length=10, choices=SalaryPeriod, default=SalaryPeriod.YEAR
    )
    variable_pay = models.TextField(
        _("variable pay"),
        blank=True,
        help_text=_("A bonus, commission, or a target: in their words, since the terms vary."),
    )
    equity = models.TextField(_("equity"), blank=True)
    benefits = models.TextField(
        _("benefits"),
        blank=True,
        help_text=_("Pension, insurance, allowances, equipment: whatever was named."),
    )
    location = models.CharField(
        _("where you would work"),
        max_length=200,
        blank=True,
        help_text=_("The office, the remote arrangement, or the days of each."),
    )
    holidays = models.PositiveSmallIntegerField(_("days of holiday a year"), null=True, blank=True)
    starts_on = models.DateField(_("start date"), null=True, blank=True)
    answer_by = models.DateField(
        _("answer by"),
        null=True,
        blank=True,
        help_text=_("On the calendar, with a reminder the day before."),
    )
    notes = models.TextField(_("notes"), blank=True)
    #: The nudge made for the answer-by date, if one was. Kept in step with the date.
    reminder = models.OneToOneField(
        Reminder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="offer",
        verbose_name=_("reminder"),
    )

    class Meta:
        verbose_name = _("offer")
        verbose_name_plural = _("offers")
        ordering = ("-created_at", "-pk")

    def __str__(self) -> str:
        return self.terms or str(_("Offer"))

    def get_absolute_url(self) -> str:
        return f"{self.application.get_absolute_url()}#offer-{self.pk}"

    @property
    def amount(self) -> Decimal | None:
        """The base pay as a `Decimal`, whatever the instance was handed.

        A row read back from the database holds a `Decimal`; one made a moment ago holds
        whatever the caller passed, and an `int` has no `normalize`. Coerced through `str`
        so that a float that arrives is the number it printed as, not its binary neighbour.
        """
        if self.base_amount is None:
            return None
        return Decimal(str(self.base_amount))

    @property
    def terms(self) -> str:
        """The money in one line -- *65,000 EUR per year* -- or nothing where none was given."""
        amount = self.amount
        if amount is None:
            return ""
        figure = number_format(amount.normalize(), use_l10n=True, force_grouping=True)
        pattern = _OFFER_TERMS.get(self.period)
        if pattern is None:
            return f"{figure} {self.currency}".strip()
        return str(pattern % {"figure": figure, "currency": self.currency}).strip()

    @property
    def yearly_amount(self) -> Decimal | None:
        """The base pay as a year's worth, for comparing within a currency; `None` if none."""
        amount = self.amount
        if amount is None:
            return None
        return amount * YEARLY_UNITS.get(self.period, 1)


class SavedAnswer(OwnedModel):
    """An answer to a question application forms keep asking, written once (#1092).

    Why this company, what salary, how soon could you start, do you have the right to work
    here: the same few questions in every form, typed into a browser and lost once it is
    sent. The question and the answer are the person's own words, in a language of their own
    (an employer in Lisbon asks in Portuguese), with tags of the kind an application has.

    **Nothing here is printed or shared.** A salary answer is as private as the salary: a CV
    never reads these rows, and a shared record (#896) is a company, a contact or a listing,
    never an answer.

    What an application was *told* is not this row but a copy of it, `ApplicationAnswer`:
    what was sent must not change when the reusable answer does.
    """

    QUESTION_MAX = 300

    question = models.CharField(_("question"), max_length=QUESTION_MAX)
    answer = models.TextField(
        _("answer"),
        help_text=_(
            "Placeholders such as {{ company }} are filled in with the application when you "
            "use the answer on one."
        ),
    )
    language = LanguageField(
        _("language"),
        blank=True,
        help_text=_("Which language the answer is written in. Leave blank if it does not matter."),
    )
    tags = models.ManyToManyField(
        Tag, blank=True, related_name="saved_answers", verbose_name=_("tags")
    )

    class Meta:
        verbose_name = _("saved answer")
        verbose_name_plural = _("saved answers")
        ordering = ("question", "pk")

    def __str__(self) -> str:
        return self.question


class ApplicationAnswer(OwnedModel):
    """One answer an application was given to a question, as it was given (#1092).

    A copy, not a reference: what was sent to an employer must not change when the saved
    answer it began as is edited or deleted, which is also why a document is snapshotted.
    `saved_answer` says only where it began, and is emptied when that answer goes. The copy
    is edited freely on its own page without touching the saved one.
    """

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="answers",
        verbose_name=_("application"),
    )
    question = models.CharField(_("question"), max_length=300)
    answer = models.TextField(_("answer"), blank=True)
    language = LanguageField(
        _("language"),
        blank=True,
        help_text=_("Which language the answer is written in. Leave blank if it does not matter."),
    )
    saved_answer = models.ForeignKey(
        SavedAnswer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="given",
        verbose_name=_("saved answer"),
    )

    class Meta:
        verbose_name = _("answer given")
        verbose_name_plural = _("answers given")
        ordering = ("created_at", "pk")

    def __str__(self) -> str:
        return self.question

    def get_absolute_url(self) -> str:
        return f"{self.application.get_absolute_url()}#answers"
