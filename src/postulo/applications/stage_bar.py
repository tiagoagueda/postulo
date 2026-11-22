"""What the stage bar draws, read from the timeline and the counts (#1195).

`<c-stage-bar>` has two forms. `progress` is one application, stage by stage; `proportion`
is a set of them, a segment per stage as wide as its count. Both read the grouping in
`stages`; the progress form reads the status entries through `endings`, which is why this is
a module of its own rather than part of `stages`, which the models read.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import endings
from .models import Status
from .stages import LIVE, STAGE_OF_STATUS, Stage, counted, of


@dataclass(frozen=True)
class Step:
    """One stage of one application, as the progress form of `<c-stage-bar>` draws it."""

    stage: str
    #: The stage's name; on the Ended step, the status it ended as (*Rejected*).
    label: str
    #: ``reached``: passed on the way here. ``current``: where it stands, the step
    #: ``aria-current`` names. ``ahead``: not reached -- or, once it has ended, never reached.
    state: str
    #: When it last entered the stage, where the timeline says.
    at: dt.datetime | None = None
    #: On the Ended step, why it ended, where somebody said.
    note: str = ""


def progress(application) -> list[Step]:
    """Where ``application`` has got to, stage by stage, read from its timeline.

    Each date is when it last *entered* the stage from another, as *days in stage* (#1200)
    counts it, so moving within a stage changes nothing; the stage it stands at falls back
    to when it was recorded. A stage passed over -- straight from *Applied* to
    *Interviewing* -- is still reached, with no date.

    An application that ended has its live stages filled as far as the stage it ended at
    and grey after it, then an Ended step with the status it ended as and the reason. Read
    from the status entries a list loaded beside it, or one query where none were
    (`endings.held_entries`).
    """
    entries = endings.held_entries(application)
    entered: dict[str, dt.datetime] = {}
    for entry in sorted(entries, key=lambda entry: (entry.at, entry.pk)):
        to = STAGE_OF_STATUS.get(entry.to_status)
        if to is not None and to != STAGE_OF_STATUS.get(entry.from_status):
            entered[to] = entry.at

    status = application.status
    stage = of(status)
    if stage == Stage.ENDED:
        ending = endings.read(status, entries)
        last = of(ending.last_stage) if ending and ending.last_stage else None
        reached_up_to = LIVE.index(last) if last in LIVE else -1
        steps = [
            Step(
                stage=str(live),
                label=str(live.label),
                state="reached" if index <= reached_up_to else "ahead",
                at=entered.get(live) if index <= reached_up_to else None,
            )
            for index, live in enumerate(LIVE)
        ]
        steps.append(
            Step(
                stage=str(Stage.ENDED),
                label=str(dict(Status.choices).get(status, status)),
                state="current",
                at=(ending.ended_at if ending else None) or entered.get(Stage.ENDED),
                note=ending.reason_label if ending else "",
            )
        )
        return steps

    current = LIVE.index(stage)
    since = (
        getattr(application, "stage_entered_at", None)
        or entered.get(stage)
        or application.created_at
    )
    return [
        Step(
            stage=str(live),
            label=str(live.label),
            state="reached" if index < current else "current" if index == current else "ahead",
            at=since if index == current else entered.get(live) if index < current else None,
        )
        for index, live in enumerate(LIVE)
    ]


@dataclass(frozen=True)
class Segment:
    """One stage of a set of applications, as the proportion form draws it."""

    stage: str
    label: str
    count: int
    #: How wide it is drawn: its share in whole percent, and at least 1 where it holds any.
    #: A `grow-*` utility, safelisted in `app.css`, because the policy refuses a style.
    weight: int


def proportion(counts, label: str = "") -> dict:
    """``counts`` as the proportion form draws it: a segment per stage and a sentence.

    ``counts`` is a company's ``stage_counts``, any mapping of stage -- or status, which is
    gathered into its stage -- to a number, or `counted`'s pairs. The sentence names every
    stage and its count in the order they are drawn, after ``label`` where one is given:
    "Pipeline: Draft 3, Applied 3, …, Ended 16". It is the bar's text alternative, so a
    stage with none is said as well.
    """
    from django.utils.formats import number_format
    from django.utils.translation import gettext

    if isinstance(counts, dict) or counts is None:
        gathered: dict[str, int] = {}
        for key, value in (counts or {}).items():
            stage = key if key in Stage.values else STAGE_OF_STATUS.get(key)
            if stage is not None:
                gathered[str(stage)] = gathered.get(str(stage), 0) + int(value or 0)
        pairs = counted(gathered)
    else:
        pairs = [(Stage(stage), int(count or 0)) for stage, count in counts]

    total = sum(count for _stage, count in pairs)
    segments = [
        Segment(
            stage=str(stage),
            label=str(stage.label),
            count=count,
            weight=max(1, round(100 * count / total)) if count else 0,
        )
        for stage, count in pairs
    ]
    said = ", ".join(
        # Translators: one stage of the pipeline bar and how many applications are at it,
        # read out as its text alternative: "Draft 3".
        gettext("%(stage)s %(count)s")
        % {"stage": segment.label, "count": number_format(segment.count)}
        for segment in segments
    )
    # Translators: what a pipeline bar shows, then every stage and its count:
    # "Pipeline: Draft 3, Applied 3, Screening 1".
    summary = gettext("%(label)s: %(stages)s") % {"label": label, "stages": said} if label else said
    return {
        "segments": segments,
        "live": [segment for segment in segments if segment.stage != Stage.ENDED],
        "ended": next(segment for segment in segments if segment.stage == Stage.ENDED),
        "total": total,
        "summary": summary,
    }
