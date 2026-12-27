"""Every language Postulo offers has a catalogue that is complete, consistent and loadable.

The catalogues are text in the repository; what Django reads is the compiled .mo. The
test suite compiles into a temporary directory of its own, so it needs neither GNU gettext
nor a build step to have run first, and asks Django to render in each language.

**There is more than one set of them (#127).** A plugin Postulo ships carries its own
catalogues, and every guarantee below is made about each set rather than about the core
one -- because the risk in giving a plugin its own catalogue was never that nobody would
translate it, it was that its strings would leave the sight of the test that says the
languages a release selects are complete. Sets are discovered from the
filesystem, so a plugin that moves its strings out of core is covered here the moment it
does, with no list to remember to add it to.
"""

import ast
import gettext
import itertools
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import translation

from postulo.core import languages

#: The whole file goes to one worker when xdist is asked to keep groups together, which is
#: how CI runs the suite (`--dist loadgroup`, #1033). Its `catalogues` fixture parses every
#: catalogue of every set, over 250 MB for as long as the file runs. Under plain `load`
#: every worker handed any test from here parsed them all, and they were handed them at the
#: same time, near the end of the suite, when each worker was at its largest.
#:
#: The tests that read the catalogues are `heavy` as well (#1316): the parse took one process
#: 385 MB above its start, and on top of a worker already grown through the suite that was a
#: 1.25 GB process on a runner host with no memory to spare, which the kernel killed. CI runs
#: them in a process of their own after the suite; the rest of the file stays in it.
pytestmark = pytest.mark.xdist_group("catalogues")

REPO = Path(__file__).resolve().parents[1]
CODES = [code for code, _name in languages.LANGUAGES if code != languages.SOURCE]


def _load_tool():
    """The tool, pointed at this repository (#187)."""
    from postulo.core import messages_tool

    messages_tool.use(REPO)
    return messages_tool


TOOL = _load_tool()

#: Every set of catalogues in the repository: Postulo's own, then each plugin carrying its
#: own. Read at import time because it decides what the tests below are parametrised over.
SETS = TOOL.catalogue_sets()
NAMES = [subject.name for subject in SETS]

#: Every (catalogue set, language) pair, which is what "a catalogue" means from here on.
EVERY = [(subject.name, code) for subject in SETS for code in CODES]

#: The languages the release this checkout would become must carry complete (#347): the
#: one list in `postulo.core.messages_tool`, for the version in `src/postulo/__init__.py`.
SELECTED = TOOL.selected()


#: Languages with at least one translated string, which are the ones a person is offered.
def started(catalogues) -> list[str]:
    return [
        code
        for code in CODES
        if any(m.translated for m in catalogues["postulo", code].messages.values())
    ]


@pytest.fixture(scope="module")
def tool():
    return TOOL


@pytest.fixture(scope="module")
def catalogues(tool):
    """Every catalogue in the repository, by (set, language).

    Without each message's source references and comments, which nothing here reads and
    which were a third of the 400 MB the whole set took while the file ran (#1033): the
    same file names and the same comments, once per language.
    """

    def read(code, subject):
        catalogue = tool.parse(tool.po_path(code, subject).read_text(encoding="utf-8"))
        for message in catalogue.messages.values():
            message.references = message.comments = message.translator = ()
        return catalogue

    return {(subject.name, code): read(code, subject) for subject in SETS for code in CODES}


@pytest.fixture(scope="module")
def compiled(tool, catalogues, tmp_path_factory):
    """Every set compiled into a temporary locale tree of its own, registered with Django.

    In the order the running instance uses: Postulo's own first, then the plugins'. Django
    merges `reversed(LOCALE_PATHS)` with each merge overriding the last, so first means
    *wins*, and a plugin cannot change a word of Postulo's interface by translating the
    same English string differently.
    """
    root = tmp_path_factory.mktemp("locale")
    trees = {}
    for subject in SETS:
        tree = root / subject.name.replace("/", "_")
        trees[subject.name] = tree
        for code in CODES:
            path = tree / languages.locale_dir_name(code) / "LC_MESSAGES" / "django.mo"
            path.parent.mkdir(parents=True)
            path.write_bytes(tool.compile_catalogue(catalogues[subject.name, code]))
    from django.utils.translation import trans_real

    previous = settings.LOCALE_PATHS
    settings.LOCALE_PATHS = [trees[name] for name in NAMES]
    trans_real._translations = {}
    trans_real._default = None
    yield trees
    settings.LOCALE_PATHS = previous
    trans_real._translations = {}
    trans_real._default = None


def test_the_settings_offer_every_selected_language():
    codes = dict(settings.LANGUAGES)
    # By name rather than by count: languages arrive one by one, and a total pinned here
    # would have to be edited by every one of them.
    for code in SELECTED:
        assert code in codes
    assert codes == languages.NATIVE_NAMES, "the settings offer exactly what the table holds"
    assert codes["pt-BR"] == "português (Brasil)"
    assert codes["pt-PT"] == "português (Portugal)", "each variant named by its own country"
    assert all(name == languages.NATIVE_NAMES[code] for code, name in settings.LANGUAGES), (
        "each language under its own name"
    )


def test_the_settings_offer_the_african_languages_too():
    """Phase two (#70): the rule is official or national status in an African state."""
    codes = dict(settings.LANGUAGES)
    for code in ("ar", "sw", "am", "ha", "yo", "zu", "af", "so", "rw", "wo", "mg", "ti"):
        assert code in codes, f"{code} is missing from the languages Postulo offers"


@pytest.mark.release
@pytest.mark.parametrize(("name", "code"), [pair for pair in EVERY if pair[1] in SELECTED], ids=str)
def test_every_selected_language_is_complete(name, code, catalogues):
    """A published version must not quietly leave a gap in a language its release selects.

    Every set, which is the whole reason #127 was allowed to give a plugin its own
    catalogue: for a plugin Postulo ships, Postulo is the author, and a string that leaves
    this test's sight is not translated by somebody else -- it is quietly untranslated.

    **Marked `release`, so it is deselected by default and run before a tag.** The promise
    is about what somebody installs, not about what is on a branch halfway through a feature.
    Holding every commit to every selected language meant translating twenty-four times before
    a string had been read by anybody, and the translations were made by the same hand that
    wrote the English a minute earlier -- work with a real cost and no reader. While a change
    is being made, English, French and European Portuguese are enough to see it in three
    languages and catch what only shows up in one. The sweep happens once, deliberately,
    against strings that have settled.

    `uv run pytest -m release` is step 1 of *Making a release* in `CONTRIBUTING.md`, and it
    is the only thing standing between an unfinished catalogue and a published version, so
    it does not get skipped when it is inconvenient.
    """
    catalogue = catalogues[name, code]
    missing = [m.msgid for m in catalogue.messages.values() if not m.translated]
    assert catalogue.messages, f"{name} {code}: empty catalogue"
    assert not missing, f"{name} {code}: {len(missing)} untranslated, e.g. {missing[:3]}"


# `scripts/messages.py check` in CI's Checks job, once per push (#725).
@pytest.mark.step
@pytest.mark.parametrize(("name", "code"), EVERY, ids=str)
def test_every_language_has_a_catalogue_with_the_right_plural_rule(name, code, catalogues):
    """True of every language the day it is added, translated or not.

    A catalogue with the wrong number of plural slots cannot be filled correctly later, so
    this is the thing to get right before anybody starts translating rather than after.
    """
    from postulo.core.messages_tool import same_plural_rule

    catalogue = catalogues[name, code]
    assert catalogue.messages, f"{name} {code}: empty catalogue"
    # The same rule, however it is spelt: Weblate writes its own spelling of it (#349).
    assert same_plural_rule(catalogue.header["Plural-Forms"], languages.PLURAL_FORMS[code])


# `scripts/messages.py check` in CI's Checks job, once per push (#725).
@pytest.mark.step
@pytest.mark.parametrize(("name", "code"), EVERY, ids=str)
def test_every_translation_keeps_its_placeholders_and_plural_forms(name, code, catalogues, tool):
    """Every reviewed one. A draft with a problem is a machine translation nobody has read,
    left out of the .mo file and shown to its next reader in Weblate (#706)."""
    problems = [
        problem
        for message in catalogues[name, code].messages.values()
        if not message.draft
        for problem in tool.message_problems(message, code)
    ]
    assert not problems, "\n".join(problems[:10])


# `scripts/messages.py extract --check` in CI's Checks job, once per push (#725).
@pytest.mark.step
@pytest.mark.parametrize("name", NAMES)
def test_the_catalogues_are_current(name, tool):
    """What the source says, the catalogues carry: no string added without a slot."""
    subject = next(s for s in SETS if s.name == name)
    extracted = tool.extract_all(subject)
    for code in CODES:
        catalogue = tool.parse(tool.po_path(code, subject).read_text(encoding="utf-8"))
        missing = set(extracted) - set(catalogue.messages)
        extra = set(catalogue.messages) - set(extracted)
        assert not missing, (
            f"{name} {code}: run scripts/messages.py extract; missing {sorted(missing)[:3]}"
        )
        assert not extra, (
            f"{name} {code}: run scripts/messages.py extract; stale {sorted(extra)[:3]}"
        )


# `scripts/messages.py extract --check` in CI's Checks job, once per push (#725).
@pytest.mark.step
@pytest.mark.parametrize("name", NAMES)
def test_the_catalogues_are_what_a_fresh_extraction_writes(name, tool):
    """Byte for byte -- which is a stricter question than the one above.

    The test before this compares the *set* of messages, so a catalogue keeps passing it
    while the `#:` lines beside every string name source lines that have moved. That is
    what `scripts/messages.py extract --check` catches, it runs in CI, and it was the only
    one of the pair the suite did not ask -- so a local run said "no problems" about a tree
    CI then refused (#292). There are no dates to set aside any more: the tool writes
    none, and the ones Weblate writes it keeps as found (#349).
    """
    subject = next(s for s in SETS if s.name == name)
    extracted = tool.extract_all(subject)
    for code in CODES:
        path = tool.po_path(code, subject)
        current = path.read_text(encoding="utf-8")
        fresh = tool.dump(tool.merge(extracted, tool.parse(current), code), code, subject)
        assert current == fresh, f"{name} {code}: run scripts/messages.py extract"


def test_a_string_belongs_to_exactly_one_set(tool):
    """Two sets claiming the same source file would translate it twice, differently."""
    seen: dict[str, str] = {}
    for subject in SETS:
        for path in tool.sources(subject):
            reference = path.relative_to(REPO).as_posix()
            assert reference not in seen, f"{reference} is claimed by {seen[reference]} too"
            seen[reference] = subject.name


@pytest.mark.heavy
def test_postulos_own_catalogue_comes_first(compiled):
    """Which is what decides a msgid two catalogues both define.

    Django merges `reversed(LOCALE_PATHS)`, each merge overriding the last, so the first
    path wins. Postulo's own being first means a plugin cannot change a word of Postulo's
    interface by translating the same English string its own way (#127). That the second
    path never wins is asserted directly in `tests/test_plugin_locale.py`.
    """
    assert SETS[0].is_core
    assert NAMES[0] == "postulo", "the order the sets are discovered in is the order they load"
    assert settings.LOCALE_PATHS[0] == compiled["postulo"]


@pytest.mark.heavy
@pytest.mark.parametrize("code", CODES)
def test_the_compiled_catalogue_loads_and_pluralises(code, compiled):
    """The plural rule, which has to be right before anybody translates against it.

    Arabic has six forms and Wolof has one; a catalogue whose header says otherwise gets
    filled wrongly and nobody finds out until a count is printed in the wrong shape.
    """
    path = compiled["postulo"] / languages.locale_dir_name(code) / "LC_MESSAGES" / "django.mo"
    with path.open("rb") as handle:
        catalogue = gettext.GNUTranslations(handle)
    forms = {catalogue.plural(n) for n in range(0, 200)}
    assert len(forms) == languages.nplurals(code), f"{code}: plural rule yields {forms}"
    one = catalogue.ngettext("%(counter)s company", "%(counter)s companies", 1)
    many = catalogue.ngettext("%(counter)s company", "%(counter)s companies", 2)
    assert "%(counter)s" in many
    # The form for one may say "one company" without the figure when it is never used for
    # another number, which is the rule `scripts/messages.py check` holds a translation to
    # (#893); where it also counts higher, as in Russian's 21, it must carry it.
    if TOOL.counts_beyond_one(code)[catalogue.plural(1)]:
        assert "%(counter)s" in one


def sound_translations(catalogue, code: str) -> list:
    """The plain messages of ``catalogue`` that are translated into other words than the
    English and that `compile` keeps: a draft with a problem is left out of the .mo."""
    return [
        m
        for m in catalogue.messages.values()
        if m.translated
        and m.plural is None
        and m.context is None
        and m.msgstr[0] != m.msgid
        and not TOOL.message_problems(m, code)
    ]


@pytest.mark.heavy
@pytest.mark.parametrize("code", CODES)
def test_a_started_catalogue_actually_translates(code, compiled, catalogues):
    """Not one string in particular, which a machine draft may have broken and `compile`
    left out (#893), but the first of the catalogue's own that it compiles."""
    if code not in started(catalogues):
        pytest.skip(f"{code}: nobody has begun this catalogue yet")
    probes = sound_translations(catalogues["postulo", code], code)
    if not probes and languages.primary(code) == "en":
        # A variety of the source language may rightly say everything as the source does.
        pytest.skip(f"{code}: English, whose words may all be the source's own")
    assert probes, f"{code}: begun, but nothing in it would be compiled"
    path = compiled["postulo"] / languages.locale_dir_name(code) / "LC_MESSAGES" / "django.mo"
    with path.open("rb") as handle:
        catalogue = gettext.GNUTranslations(handle)
    probe = probes[0]
    assert catalogue.gettext(probe.msgid) == probe.msgstr[0], (
        f"{code}: compiled but translating nothing"
    )


@pytest.mark.heavy
@pytest.mark.parametrize("name", [n for n in NAMES if n != "postulo"])
def test_a_plugins_own_strings_reach_the_reader(name, compiled, catalogues):
    """The point of the whole exercise: a plugin's catalogue is one Django actually reads.

    A plugin with no catalogue shows English, which is right for a third party and would be
    a regression for a built-in somebody reads in Portuguese today. The compiled tree the
    other tests use is the running instance's LOCALE_PATHS in the running instance's
    order, so this asks the question the way a reader asks it.
    """
    catalogue = catalogues[name, "pt-PT"]
    english, message = next(iter(catalogue.messages.items()))[1].msgid, None
    for candidate in catalogue.messages.values():
        if candidate.translated and candidate.plural is None:
            english, message = candidate.msgid, candidate
            break
    if message is None:
        # A catalogue whose every message was reworded has nothing translated until Weblate has
        # drafted the new words (#881, #882); translations are written there and nowhere else.
        pytest.skip(f"{name}: no message is translated into pt-PT yet")

    with translation.override("pt-PT"):
        assert translation.gettext(english) == message.msgstr[0]
    with translation.override("en-GB"):
        assert translation.gettext(english) == english


@pytest.mark.heavy
@pytest.mark.parametrize("code", CODES)
def test_the_interface_renders_in_every_language(client, user, code, compiled, catalogues):
    """Each language, one full page: nothing raises, and the page says which it is in.

    Every language, including one whose catalogue is still empty — an untranslated
    language must render an English page rather than fail, because that is what an
    operator setting it as the instance default will get, and half a phase's languages
    are in that state at any time.
    """
    user.profile.language = code
    user.profile.save()
    client.force_login(user)
    response = client.get(reverse("applications:list"))
    assert response.status_code == 200
    body = response.content.decode()
    assert f'lang="{code}"' in body
    assert f'dir="{languages.direction(code)}"' in body
    if code not in started(catalogues):
        return
    with translation.override(code):
        heading = translation.gettext("Applications")
    # The heading is the catalogue's own word for it wherever it has a sound one. That word
    # may be "Applications" (Dutch, Swedish, every variety of English), and a catalogue that
    # has begun need not have reached it yet; how complete each is, is the gate's question
    # and the release's, not this page's (#893).
    held = catalogues["postulo", code].messages.get((None, "Applications"))
    if held is not None and held.translated and not TOOL.message_problems(held, code):
        assert heading == held.msgstr[0], f"{code}: the page does not read its catalogue"
    assert heading in body


@pytest.mark.heavy
@pytest.mark.django_db
def test_a_language_nobody_has_translated_is_not_offered(catalogues):
    """Offering somebody their language and handing them English is a promise with
    nothing behind it. The catalogue waits for a translator; the option appears with them."""
    from postulo.accounts.forms import language_choices

    offered = {code for code, _label in language_choices()[1:]}
    # As the reader sees it: a language is begun when any of its catalogues -- Postulo's own
    # or a plugin's -- has a translated string, which is what the picker reads.
    begun = {
        code
        for code in CODES
        if any(
            m.translated
            for subject in SETS
            for m in catalogues[subject.name, code].messages.values()
        )
    }
    empty = set(CODES) - begun
    if not empty:
        pytest.skip("every language has begun, so none is left to be withheld")
    assert not (offered & empty), f"offered but wholly untranslated: {sorted(offered & empty)}"
    assert set(started(catalogues)) <= offered | {languages.SOURCE}


def test_the_state_of_a_translation_is_never_part_of_a_languages_name(client, user, monkeypatch):
    """A language's name is the option, and how well it is translated is said apart from it.

    It used to be appended to the option text — "Deutsch — machine translation, awaiting
    review" — which put an English phrase inside the one option that has to be wholly in
    German, because that option carries `lang="de"` and a screen reader will pronounce
    every word of it accordingly. Then it was the group an option sat in, which put the two
    forms of one language under different headings (#1053): the menu groups a language's
    variants now, and the rows of *Settings -> Language and time* say the state of each.
    """
    from postulo.accounts import forms
    from postulo.core import languages as languages_module

    monkeypatch.setattr(
        languages_module,
        "_STATUS",
        {
            "de": {"total": 10, "translated": 10, "drafts": 10, "percent": 100},
            "fr-FR": {"total": 10, "translated": 10, "drafts": 0, "percent": 100},
            "pl": {"total": 10, "translated": 4, "drafts": 4, "percent": 40},
        },
    )
    with translation.override("en-GB"):
        names = dict(forms.language_choices()[1:])

    assert names["de"] == "Deutsch", "drafts or none, the name alone"
    assert names["fr-FR"] == "français (France)"
    assert names["sv"] == "svenska", "no status known: the name alone"
    # A bare percentage carries no language of its own, so it may stay beside the name.
    assert names["pl"] == "polski (40%)"

    client.force_login(user)
    rows = forms.LocaleForm(instance=user.profile).language_groups()
    states = {option["code"]: option["state"] for group in rows for option in group["options"]}
    assert states["de"] == "draft" and states["fr-FR"] == "reviewed" and states["pl"] == "partial"


def test_every_language_says_which_language_it_is_in(client, user):
    """WCAG 2.2 3.1.2, Language of Parts, at level AA.

    Every entry is written in its own language, and without `lang` a screen reader reads
    all of them with the rules of whatever the interface is set to. This is the one list
    in Postulo where that matters most: it is where somebody who cannot read the current
    language has come to get out of it.
    """
    import re

    client.force_login(user)
    html = client.get(reverse("settings:locale")).content.decode()

    rows = re.findall(r'<input type="radio" class="input" name="language" value="([^"]*)"', html)
    assert len(rows) > 20, "the whole list is there"

    for code in rows:
        if not code:
            continue
        assert f'lang="{code}"' in html, f"{code} does not say what language it is in"

    # The default row names the instance default in its own language (#698): that name has
    # a `lang`, and the words about it, in the interface language, have none of their own.
    default_row = html.split('name="language" value=""')[1].split("</label>")[0]
    assert re.search(r'<span lang="[A-Za-z-]+">[^<]+</span>', default_row)
    assert "<span >" not in html and 'lang=""' not in html
    outside = re.sub(r"<span lang=[^>]*>[^<]*</span>|<[^>]+>", "", default_row)
    assert "Default" in outside, "the word is outside the span, in the interface language"


def test_each_language_shows_its_flag_without_reading_it_out(client, user):
    """A flag beside a name the person can already read is decoration, and is marked so.

    An image rather than the two regional indicator characters this used to assert. Those
    cost no request and drew a flag nearly everywhere, and on Windows they drew the two
    letters, which is not a fallback but a thing that looks broken (#88).
    """
    import re

    from postulo.core import languages

    client.force_login(user)
    html = client.get(reverse("settings:locale")).content.decode()

    images = re.findall(r"<img [^>]*class=\"flag\"[^>]*>", html)
    countries = {re.search(r'data-flag="([a-z-]+)"', tag).group(1) for tag in images}
    assert "gr" in countries, "Greek is Greece, which its code does not say"
    assert "cz" in countries
    assert "ie" in countries, "Irish is Ireland, likewise"
    assert "es-ct" in countries, "Catalan is Catalonia, which is not a country at all"

    # Every language the picker offers and that has a home shows its flag. A language whose
    # catalogue nobody has started is not offered at all (#70), so its flag is absent here
    # rather than missing, which is why this counts what is on the page and not the table.
    from postulo.accounts.forms import language_choices

    offered = {code for code, _label in language_choices()[1:]}
    expected = {
        languages.flag_country(code).lower() for code in offered if languages.flag_country(code)
    }
    assert expected <= countries, f"missing from the picker: {sorted(expected - countries)}"

    # Decoration, and marked as such: the name beside it already says which language this
    # is, and "Greek flag, Ελληνικά" is worse for a screen reader than silence.
    for tag in images:
        assert 'alt=""' in tag and 'aria-hidden="true"' in tag, tag


def test_a_language_with_no_uncontested_home_is_given_no_flag():
    """The rule the African set forced, and the reason it is a rule and not an oversight.

    Arabic is twenty-two countries; Swahili is four; Sesotho is Lesotho's as much as South
    Africa's. Europe answered the same question a different way where it honestly could —
    Catalan's home is a subdivision rather than nothing — and these are the languages where
    not even that is true. A wrong flag against somebody's language is not a small wrong,
    and the picker copes perfectly well with a blank.
    """
    from postulo.core import languages

    for code in ("ar", "sw", "ha", "st", "tn", "ss", "ti", "om", "ln", "ee", "ff", "yo", "ig"):
        assert languages.flag_country(code) == "", f"{code} was given a flag it should not have"
    # And the ones that do have an uncontested home keep theirs.
    for code in ("am", "rw", "mg", "so", "sn", "ny", "wo", "bm", "kab"):
        assert languages.flag_country(code), f"{code} has one home and should carry its flag"


def test_a_documents_language_menu_says_the_same(client, user):
    """A CV's and a letter's language field list the same names, so they need the same."""
    import re

    client.force_login(user)
    html = client.get(reverse("documents:letter_create")).content.decode()
    field = html[
        html.index('name="language"') : html.index("</select>", html.index('name="language"'))
    ]
    assert 'lang="pt-PT"' in field or 'lang="de"' in field
    for option in re.findall(r'<option value="([^"]+)"[^>]*>', field):
        assert f'lang="{option}"' in field


def test_a_right_to_left_language_flips_the_page(client, user, settings):
    """No EU language is right-to-left; the page is ready for the phase that brings one."""
    settings.LANGUAGES = [*settings.LANGUAGES, ("ar", "العربية")]
    user.profile.language = "ar"
    user.profile.save()
    client.force_login(user)
    body = client.get(reverse("applications:list")).content.decode()
    assert 'lang="ar"' in body and 'dir="rtl"' in body


def test_the_extractor_knows_every_name_a_translation_function_is_called_by(tool):
    """`messages.py` reads the source rather than importing it, so it knows a call by the
    name at the call site and by nothing else.

    Three plugins imported `gettext_lazy as _lazy`, and their descriptions were therefore
    never extracted and never translatable — silently, for as long as they had existed. The
    catalogues were complete and the strings were not in them, which is the one shape of
    translation bug nothing else here can see (found in #149).
    """
    import re

    aliases = set()
    for path in tool.sources():
        if path.suffix != ".py":
            continue
        text = path.read_text(encoding="utf-8")
        for original, alias in re.findall(
            r"from django\.utils\.translation import (\w+) as (\w+)", text
        ):
            if original in tool.CALLS:
                aliases.add(alias)

    unknown = sorted(alias for alias in aliases if alias not in tool.CALLS)

    assert not unknown, (
        f"{unknown} name a translation function that scripts/messages.py does not know, so "
        f"every string passed to them is silently untranslatable. Add each to CALLS."
    )


def test_every_translation_call_gives_its_texts_as_literals(tool):
    """The extractor reads call sites, so a text handed over in a variable is in no catalogue.

    `ngettext(one, many, n)` over a tuple of texts compiled, ran and showed English in every
    language, and the extraction check could not notice because a fresh extraction does not
    see those strings either (#388).
    """
    import ast

    offenders = []
    for path in sorted((REPO / "src" / "postulo").rglob("*.py")):
        if tool.SKIP_DIRS & set(path.relative_to(REPO / "src" / "postulo").parts[:-1]):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id not in tool.CALLS:
                continue
            for index in tool.CALLS[node.func.id]:
                if index is None or index == tool.CALLS[node.func.id][2]:
                    continue
                argument = node.args[index] if len(node.args) > index else None
                if not (isinstance(argument, ast.Constant) and isinstance(argument.value, str)):
                    offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")
                    break

    assert not offenders, (
        f"{offenders}: a message or plural text that is not a string literal is never "
        f"extracted. Write each text inside the call."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("code", ["fr-FR", "pt-PT", "pt-BR"])
def test_the_company_delete_page_counts_in_the_readers_language(
    client, user, code, compiled, catalogues
):
    from postulo.applications.models import Application, Status
    from postulo.jobs.models import Company, JobPosting

    company = Company.objects.create(owner=user, name="Black Mesa")
    for title in ("One", "Two"):
        posting = JobPosting.objects.create(owner=user, company=company, title=title)
    Application.objects.create(owner=user, posting=posting, status=Status.APPLIED)
    user.profile.language = code
    user.profile.save()
    client.force_login(user)

    page = client.get(reverse("jobs:company_delete", args=[company.pk])).content.decode()

    assert "2 postings" not in page
    assert "1 application" not in page
    with translation.override(code):
        expected = translation.ngettext("%(count)d posting", "%(count)d postings", 2) % {"count": 2}
    assert expected in page


# ------------------------------------------------------- the word for a classification (#705)


def test_the_interface_says_type_and_never_kind_on_its_own():
    """`kind` is the name in code; a person sees *Type*, and *Typography* is another word."""
    from postulo.core import messages_tool

    messages_tool.use(Path(__file__).resolve().parents[1])
    core = messages_tool.core_set()
    for code in ("fr-FR", "pt-PT", "pt-BR"):
        catalogue = messages_tool.parse(messages_tool.po_path(code, core).read_text("utf-8"))
        ids = {key[1] for key in catalogue.messages}
        assert not ids & {"Kind", "kind"}, f"{code} still has a standalone Kind label"
        assert {"Type", "type", "Typography", "Period"} <= ids
    # Which words a language uses is Weblate's to say (#706); that the two are different
    # words is what this repository asks of them.
    for code in ("fr-FR", "pt-PT"):
        catalogue = messages_tool.parse(messages_tool.po_path(code, core).read_text("utf-8"))
        kind = catalogue.messages[(None, "Type")].msgstr[0]
        typography = catalogue.messages[(None, "Typography")].msgstr[0]
        if kind and typography:
            assert kind != typography, f"{code} says Type and Typography with one word"


# ------------------------------------------------------ a number beside a noun (#391)

COUNT_PLACEHOLDERS = (
    "count",
    "days",
    "seconds",
    "minutes",
    "files",
    "total",
    "sent",
    "more",
    "counter",
)

#: A number, then a word or another placeholder: the shape of "1 copies sent".
COUNTED_NOUN = re.compile(r"%\((?:" + "|".join(COUNT_PLACEHOLDERS) + r")\)[sd]?\s+(?:[^\W\d_]|%\()")

#: Sentences where the placeholder is not a count of the noun after it. Each says why.
NOT_A_COUNT: dict[str, str] = {
    "%(count)d %(noun)s changed.": "chooses its noun by hand; left to its own issue",
}

GETTEXT_NAMES = {"_", "gettext", "gettext_lazy", "pgettext", "pgettext_lazy"}


def single_form_messages() -> list[tuple[str, int, str]]:
    """Every message written in a single-form call, as (file, line, msgid).

    Read from the source rather than from the catalogue, so the answer is the same before and
    after the catalogues are regenerated: what is written is what is checked.
    """
    found = []
    for path in sorted((REPO / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in GETTEXT_NAMES or not node.args:
                continue
            # `pgettext(context, message)`: the message is the second argument.
            arg = (
                node.args[1] if name.startswith("pgettext") and len(node.args) > 1 else node.args[0]
            )
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((str(path.relative_to(REPO)), node.lineno, arg.value))
    return found


def test_no_message_puts_a_number_beside_a_noun_in_a_single_form():
    """ "Added 1 entries." and "3 application kept" are what a sentence with a count says when
    it has one form: wrong in English at one, and impossible to write in a language with three
    or more plural forms, because one `msgstr` holds one form. A sentence with a count is an
    `ngettext` with the count as its selector (#391)."""
    wrong = [
        f"{where}:{line}: {msgid!r}"
        for where, line, msgid in single_form_messages()
        if COUNTED_NOUN.search(msgid) and msgid not in NOT_A_COUNT
    ]
    assert not wrong, "a count beside a noun in a single-form message:\n" + "\n".join(wrong)


def test_the_detector_finds_a_count_beside_a_noun():
    assert COUNTED_NOUN.search("Added %(count)s entries.")
    assert COUNTED_NOUN.search("%(count)d %(kind)s")
    assert COUNTED_NOUN.search("Try again in %(seconds)d seconds.")
    assert not COUNTED_NOUN.search("%(count)s")
    assert not COUNTED_NOUN.search("Hello %(name)s, welcome")
    assert not COUNTED_NOUN.search("%(total)d.")


@pytest.mark.parametrize(
    ("source", "form", "kind"),
    [
        ("A <code>.whl</code> file", "Un fichier X16X", "HTML tags differ"),
        ("Fetch it again", "Tch tch tch tch tch Kwa mara", "a word is repeated"),
        ("There is one now.", "Jwale ho na le le le leng.", None),
        ("There is one now.", "Jaanong go na le le le lengwe.", None),
        ("Report · %(period)s", "Picha zote ........................", "run-off"),
        ("Row %(n)s", "Ligne %(n)s", None),
        ("Press <kbd>d</kbd>", "Appuyez sur <kbd>d</kbd>", None),
    ],
)
def test_machine_run_off_is_named(source, form, kind, tool):
    """What the first LibreTranslate pass got wrong beyond placeholders."""
    message = tool.Message(msgid=source, msgstr=[form])
    found = tool.quality_problems(message)
    assert (kind is None and not found) or (kind and any(kind in p for p in found))


def test_each_release_line_selects_known_languages_with_a_catalogue_each():
    """The list names languages as Postulo writes them, each scaffolded in every set (#347)."""
    for line, codes in TOOL.SELECTED.items():
        assert len(set(codes)) == len(codes), f"{line} names a language twice"
        for code in codes:
            assert code in languages.NATIVE_NAMES, f"{line}: {code} is not a language Postulo has"
            assert code != languages.SOURCE, f"{line}: the source is complete by definition"
            for subject in SETS:
                assert TOOL.po_path(code, subject).is_file(), f"{line}: no {subject.name} {code}"


def test_a_later_release_keeps_every_language_of_the_one_before():
    lines = sorted(TOOL.SELECTED, key=lambda line: tuple(int(part) for part in line.split(".")))
    for earlier, later in itertools.pairwise(lines):
        dropped = set(TOOL.SELECTED[earlier]) - set(TOOL.SELECTED[later])
        assert not dropped, f"{later} drops {sorted(dropped)}, which {earlier} required"


def test_the_version_in_the_checkout_has_its_languages_selected():
    """A version bump to a line with no list fails here, on every commit, not at the tag."""
    from postulo import __version__

    assert TOOL.selected(__version__) == TOOL.SELECTED[TOOL.release_line(__version__)]


def test_a_patch_release_holds_its_line_and_an_unknown_line_is_refused():
    assert TOOL.selected("0.5.2") == TOOL.SELECTED["0.5"]
    assert TOOL.selected("0.5.0rc1") == TOOL.SELECTED["0.5"]
    with pytest.raises(ValueError, match="SELECTED"):
        TOOL.selected("99.0.0")


def test_the_release_gate_command_reads_the_list(capsys):
    """`postulo-messages gate --release` gates exactly the selected languages."""
    asked = []
    original = TOOL.cmd_gate
    TOOL.cmd_gate = lambda codes: asked.append(codes) or 0
    try:
        assert TOOL.main(["gate", "--release", "0.5.0"]) == 0
        assert TOOL.main(["gate", "fr-FR", "pt-PT"]) == 0
    finally:
        TOOL.cmd_gate = original
    assert asked == [list(TOOL.SELECTED["0.5"]), ["fr-FR", "pt-PT"]]
