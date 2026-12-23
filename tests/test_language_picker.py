"""Choosing a language: one control closed, and everything a dropdown could not say (#119).

> the drop menu should contain the flag the language name and a symbol indicating if the
> translations was done using LLM / draft

An `<option>` holds text and nothing else. It takes `lang` on itself, so a `<select>` can
say *this option is Greek* and that is all — a flag inside the text is read out beside the
name, a symbol inside it is announced as part of a string claiming to be Greek, and there is
nowhere for a percentage at all. So the request's *shape* is answered by a disclosure, and
everything about the state of a translation lives outside the span marked as being in that
language.

What is asserted here is the part a browser test cannot see: which element carries `lang`,
what is hidden from a screen reader and what is read out, and that a symbol is never the
only thing that says something. `tests/e2e/` walks it with a keyboard and axe.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse
from django.utils import translation

from postulo.core import languages

pytestmark = pytest.mark.django_db


@pytest.fixture
def page(client, user):
    client.force_login(user)
    return client.get(reverse("settings:locale")).content.decode()


def between(html: str, start: str, end: str) -> str:
    return html.split(start)[1].split(end)[0]


def default_words(html: str) -> str:
    """What the default's sentence says beside the name and tag, in the page's own language.

    The words are the interface's, not the default language's, and German translates them
    ("Standard"); reading them from the catalogue the page was drawn in keeps these tests
    about where the words go, not about which languages are still untranslated (#893).
    """
    language = re.search(r'<html lang="([^"]+)"', html)[1]
    with languages.override(language):
        sentence = translation.pgettext(
            "names the language used when nothing was chosen", "%(name)s %(tag)s — Default"
        )
    return " ".join(re.sub(r"%\(\w+\)s", " ", sentence).split())


def picker(html: str) -> str:
    """The disclosure itself. The page may have other `<details>` — a column filter is one."""
    return "data-language-picker" + between(html, "data-language-picker", "</details>")


# ------------------------------------------------------------------ the shape


def test_the_languages_are_behind_one_control_rather_than_a_wall_of_rows(page):
    """The part of the request that was really about shape: thirty-nine rows beside a time
    zone field that is one line, and it will be more than thirty-nine.
    """
    opening = page.split("data-language-picker")[0].rsplit("<details", 1)[1]

    assert "data-language-picker" in page, "there is one control"
    assert "<summary" in picker(page), "and it opens"
    assert "data-menu" in opening, "closing, like the column chooser, when the pointer leaves"


def test_it_opens_and_submits_with_no_script_at_all(page):
    """`<details>` opens itself and radios submit themselves. Everything in `app.js` for
    this control gives back keyboard behaviour a native dropdown would have given free —
    none of it is required for somebody to choose a language.
    """
    panel = picker(page)

    assert 'type="radio"' in panel
    assert 'name="language"' in panel
    assert "onclick" not in panel and "onchange" not in panel


def test_the_closed_control_says_what_is_in_use(client, user):
    """Or the setting page has stopped answering "what am I using?" without a click."""
    user.profile.language = "de"
    user.profile.save()
    client.force_login(user)

    html = client.get(reverse("settings:locale")).content.decode()
    summary = between(picker(html), "<summary", "</summary>")

    assert 'lang="de"' in summary
    assert "Deutsch" in summary


def test_the_control_is_not_open_by_default(page):
    """Closed is the whole point: a wall of rows was what it replaced."""
    opening = page.split("data-language-picker")[0].rsplit("<details", 1)[1]

    assert " open" not in opening


# -------------------------------------------------- what a dropdown could not do


def test_each_name_carries_its_own_language_and_nothing_else_does(page):
    """WCAG 3.1.2. A screen reader pronounces Ελληνικά with Greek rules or it says nothing
    a Greek speaker would recognise — and everything *about* the translation is in the
    interface language, so it must sit outside that span.
    """
    marked = re.findall(r'<span lang="([a-z-]+)">([^<]*)</span>', page)

    assert ("el", "Ελληνικά") in marked
    for _code, content in marked:
        assert "%" not in content, "a percentage is not in that language"
        assert "speaker" not in content.lower(), "nor is a phrase about the translation"


def test_the_flag_is_decoration_and_is_not_read_out(page):
    """ "Greek flag, Ελληνικά" is worse than silence: the name already says which it is."""
    flags = re.findall(r"<img[^>]*flags[^>]*>", page)

    assert flags
    for flag in flags:
        assert 'alt=""' in flag
        assert 'aria-hidden="true"' in flag


def test_the_percentage_is_out_of_the_name_now(client, user, monkeypatch):
    """A dropdown had nowhere else to put it, so it was appended to the language's name —
    inside the span marked as being in that language. Here there is somewhere else.
    """
    from postulo.core import languages

    monkeypatch.setattr(
        languages,
        "translation_status",
        lambda: {"de": {"total": 100, "translated": 60, "drafts": 0, "percent": 60}},
    )
    client.force_login(user)

    html = client.get(reverse("settings:locale")).content.decode()

    assert '<span lang="de">Deutsch</span>' in html, "the name alone"
    assert "60%" in html, "and the figure beside it"


def test_only_the_percentage_comes_out_of_a_name_with_a_region(client, user, monkeypatch):
    """The figure was taken off by cutting the name at its first " (", and a name that has
    its region in brackets lost the region with it: "français", and nothing to tell it from
    "français (Canada)" the day that is added (#322).
    """
    from postulo.accounts.forms import language_choices, language_row
    from postulo.core import languages

    status = {"fr-FR": {"total": 100, "translated": 40, "drafts": 40, "percent": 40}}
    monkeypatch.setattr(languages, "translation_status", lambda: status)
    client.force_login(user)

    html = client.get(reverse("settings:locale")).content.decode()

    # Under *Français* the row is the country (#1053), and the closed control has it whole.
    assert '<span lang="fr-FR">France</span>' in html, "the region, whole"
    assert 'data-language-name="français (France)"' in html
    assert "40%" in html, "and the figure beside it"
    assert "France (40%)" not in html

    # A dropdown still carries the figure in the option: it has nowhere else to put it.
    partly = dict(language_choices()[1:])
    assert partly["fr-FR"] == "français (France) (40%)"
    # Both callers of the row: the name as the choices decorate it, and the bare one.
    assert language_row("fr-FR", partly["fr-FR"], status=status)["name"] == "français (France)"
    assert language_row("fr-FR", "français (France)", status=status)["name"] == "français (France)"
    # A bracket the code did not append is not the code's to remove.
    assert language_row("fr-FR", "français (7%)", status=status)["name"] == "français (7%)"


# ---------------------------------------------- the symbol is never alone


@pytest.mark.parametrize(
    "state",
    ["reviewed", "draft", "partial"],
)
def test_every_symbol_has_words_that_are_read_out(client, user, state, monkeypatch):
    """A glyph alone is a 1.3.3 failure for anybody who cannot see it and a guess for
    anybody who has not learnt it.
    """
    from postulo.core import languages

    rows = {
        "reviewed": {"total": 100, "translated": 100, "drafts": 0, "percent": 100},
        "draft": {"total": 100, "translated": 100, "drafts": 100, "percent": 100},
        "partial": {"total": 100, "translated": 60, "drafts": 0, "percent": 60},
    }
    monkeypatch.setattr(languages, "translation_status", lambda: {"de": rows[state]})
    client.force_login(user)

    html = client.get(reverse("settings:locale")).content.decode()
    row = between(html, '<span lang="de">Deutsch</span>', "</label>")

    assert 'aria-hidden="true"' in row, "the glyph itself is not announced"
    assert 'class="sr-only"' in row, "and something in words is"


def test_the_legend_is_on_the_page_and_not_only_in_a_tooltip(page):
    """Somebody who has not learnt the symbols has to be able to find out what they mean
    without hovering, which is not a thing a keyboard or a touchscreen does.
    """
    assert "read by a speaker" in page
    assert "written, not yet read by a speaker" in page
    assert "still being translated" in page


def test_the_words_do_not_say_machine_translation(page):
    """`pt-BR` was seeded from `pt-PT` and adapted by hand, which is not machine
    translation. What is true of every language in that group is that no speaker has read
    it, and that is the thing to say.

    Read from the picker rather than from the whole page, which is what it used to be. The
    claim is about the words *this control* uses, and the rest of the page carries a header,
    a settings sidebar and whatever messages a request left behind — none of which this test
    has an opinion about, and any of which could fail it for a reason that has nothing to do
    with translation. One such failure was seen once and could not be reproduced; narrowing
    the assertion to its subject is the fix either way.
    """
    lowered = picker(page).lower()

    assert "llm" not in lowered
    assert "machine" not in lowered


# ------------------------------------------------------------------ and it still saves


def test_choosing_one_still_saves(client, user):
    client.force_login(user)

    client.post(
        reverse("settings:locale"), {"language": "de", "time_zone": "Europe/Lisbon"}, follow=True
    )
    user.profile.refresh_from_db()

    assert user.profile.language == "de"


# ------------------------------------------------- the blank row names what it stands for (#698)


def with_default(code: str) -> None:
    from postulo.core.models import SiteSettings

    SiteSettings.objects.update_or_create(pk=1, defaults={"default_language": code})


def default_row(html: str) -> str:
    """The first row of the picker, up to its closing label."""
    return html.split('name="language" value=""')[1].split("</label>")[0]


def test_the_first_row_names_the_instance_default_in_itself(client, user):
    with_default("de")
    client.force_login(user)
    html = client.get(reverse("settings:locale")).content.decode()

    row = default_row(html)
    assert '<span lang="de">Deutsch</span>' in row
    assert '<bdi dir="ltr" aria-hidden="true"' in row and ">de</bdi>" in row
    # The word and its dash follow, in the interface language and outside the name's span.
    after = row.split("</bdi>")[1]
    assert default_words(html) in after and "lang=" not in after
    assert "checked" in row, "nothing stored, so the row is the one chosen"


def test_the_closed_summary_says_the_same(client, user):
    with_default("de")
    client.force_login(user)
    html = client.get(reverse("settings:locale")).content.decode()

    summary = between(html, "<summary", "</summary>")
    assert '<span lang="de">Deutsch</span>' in summary and default_words(html) in summary


def test_a_default_with_a_region_keeps_it_and_one_with_no_flag_closes_up(client, user):
    with_default("pt-PT")
    client.force_login(user)
    row = default_row(client.get(reverse("settings:locale")).content.decode())
    assert '<span lang="pt-PT">português (Portugal)</span>' in row
    assert 'class="flag"' in row

    with_default("sw")
    row = default_row(client.get(reverse("settings:locale")).content.decode())
    assert '<span lang="sw">' in row and 'class="flag"' not in row


def test_the_default_is_named_though_it_is_not_offered(client, user):
    from postulo.core.models import SiteSettings

    SiteSettings.objects.update_or_create(
        pk=1, defaults={"default_language": "fr-FR", "offered_languages": ["de", "fr-FR"]}
    )
    SiteSettings.objects.filter(pk=1).update(offered_languages=["de"])
    client.force_login(user)
    row = default_row(client.get(reverse("settings:locale")).content.decode())
    assert '<span lang="fr-FR">français (France)</span>' in row


def test_the_plain_text_label_of_the_blank_choice(settings):
    from postulo.accounts.forms import default_language_label, language_choices

    assert default_language_label("de") == "Deutsch de — Default"
    assert default_language_label("en-GB") == "English (United Kingdom) en-GB — Default"
    assert language_choices(default="de")[0] == ("", "Deutsch de — Default")
    assert default_language_label("xx") == "xx — Default", "a tag with no name is not doubled"


def test_the_list_can_be_searched_but_only_where_a_script_can_do_it(page):
    """A hundred languages is not a list somebody scrolls (#72). The box is `hidden` in the
    markup so that, with scripts off, there is no control that does nothing; `app.js` shows it.
    """
    panel = picker(page)
    box = between(panel, "data-language-filter", "</div>")

    assert "hidden" in panel.split("data-language-filter")[1].split(">")[0]
    assert 'type="search"' in box
    assert panel.count("data-language-row") >= 2
    assert "data-language-group" in panel
    assert "data-language-search=" in panel, "a row says what it can be found by"


def test_the_page_says_plainly_that_a_partly_translated_language_shows_english(page):
    assert "shows English wherever its translation has not reached" in page


# ------------------------------------------- one language, several forms (#1053)


def test_a_languages_variants_sit_under_its_name():
    from postulo.accounts.forms import grouped_by_language

    grouped = grouped_by_language([("", "Default"), *languages.LANGUAGES])
    headings = {str(value): value for value, entries in grouped if isinstance(entries, list)}
    variants = {
        str(value): [(code, str(label)) for code, label in entries]
        for value, entries in grouped
        if isinstance(entries, list)
    }

    assert variants == {
        "English": [
            ("en-GB", "United Kingdom"),
            ("en-CA", "Canada"),
            ("en-US", "United States"),
        ],
        "Español": [("es", "España"), ("es-MX", "México")],
        "Français": [("fr-FR", "France"), ("fr-CA", "Canada")],
        "Português": [("pt-PT", "Portugal"), ("pt-BR", "Brasil")],
        "中文": [("zh-Hans", "简体中文"), ("zh-Hant", "繁體中文")],
    }
    assert headings["Português"].lang == "pt", "a heading says which language it is in"
    # The rest are options as they were, in the order of the list, with the blank first and
    # a group where its first variant stood.
    assert grouped[0] == ("", "Default")
    assert str(grouped[1][0]) == "English"
    assert ("de", "Deutsch") in grouped
    assert ("sr-Cyrl", "српски") in grouped, "one form of a language is a plain option"


def test_a_variant_knows_its_whole_name_and_keeps_its_percentage():
    from postulo.accounts.forms import grouped_by_language

    grouped = dict(
        grouped_by_language(
            [("pt-PT", "português (Portugal)"), ("pt-BR", "português (Brasil) (40%)")]
        )
    )
    (brasil,) = [label for code, label in grouped["Português"] if code == "pt-BR"]

    assert brasil == "Brasil (40%)"
    assert brasil.full == "português (Brasil) (40%)"


def test_a_language_the_instance_offers_in_one_form_is_a_plain_option(
    settings_row_pt_br, names_alone
):
    from postulo.accounts.forms import grouped_by_language, language_choices

    grouped = grouped_by_language(language_choices())

    assert ("pt-BR", "português (Brasil)") in grouped
    assert not any(isinstance(entries, list) for _value, entries in grouped)


def test_a_held_tag_postulo_has_no_name_for_stays_where_it_was():
    from postulo.accounts.forms import grouped_by_language

    grouped = grouped_by_language([("pt-PT", "a"), ("pt-BR", "b"), ("pt-AO", "pt-AO")])

    assert grouped[-1] == ("pt-AO", "pt-AO")


def test_every_language_menu_draws_the_groups_with_their_language():
    """The select on *Server settings -> Defaults*, a document's language, a CV's: one widget."""
    from postulo.accounts.forms import LanguageSelect

    html = LanguageSelect(choices=[("", "Default"), *languages.LANGUAGES]).render("x", "pt-BR")

    assert '<optgroup label="Português" lang="pt">' in html
    assert '<optgroup label="中文" lang="zh">' in html
    brasil = re.search(r'<option value="pt-BR"[^>]*>([^<]*)</option>', html)
    assert brasil[1] == "Brasil"
    assert 'data-chosen="português (Brasil)"' in brasil[0], "the closed control says it whole"
    assert "Brazilian Portuguese" in brasil[0], "and it can be found in English"
    deutsch = re.search(r'<option value="de"[^>]*>', html)[0]
    assert 'data-search="Deutsch German de"' in deutsch
    assert "data-chosen" not in deutsch, "a language in one form is named whole already"


def test_the_instance_default_is_chosen_from_the_same_groups(
    client, django_user_model, names_alone
):
    admin = django_user_model.objects.create_user(
        email="admin@example.org", username="admin", password="x", is_staff=True
    )
    client.force_login(admin)

    html = client.get(reverse("server:defaults")).content.decode()
    menu = between(html, 'name="default_language"', "</select>")

    assert '<optgroup label="Español" lang="es">' in menu
    assert re.search(r'<option value="es-MX"[^>]*>México</option>', menu)


def test_the_settings_rows_are_grouped_the_same_way(page):
    panel = picker(page)
    heading = re.search(r'<div data-language-group role="group" aria-labelledby="([^"]+)">', panel)

    assert heading, "a language's variants are a group, named by their heading"
    assert re.search(r'id="language-group-\d+" lang="pt">\s*Português\s*</p>', panel)
    assert '<span lang="pt-BR">Brasil</span>' in panel
    assert 'data-language-name="português (Brasil)"' in panel, "what the type-ahead reads"


def test_a_row_can_be_found_by_its_english_name(page):
    """What the search box reads (#1053): *German* finds *Deutsch*."""
    row = re.search(r'data-language-search="([^"]*)">\s*<input[^>]*value="de"', picker(page))

    assert row and "German" in row[1] and "Deutsch" in row[1]


@pytest.fixture
def names_alone(monkeypatch):
    """No catalogue status, so every option is a name alone (#341).

    What these tests are about is how the options are grouped and named, not how far along
    today's catalogues are: a language under 95% carries its percentage beside its name, and
    every branch that adds strings lowers that until Weblate catches up. The percentage has
    tests of its own above, each pinning the status it reads.
    """
    monkeypatch.setattr(languages, "translation_status", lambda: {})


@pytest.fixture
def settings_row_pt_br(db):
    from postulo.core.models import SiteSettings

    SiteSettings.objects.update_or_create(
        pk=1, defaults={"offered_languages": ["de", "pt-BR"], "default_language": "de"}
    )
