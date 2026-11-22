"""The phone's bar (#1198): five slots -- two items, a central *New*, a fourth item and *More*.

It revises #912, under which the bar held every item and scrolled sideways; what #912 asked
for still holds and is checked here: every item the person keeps is one tap away on a phone,
or two, in the order they gave it."""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from postulo.accounts.models import Profile
from postulo.core import navigation

pytestmark = pytest.mark.django_db


def bar_of(html: str) -> str:
    start = html.index('<nav class="phone-bar"')
    return html[start : html.index("</nav>", start)]


def keys(items) -> list[str]:
    return [item.key for item in items]


def test_the_first_two_beside_new_then_the_calendar_and_the_rest_under_more():
    items = navigation.visible_items(None)
    bar = navigation.bar(items)
    assert keys(bar.start) == ["dashboard", "listings"]
    assert bar.end.key == "calendar"
    assert keys(bar.more) == ["applications", "documents", "companies"]


def test_the_person_s_order_decides_the_two_and_the_rest():
    order = ["applications", "companies", "dashboard", "calendar", "listings", "documents"]
    bar = navigation.bar([navigation.BY_KEY[key] for key in order])
    assert keys(bar.start) == ["applications", "companies"]
    assert bar.end.key == "calendar"
    assert keys(bar.more) == ["dashboard", "listings", "documents"]


def test_a_calendar_among_the_two_leaves_the_fourth_slot_to_the_next_item():
    order = ["calendar", "dashboard", "listings", "applications", "documents", "companies"]
    bar = navigation.bar([navigation.BY_KEY[key] for key in order])
    assert keys(bar.start) == ["calendar", "dashboard"]
    assert bar.end.key == "listings"
    assert keys(bar.more) == ["applications", "documents", "companies"]


def test_a_hidden_calendar_leaves_it_too_and_a_short_list_leaves_slots_empty():
    items = [navigation.BY_KEY[key] for key in ("dashboard", "listings", "applications")]
    bar = navigation.bar(items)
    assert bar.end.key == "applications" and bar.more == ()
    bar = navigation.bar(items[:1])
    assert keys(bar.start) == ["dashboard"] and bar.end is None and bar.more == ()


def test_the_bar_is_drawn_in_its_order_with_new_in_the_middle_and_more_last(client, user):
    client.force_login(user)
    bar = bar_of(client.get(reverse("applications:list")).content.decode())
    assert 'aria-label="Main"' in bar
    new = bar.index('data-new-menu="bar"')
    more = bar.index("data-bar-more")
    before = re.findall(r'class="phone-bar-link" data-nav="([^"]+)"', bar[:new])
    after = re.findall(r'class="phone-bar-link" data-nav="([^"]+)"', bar[new:more])
    assert before == ["dashboard", "listings"] and after == ["calendar"]
    under = re.findall(r'class="menu-item" data-nav="([^"]+)"', bar[more:])
    assert under == ["applications", "documents", "companies"]
    # The page you are on is under More here, and says so there.
    assert re.search(r'data-nav="applications" aria-current="page"', bar[more:])
    # Settings and Help close More: on a phone the rail's foot is not drawn.
    assert f'href="{reverse("settings:index")}"' in bar[more:] and "data-bar-help" in bar[more:]
    # More is navigation: a disclosure of rows, not a menu of actions (#310).
    assert 'role="menu"' not in bar[more:]


def test_every_item_kept_is_reachable_on_a_phone(client, user):
    """#912's promise, kept: every item, in the bar or under More, once each."""
    Profile.objects.filter(user=user).update(hidden_nav_items=["documents"])
    client.force_login(user)
    bar = bar_of(client.get(reverse("core:home")).content.decode())
    found = re.findall(r'data-nav="([^"]+)"', bar)
    assert sorted(found) == sorted(k for k in navigation.DEFAULT_ORDER if k != "documents")


def test_the_calendar_carries_this_week_s_count_as_a_badge(client, user):
    import datetime as dt

    from django.utils import timezone

    from postulo.applications.models import Reminder

    client.force_login(user)
    bar = bar_of(client.get(reverse("core:home")).content.decode())
    assert "data-bar-badge" not in bar, "nothing this week, no badge"

    Reminder.objects.create(
        owner=user, summary="Chase", due_at=timezone.now() + dt.timedelta(minutes=5)
    )
    from django.core.cache import cache

    from postulo.core import rail

    cache.delete(rail.key(user.pk))
    bar = bar_of(client.get(reverse("core:home")).content.decode())
    badge = re.search(
        r'<span class="phone-bar-badge figures" aria-hidden="true" data-bar-badge>(\d+)<', bar
    )
    assert badge and badge[1] == "1"
    assert "1 this week" in bar, "and the link's name says it in words"


def test_the_bar_is_fixed_to_the_foot_and_the_page_clears_it():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "src/postulo/static/css/app.css").read_text(
        "utf-8"
    )
    start = css.index("@media (width < 48rem) {\n  .phone-bar {")
    bar = css[start : css.index("\n}\n", start)]
    assert "position: fixed" in bar and "bottom: 0px" in bar
    assert "grid-template-columns: repeat(5, minmax(0, 1fr))" in bar
    assert "overflow-x" not in bar, "five slots: the bar never scrolls (#1198, revising #912)"
    fallback = "var(--bottom-bar-height, 4.5rem)"
    assert re.search(r"body:has\(\.phone-bar\) \{\s*padding-bottom: " + re.escape(fallback), bar)
