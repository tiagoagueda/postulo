"""*Jump to anything*, the command bar (#1199).

These read the markup the server writes: the button that opens the bar and is a link to the
search page without a script, the dialog with its combobox and listbox, the pages and actions
written into it translated and with their addresses, only what the person may do, and the
records the bar asks for as somebody types -- theirs and nobody else's. What the keys do is a
question for a browser, and `tests/e2e/test_command_bar.py` asks it.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext

from postulo.accounts.models import Profile
from postulo.applications.models import Application, Status
from postulo.jobs.models import Company, JobPosting

pytestmark = pytest.mark.django_db

HTMX = {"HTTP_HX_REQUEST": "true"}


def page(client, user, url_name="core:home"):
    client.force_login(user)
    return client.get(reverse(url_name)).content.decode()


def bar(client, user) -> str:
    """The dialog, as the script asks for it the first time the bar opens."""
    client.force_login(user)
    return client.get(reverse("core:command_bar"), **HTMX).content.decode()


def dialog_of(html: str) -> str:
    start = html.index('id="command-bar"')
    return html[html.rindex("<dialog", 0, start) : html.index("</dialog>", start)]


def options_of(html: str) -> dict[str, str]:
    """Each option's id and the address it goes to."""
    return dict(
        re.findall(r'<div role="option" id="([^"]+)"[^>]*?data-command-href="([^"]*)"', html, re.S)
    )


def test_the_button_is_a_link_to_the_search_page_and_names_its_keys(client, user):
    html = page(client, user)
    trigger = re.search(r"<a [^>]*data-command-open[^>]*>", html).group(0)
    assert f'href="{reverse("core:search")}"' in trigger
    assert 'aria-keyshortcuts="Control+K Meta+K /"' in trigger
    assert "Jump to anything" in html[html.index("data-command-open") :][:2000]

    Profile.objects.filter(user=user).update(keyboard_shortcuts=False)
    trigger = re.search(r"<a [^>]*data-command-open[^>]*>", page(client, user)).group(0)
    # "/" is a single key, and switched off; Ctrl K has a modifier and is not (WCAG 2.1.4).
    assert 'aria-keyshortcuts="Control+K Meta+K"' in trigger


def test_the_dialog_holds_a_combobox_that_owns_a_listbox(client, user):
    dialog = dialog_of(bar(client, user))
    assert "data-command-bar" in dialog and 'role="alertdialog"' not in dialog
    assert f'data-results="{reverse("core:jump")}"' in dialog
    box = re.search(r'<input [^>]*id="command-q"[^>]*>', dialog).group(0)
    for attribute in (
        'role="combobox"',
        'aria-controls="command-list"',
        'aria-autocomplete="list"',
        'aria-labelledby="command-bar-title"',
        'name="q"',
    ):
        assert attribute in box, attribute
    assert re.search(
        r'<div id="command-list" role="listbox" aria-labelledby="command-bar-title"', dialog
    )
    form = re.search(r'<form method="get" action="([^"]+)" data-command-form>', dialog)
    assert form.group(1) == reverse("core:search"), "Enter with nothing chosen is a plain search"


def test_pages_and_actions_are_written_with_their_addresses(client, user):
    options = options_of(dialog_of(bar(client, user)))
    assert options["command-page-applications"] == reverse("applications:list")
    assert options["command-page-calendar"] == reverse("applications:calendar")
    assert options["command-page-career"] == reverse("resume:overview")
    assert options["command-settings-appearance"] == reverse("settings:appearance")
    assert options["command-new-application"] == reverse("applications:create")
    assert options["command-capture"] == reverse("jobs:capture_create")
    assert options["command-new-reminder"] == reverse("applications:reminder_create")
    assert options["command-new-appointment"] == reverse("applications:appointment_create")
    for choice in ("light", "dark", "system"):
        assert options[f"command-theme-{choice}"] == reverse("accounts:theme")


def test_the_pages_come_before_the_actions(client, user):
    dialog = dialog_of(bar(client, user))
    assert dialog.index('id="command-group-pages"') < dialog.index('id="command-group-actions"')


def test_switching_the_theme_posts_the_theme_switchs_own_form(client, user):
    dialog = dialog_of(bar(client, user))
    option = re.search(r'<div role="option" id="command-theme-dark"[^>]*>', dialog, re.S).group(0)
    assert 'data-command-submit="command-form-theme-dark"' in option
    form = re.search(
        r'<form method="post" action="([^"]+)" id="command-form-theme-dark" hidden>(.*?)</form>',
        dialog,
        re.S,
    )
    assert form.group(1) == reverse("accounts:theme")
    assert 'name="csrfmiddlewaretoken"' in form.group(2)
    assert '<input type="hidden" name="theme" value="dark">' in form.group(2)
    # The page the bar is open over is the script's to write in.
    assert '<input type="hidden" name="next" value="/" data-command-here>' in form.group(2)


def test_the_theme_form_does_what_it_says(client, user):
    client.force_login(user)
    response = client.post(reverse("accounts:theme"), {"theme": "dark", "next": "/jobs/"})
    assert response.status_code == 302
    assert Profile.objects.get(user=user).theme == "dark"


def test_the_words_are_the_persons_language(client, user):
    Profile.objects.filter(user=user).update(language="fr-FR")
    dialog = dialog_of(bar(client, user))
    with translation.override("fr-FR"):
        applications = gettext("Applications")
    assert applications != "Applications", "the catalogue has the word"
    assert f'data-command-words="{applications} "' in dialog


def test_server_settings_are_offered_to_an_administrator_only(client, user):
    options = options_of(dialog_of(bar(client, user)))
    assert not any(key.startswith("command-server-") for key in options)
    assert "command-page-groups" not in options, "in no group, so no Your groups"

    user.is_staff = True
    user.save()
    options = options_of(dialog_of(bar(client, user)))
    assert options["command-server-overview"] == reverse("server:overview")


def test_a_table_page_keeps_its_box_and_the_bar_is_still_there(client, user):
    """The table's box takes the masthead's room (#313); Ctrl K reaches the bar all the same."""
    company = Company.objects.create(owner=user, name="Aperture Science")
    JobPosting.objects.create(owner=user, company=company, title="Test Engineer")
    html = page(client, user, "jobs:company_list")
    assert 'id="site-search"' in html and "data-command-open" not in html
    everything = re.search(r"<button [^>]*data-search-everything[^>]*>", html).group(0)
    assert f'data-command-bar-url="{reverse("core:command_bar")}"' in everything
    assert html.count('role="search"') == 1


def test_no_page_carries_the_dialog_the_script_asks_for_it(client, user):
    """Not in the masthead, a `<header>` the dialog's own would sit inside, and not paid for
    by every page."""
    html = page(client, user)
    assert 'id="command-bar"' not in html and 'role="combobox"' not in html
    trigger = re.search(r"<a [^>]*data-command-open[^>]*>", html).group(0)
    assert f'data-command-bar-url="{reverse("core:command_bar")}"' in trigger


def test_the_dialog_asked_for_as_a_page_is_the_search_page(client, user):
    client.force_login(user)
    response = client.get(reverse("core:command_bar"))
    assert response.status_code == 302 and response["Location"] == reverse("core:search")


# ---------------------------------------------------------------- the records


@pytest.fixture
def records(user, other_user):
    aperture = Company.objects.create(owner=user, name="Aperture Science")
    posting = JobPosting.objects.create(owner=user, company=aperture, title="Portal Engineer")
    Application.objects.create(owner=user, posting=posting, status=Status.APPLIED)
    theirs = Company.objects.create(owner=other_user, name="Aperture Laboratories")
    JobPosting.objects.create(owner=other_user, company=theirs, title="Portal Tester")
    return user


def test_the_records_are_the_persons_own_a_few_of_each_kind(client, records):
    client.force_login(records)
    html = client.get(reverse("core:jump"), {"q": "aperture"}, **HTMX).content.decode()
    assert "Aperture Science" in html and "Aperture Laboratories" not in html
    assert 'role="group" aria-labelledby="jump-group-companies"' in html
    options = options_of(html)
    assert any(url.startswith("/jobs/companies/") for url in options.values())
    assert options["jump-all"] == f"{reverse('core:search')}?q=aperture"
    assert "data-command-count" in html and "result" in html


def test_a_record_title_is_escaped(client, user):
    Company.objects.create(owner=user, name="<img src=x onerror=alert(1)>")
    client.force_login(user)
    html = client.get(reverse("core:jump"), {"q": "img"}, **HTMX).content.decode()
    assert "<img src=x" not in html and "&lt;" in html


def test_too_short_a_question_asks_nothing(client, records):
    client.force_login(records)
    html = client.get(reverse("core:jump"), {"q": "a"}, **HTMX).content.decode()
    assert 'role="option"' not in html


def test_asked_for_as_a_page_it_is_the_search_page(client, records):
    client.force_login(records)
    response = client.get(reverse("core:jump"), {"q": "aperture"})
    assert response.status_code == 302
    assert response["Location"] == f"{reverse('core:search')}?q=aperture"


def test_nobody_signed_in_is_asked_to_sign_in(client):
    response = client.get(reverse("core:jump"), {"q": "aperture"}, **HTMX)
    # An htmx request is sent to the sign-in page by `HX-Redirect`, a plain one by a redirect.
    where = response.headers.get("HX-Redirect") or response.headers.get("Location", "")
    assert response.status_code in (204, 302) and "login" in where
    assert 'role="option"' not in response.content.decode()
