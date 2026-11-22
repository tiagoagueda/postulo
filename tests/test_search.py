"""One search box over everything, grouped by kind, owner-scoped, with the passage marked."""

import datetime as dt

import pytest
from django.core.files.base import ContentFile
from django.template import Context, Template
from django.urls import reverse
from django.utils import timezone

from postulo.api.models import ApiToken
from postulo.applications.models import Application, Reminder, Status
from postulo.applications.services import change_status, record_event
from postulo.core import search as searching
from postulo.documents.models import CV, CoverLetter, RenderedDocument, UploadedDocument
from postulo.jobs.models import Company, Contact, Industry, JobPosting
from postulo.resume.models import Experience

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(user, other_user):
    """A little of everything, with the word "portal" scattered where it should be found."""
    aperture = Company.objects.create(
        owner=user, name="Aperture Science", location="Cambridge", notes="They build portals."
    )
    aperture.industries.set(Industry.named(user, ["Research"]))
    Contact.objects.create(owner=user, company=aperture, name="Cave Johnson", role="CEO")
    listing = JobPosting.objects.create(
        owner=user, company=aperture, title="Portal Researcher", description="Study portals."
    )
    applied = JobPosting.objects.create(owner=user, company=aperture, title="Test Engineer")
    application = Application.objects.create(owner=user, posting=applied, status=Status.DRAFT)
    change_status(application, Status.APPLIED)
    change_status(application, Status.REJECTED)
    record_event(
        application,
        summary="Spoke to Cave",
        body="He mentioned the portal gun project and a start in March.",
        occurred_at=timezone.now() - dt.timedelta(days=3),
    )
    Reminder.objects.create(
        owner=user,
        application=application,
        summary="Ask about the portal team",
        due_at=timezone.now(),
    )
    CoverLetter.objects.create(
        owner=user, name="Aperture letter", body="I have always admired portal research."
    )
    CV.objects.create(
        owner=user, name="Research CV", headline="Physicist", summary="Ten years of portals."
    )
    UploadedDocument.objects.create(
        owner=user,
        title="Portfolio",
        notes="Photos of the portal prototype",
        file=ContentFile(b"%PDF-1.7 x", name="p.pdf"),
    )
    RenderedDocument.objects.create(
        owner=user,
        title="CV for Aperture",
        kind="cv",
        application=application,
        file=ContentFile(b"%PDF-1.7 y", name="s.pdf"),
        source_text="Led the portal calibration team for three years.",
        rendered_at=dt.datetime(2026, 5, 12, tzinfo=dt.UTC),
    )
    Experience.objects.create(
        owner=user,
        organisation="Black Mesa",
        role="Portal technician",
        start_date=dt.date(2020, 1, 1),
        summary="Kept the portals open.",
    )
    # Somebody else's, with the same word everywhere.
    theirs = Company.objects.create(owner=other_user, name="Portal Ltd", notes="portal portal")
    JobPosting.objects.create(owner=other_user, company=theirs, title="Portal Manager")
    return {"application": application, "listing": listing, "company": aperture}


def kinds(groups) -> dict:
    return {group.kind: group for group in groups}


def test_everything_is_searched_and_grouped_and_nothing_of_anyone_elses(user, world):
    groups = kinds(searching.search(user, "portal"))
    assert set(groups) == {
        "applications",
        "listings",
        "companies",
        "contacts",
        "reminders",
        "sent",
        "letters",
        "cvs",
        "uploads",
        "career",
    } - {"contacts"}
    assert [hit.title for hit in groups["listings"].hits] == ["Portal Researcher"]
    assert [hit.title for hit in groups["companies"].hits] == ["Aperture Science"], "not Portal Ltd"
    assert groups["applications"].hits[0].title == "Test Engineer", (
        "a rejected application still counts"
    )
    assert "portal gun" in groups["applications"].hits[0].excerpt
    assert groups["career"].hits[0].title == "Portal technician · Black Mesa"


def test_the_case_of_accented_and_non_latin_letters_is_folded_on_sqlite(user):
    """SQLite's own LIKE folds A-Z only: "école" missed "École" (#505)."""
    for name in ("École Polytechnique", "Škoda", "Αθηναϊκή Εταιρεία"):
        Company.objects.create(owner=user, name=name)

    for query, name in (
        ("école", "École Polytechnique"),
        ("škoda", "Škoda"),
        ("αθηναϊκή", "Αθηναϊκή Εταιρεία"),
        ("ÉCOLE", "École Polytechnique"),
    ):
        groups = kinds(searching.search(user, query))
        assert [hit.title for hit in groups["companies"].hits] == [name], query


def test_the_link_to_all_of_a_group_keeps_the_query_whole(user):
    """`&` and `#` once cut the query off where the address read them as syntax (#506)."""
    from urllib.parse import parse_qs, urlsplit

    Company.objects.create(owner=user, name="R&D #1 Labs")

    groups = kinds(searching.search(user, "R&D #1"))

    assert parse_qs(urlsplit(groups["companies"].more_url).query)["q"] == ["R&D #1"]
    assert "#" not in groups["companies"].more_url


def test_no_group_offers_a_link_that_opens_its_list_unfiltered(user, world):
    for group in searching.search(user, "portal"):
        assert not group.more_url or "q=portal" in group.more_url, group.kind


def test_the_linked_applications_page_holds_as_many_rows_as_the_group_counts(client, user, world):
    """The text was in the timeline only, which the list's own box did not read (#506)."""
    client.force_login(user)
    group = kinds(searching.search(user, "portal gun"))["applications"]
    assert group.total == 1

    response = client.get(group.more_url)

    assert response.context["paginator"].count == group.total


def test_the_linked_companies_and_listings_pages_hold_as_many_rows_as_the_group_counts(
    client, user, world
):
    client.force_login(user)
    groups = kinds(searching.search(user, "portals"))

    for kind in ("companies", "listings"):
        response = client.get(groups[kind].more_url)
        assert response.context["paginator"].count == groups[kind].total, kind


def test_a_career_hit_links_to_a_section_the_career_page_has(client, user):
    """The fragments the search wrote ("#experience", "#projects") were ids nowhere (#707)."""
    from urllib.parse import urlsplit

    from postulo.resume.models import Certification, Education, Project, Skill

    Experience.objects.create(
        owner=user, organisation="Zorbco", role="Welder", start_date=dt.date(2020, 1, 1)
    )
    Education.objects.create(owner=user, institution="Zorbco Institute", qualification="Diploma")
    Project.objects.create(owner=user, name="Zorbco Bridge")
    Certification.objects.create(owner=user, name="Zorbco Safety")
    Skill.objects.create(owner=user, name="Zorbco Casting")
    client.force_login(user)

    hits = kinds(searching.search(user, "Zorbco"))["career"].hits
    page = client.get(reverse("resume:overview")).content.decode()

    assert len(hits) == 5
    for hit in hits:
        fragment = urlsplit(hit.url).fragment
        assert f'id="{fragment}"' in page, hit.subtitle


def test_a_citation_count_is_found_by_its_source_and_its_paper(client, user):
    """By who counted, by what the person says of it and by the paper it counts (#697)."""
    from urllib.parse import urlsplit

    from postulo.resume.models import Citation, Publication

    paper = Publication.objects.create(owner=user, title="Zorbco optics")
    Citation.objects.create(
        owner=user,
        source="Quillfeather Index",
        count=12,
        as_of=dt.date(2026, 9, 1),
        publication=paper,
        summary="Self-citations left out",
    )
    client.force_login(user)
    page = client.get(reverse("resume:overview")).content.decode()

    for query in ("Quillfeather", "Self-citations", "Zorbco"):
        hits = [h for h in kinds(searching.search(user, query))["career"].hits if h.id]
        counted = [h for h in hits if h.subtitle == "citation count"]
        assert counted, query
        assert f'id="{urlsplit(counted[0].url).fragment}"' in page


def test_the_text_you_sent_says_where_it_went(user, world):
    groups = kinds(searching.search(user, "calibration"))
    hit = groups["sent"].hits[0]
    assert hit.subtitle == "in the CV you sent to Aperture Science on 12 May 2026"
    assert hit.url == world["application"].get_absolute_url()
    assert "calibration team" in hit.excerpt


def test_excerpts_frame_the_term_and_title_hits_come_first(user, world):
    text = "x" * 300 + " the portal appears here " + "y" * 300
    piece = searching.excerpt(text, "portal")
    assert piece.startswith("…") and piece.endswith("…") and "portal" in piece
    assert len(piece) < 200

    company = world["company"]
    Company.objects.create(owner=user, name="Zzz Portal Works", notes="")
    groups = kinds(searching.search(user, "portal"))
    titles = [hit.title for hit in groups["companies"].hits]
    assert titles == ["Zzz Portal Works", company.name], "the name hit before the notes hit"


def test_short_and_empty_queries_search_nothing(user, world):
    assert searching.search(user, "p") == []
    assert searching.search(user, "   ") == []
    assert searching.clean_query("  two   words  ") == "two words"


def test_the_page_groups_marks_and_links_to_more(client, user, world):
    for index in range(7):
        JobPosting.objects.create(
            owner=user, company=world["company"], title=f"Portal role {index}"
        )
    client.force_login(user)
    response = client.get(reverse("core:search"), {"q": "portal"})
    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-group="listings"' in html and 'data-group="sent"' in html
    assert "<mark>Portal</mark> role" in html, "marked in the passage's own capitals"
    assert "All 8 in Listings" in html and reverse("listings:list") in html
    assert 'role="status"' in html and "results for" in html

    nothing = client.get(reverse("core:search"), {"q": "zebra"}).content.decode()
    assert "Nothing matches" in nothing
    short = client.get(reverse("core:search"), {"q": "p"}).content.decode()
    assert "at least two characters" in short
    assert client.get(reverse("core:search")).status_code == 200


def test_the_header_has_the_box_and_the_shortcut_marker(client, user):
    client.force_login(user)
    html = client.get(reverse("core:home")).content.decode()
    # *Jump to anything* (#1199): a link to the search page, "/" named on it.
    assert "data-command-open" in html and 'aria-keyshortcuts="Control+K Meta+K /"' in html
    assert f'href="{reverse("core:search")}"' in html
    assert "<mark>" not in html


def test_search_needs_signing_in(client, db):
    response = client.get(reverse("core:search"), {"q": "portal"})
    assert response.status_code == 302 and "login" in response["Location"]


def test_highlight_escapes_what_it_does_not_mark():
    rendered = Template("{% load postulo %}{{ text|highlight:q }}").render(
        Context({"text": "<b>Portal</b> & portal", "q": "portal"})
    )
    assert rendered == "&lt;b&gt;<mark>Portal</mark>&lt;/b&gt; &amp; <mark>portal</mark>"
    plain = Template("{% load postulo %}{{ text|highlight:q }}").render(
        Context({"text": "<i>x</i>", "q": ""})
    )
    assert plain == "&lt;i&gt;x&lt;/i&gt;"


def test_highlight_and_excerpt_survive_a_dotted_capital_i():
    # "İ".lower() is two code points, which used to shift every later position (#377).
    assert searching.excerpt("İ" * 100 + " needle here", "needle", radius=5).count("needle")
    rendered = Template("{% load postulo %}{{ text|highlight:q }}").render(
        Context({"text": "İstanbul office", "q": "stan"})
    )
    assert rendered == "İ<mark>stan</mark>bul office"
    rendered = Template("{% load postulo %}{{ text|highlight:q }}").render(
        Context({"text": "In İzmir and İstanbul, stand-up", "q": "stand"})
    )
    assert rendered == "In İzmir and İstanbul, <mark>stand</mark>-up"


def test_the_api_returns_the_same_groups(client, user, world):
    _record, raw = ApiToken.issue(user, "Agent", scopes=("read",))
    headers = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}
    response = client.get("/api/v1/search?q=portal&limit=2", **headers)
    assert response.status_code == 200
    groups = {group["kind"]: group for group in response.json()}
    assert groups["listings"]["hits"][0]["title"] == "Portal Researcher"
    assert groups["listings"]["hits"][0]["web_url"].startswith("http://testserver/")
    assert groups["sent"]["hits"][0]["subtitle"].startswith("in the CV you sent to Aperture")
    assert all(len(group["hits"]) <= 2 for group in groups.values())
    assert client.get("/api/v1/search?q=p", **headers).json() == []
    assert client.get("/api/v1/search", **headers).status_code == 422, "q is required"


def test_a_sent_cover_letter_is_named_by_its_own_sentence(user, world):
    """The sentence is whole per kind, so a catalogue cases the noun itself (#392)."""
    rendered = RenderedDocument.objects.get(application=world["application"])
    rendered.kind = "cover_letter"
    rendered.save()
    hit = kinds(searching.search(user, "calibration"))["sent"].hits[0]
    assert hit.subtitle == "in the cover letter you sent to Aperture Science on 12 May 2026"


# ------------------------------------------------- one question a group (#1116)


def test_a_search_asks_each_group_one_question(user, world, django_assert_num_queries):
    """Each group counted its matches and then fetched them: two scans where one does (#1116).

    One statement for each of the nine groups with a table of their own and for each of the
    eleven models of the career, and the two prefetches of the one company that is found.
    """
    searching.search(user, "portal")  # the content types are remembered after the first

    with django_assert_num_queries(22):
        groups = kinds(searching.search(user, "portal"))

    assert groups["listings"].total == 1 and groups["career"].total == 1


def test_a_group_counts_its_rows_as_the_count_did_whatever_is_joined(
    user, other_user, world, monkeypatch
):
    """The total read off the first row is the number `COUNT` gave, and the hits the same (#1116).

    Over rows that have several of everything a group joins or looks into: a listing two
    people have a status on, a company with the word in three industries, two identifiers,
    two names and two addresses, an application with four timeline entries that hold it.
    """
    from postulo.core.models import PostalAddress
    from postulo.documents.models import ReferenceLetter
    from postulo.jobs.models import CompanyIdentifier, CompanyName, ListingStatus
    from postulo.resume.models import Citation, Publication

    company, application = world["company"], world["application"]
    for index in range(7):
        posting = JobPosting.objects.create(owner=user, company=company, title=f"Portal {index}")
        ListingStatus.objects.update_or_create(owner=user, posting=posting)
        ListingStatus.objects.create(owner=other_user, posting=posting, state="discarded")
    company.industries.set(Industry.named(user, ["Portals", "Portal repair", "Portal hire"]))
    for scheme, value in (("wikidata", "Qportal"), ("lei", "PORTAL00000000000000")):
        CompanyIdentifier.objects.create(owner=user, company=company, scheme=scheme, value=value)
    for language, town in (("fr", "Portal-sur-Mer"), ("pt", "Portalegre")):
        CompanyName.objects.create(
            owner=user, company=company, language=language, name="Portal SA", source="typed"
        )
        PostalAddress.objects.create(owner=user, holder=company, municipality=town)
    for day in range(4):
        record_event(application, summary=f"Portal call {day}", body="About the portal.")
    for index in range(6):
        Company.objects.create(owner=user, name=f"Portal maker {index}")
    referee = Contact.objects.create(owner=user, name="Portal Referee")
    upload = UploadedDocument.objects.create(
        owner=user, title="Letter", kind="reference", file=ContentFile(b"x", name="l.pdf")
    )
    ReferenceLetter.objects.create(owner=user, upload=upload, referee=referee)
    paper = Publication.objects.create(owner=user, title="Portal optics")
    for source in ("Portal Index", "Scholar"):
        Citation.objects.create(
            owner=user, source=source, count=3, as_of=dt.date(2026, 9, 1), publication=paper
        )

    asked = []
    take = searching.take

    def both(rows, limit, build):
        found = take(rows, limit, build)
        counted = searching.Found(total=rows.count(), hits=[build(row) for row in rows[:limit]])
        asked.append((rows.model.__name__, found, counted))
        return found

    monkeypatch.setattr(searching, "take", both)
    groups = kinds(searching.search(user, "portal", limit=3))

    assert len(asked) == 20, "the nine groups and the eleven models of the career"
    for name, found, counted in asked:
        assert found.total == counted.total, name
        assert found.hits == counted.hits, name
    totals = {kind: (group.total, len(group.hits)) for kind, group in groups.items()}
    assert totals["listings"] == (8, 3), "eight listings, not one per status on them"
    assert totals["companies"] == (7, 3), "seven companies, not one per industry or address"
    assert totals["applications"] == (1, 1), "one application, not one per timeline entry"
    assert totals["uploads"] == (2, 2) and totals["contacts"] == (1, 1)
    assert totals["career"] == (4, 3), "the career adds its models' totals up"
    assert not searching.search(user, "zebra"), "no first row to read a total off: none found"


def test_a_queryset_a_window_would_miscount_is_still_counted_on_its_own(user):
    """A window counts before `DISTINCT` and before a slice: those keep the `COUNT` (#1116)."""
    company = Company.objects.create(owner=user, name="Aperture Science")
    company.industries.set(Industry.named(user, ["Portals", "Portal repair", "Portal hire"]))
    for name in ("Black Mesa", "Cyberdyne", "Dharma"):
        Company.objects.create(owner=user, name=name)
    mine = Company.objects.for_user(user).order_by("name")

    joined = mine.filter(industries__name__icontains="portal")
    assert joined.count() == 3, "one row per industry: the join the search does not make"
    found = searching.take(joined.distinct(), 5, lambda row: row.name)
    assert (found.total, found.hits) == (1, ["Aperture Science"])

    found = searching.take(mine[:3], 2, lambda row: row.name)
    assert (found.total, found.hits) == (3, ["Aperture Science", "Black Mesa"])

    found = searching.take(mine.values_list("name", flat=True), 2, str.upper)
    assert (found.total, found.hits) == (4, ["APERTURE SCIENCE", "BLACK MESA"])
