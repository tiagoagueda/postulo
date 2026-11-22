"""What the command bar offers besides search results: pages to go to and things to do (#1199).

*Jump to anything* (Ctrl K) lists three kinds of row. Records come from the search
(`core/search.py`), asked as the person types. Pages and actions are the same for every
keystroke, so the server writes them all into the dialog once, translated and with their
addresses reversed, and the script only hides the ones the typed words do not match. The
script holds no words of its own and no address.

An entry is a link or a form. A page and most actions are a link to a page that does the
thing (*New application* is the form that makes one); switching the theme is a POST to
the theme switch's own view, so it is written as a form with its fields, and pressing the
row submits it. **What a person may not do is not offered**: the server settings are
drawn for an administrator only, as the account menu draws them, and *Your groups* for
somebody in a group.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.http import HttpRequest
from django.urls import reverse
from django.utils.translation import gettext as _


@dataclass(frozen=True)
class Entry:
    """One row of the command bar that is not a search result."""

    #: Unique within the bar, and part of the row's id.
    key: str
    label: str
    icon: str
    url: str
    #: The words the row is found by besides its label: the area it belongs to, say.
    hint: str = ""
    #: For an action that posts: the form's fields. Empty for a link.
    post: tuple[tuple[str, str], ...] = field(default_factory=tuple)


def pages(request: HttpRequest) -> list[Entry]:
    """The places a person can go: the main navigation, their own pages, and Settings."""
    from postulo.core import navigation
    from postulo.core.settings_sections import sections

    user = request.user
    found = [
        Entry(
            f"page-{item.key}", str(item.label), item.icon or "arrow-right", reverse(item.url_name)
        )
        for item in navigation.ITEMS
    ]
    found += [
        Entry("page-details", _("Your details"), "user", reverse("accounts:profile")),
        Entry("page-career", _("Your career"), "briefcase-business", reverse("resume:overview")),
    ]
    # Known already where the middleware read the profile (#1115); asked otherwise.
    in_groups = getattr(getattr(user, "profile", None), "in_groups", None)
    if in_groups if in_groups is not None else user.groups.exists():
        found.append(Entry("page-groups", _("Your groups"), "users", reverse("accounts:groups")))
    settings_word = _("Settings")
    found += [
        Entry(
            f"settings-{section.slug}",
            str(section.label),
            section.icon,
            reverse(section.url_name),
            hint=settings_word,
        )
        for section in sections()
    ]
    if user.is_staff:
        from postulo.core.server_sections import SECTIONS

        server_word = _("Server settings")
        found += [
            Entry(
                f"server-{section.slug}",
                str(section.label),
                section.icon,
                reverse(section.url_name),
                hint=server_word,
            )
            for section in SECTIONS
        ]
    return found


def actions(request: HttpRequest) -> list[Entry]:
    """The things a person can start from anywhere, and the theme."""
    theme = reverse("accounts:theme")
    found = [
        Entry("new-application", _("New application"), "send", reverse("applications:create")),
        Entry("capture", _("Capture a listing"), "clipboard-paste", reverse("jobs:capture_create")),
        Entry("new-company", _("New company"), "building-2", reverse("jobs:company_create")),
        Entry("new-reminder", _("New reminder"), "bell", reverse("applications:reminder_create")),
        Entry(
            "new-appointment",
            _("New appointment"),
            "calendar-clock",
            reverse("applications:appointment_create"),
        ),
        Entry("new-cv", _("New CV"), "file-text", reverse("documents:cv_create")),
        Entry("new-letter", _("New cover letter"), "mail", reverse("documents:letter_create")),
        Entry("upload", _("Upload a file"), "upload", reverse("documents:upload_create")),
    ]
    theme_word = _("Theme")
    found += [
        Entry(
            f"theme-{choice}",
            label,
            icon,
            theme,
            hint=theme_word,
            # The page the bar is open over, which the script writes in; home until then.
            post=(("theme", choice), ("next", reverse("core:home"))),
        )
        for choice, label, icon in (
            ("light", _("Switch to the light theme"), "sun"),
            ("dark", _("Switch to the dark theme"), "moon"),
            ("system", _("Follow the operating system's theme"), "monitor"),
        )
    ]
    return found
