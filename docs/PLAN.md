# Postulo — implementation plan

> **What this is.** The reasons the code is the shape it is: the mission, the decisions
> settled before any code was written, the stack, the data model, the plugin architecture,
> and the assumptions still open. It does not say where the project *is*: the
> [issue tracker][issues] is the authority on what is open and the [releases][releases] on
> what has shipped, and a status line here was stale within a week of every one (#255).
> It is revised at each release, which *Making a release* in `CONTRIBUTING.md` asks for.

[issues]: https://source.tiagoagueda.com/postulo/postulo/issues
[releases]: https://source.tiagoagueda.com/postulo/postulo/releases

## 1. Mission

Every applicant tracking system on the market is built for the company doing the hiring.
Postulo is built for the person applying.

It is a self-hosted web application where a job seeker keeps their applications, their
CVs, their cover letters, and the record of what actually happened — on hardware they
control, in a database they can export, under a licence that keeps it open.

From the Latin *postulo*, "I apply for". First person, deliberately.

## 2. Product decisions

These were settled before any code was written, because each one is expensive to reverse.

| Decision | Choice | Consequence |
| --- | --- | --- |
| Paying | **Never.** No paid tier, no licence key, no feature that unlocks later | People looking for work usually cannot pay for the tools to find it. A commitment, not a strategy; it precedes every other decision here. |
| Extensibility | **A plugin interface wherever a choice could reasonably vary** | Capture sources are the first; notifications are next, with SMTP built in and an Apprise plugin as the first external one (see the 0.2.0 milestone). Postulo's own implementations are plugins that ship in the box. |
| Security | **As secure as the project knows how to make it** | The application holds the most personal documents a person has while looking for work. Ownership-scoped queries, permission-checked files, a strict CSP, no unrequested network calls, security tests that fail the build, and dependency vulnerability checks on every run and on a schedule, so a new disclosure is noticed. A security report comes before any feature. |
| Accessibility | **Usable by everyone, at its fullest, including people with disabilities** | Server-rendered HTML that works with scripts off; keyboard-operable; names on icons or `aria-hidden`; colour never the only carrier of meaning; live regions for changes; WCAG 2.2 AA checked in the browser tests. A feature somebody cannot use is a bug. |
| Tenancy | **Multi-user from day one** | Every user-owned model carries an owner; every query is scoped. No painful retrofit later. |
| Documents | **Hybrid** | Structured CV content is the source of truth *and* externally authored files can be uploaded and versioned. |
| AI assistance | **Never inside Postulo** | The application is complete and useful without an API key, and none is ever asked for. Since 0.2.0 the other direction exists instead: [postulo-mcp](https://source.tiagoagueda.com/postulo/postulo-mcp) serves an agent the person already runs through the ordinary API, read-only unless they say otherwise (#19). |
| Posting capture | **Manual, URL, browser extension, plugin-extensible** | A plugin interface and a capture API exist from M4, so a browser extension is a later addition rather than a rewrite. Since 0.2.0 everything captured or typed lands in *Listings* first — the stage before applications, where a posting is shortlisted, discarded or applied to (#25). |
| Languages | **en-GB source; every official language of the European Union for 0.2.0; the rest of the world in phases** | Every user-facing string is translatable from the first commit. 0.2.0 ships catalogues for the 24 EU languages (machine-assisted drafts flagged `draft` until a speaker has read them); 0.3.0 added the rest of Europe and the Caucasus, and from there languages arrive in order of how many people speak them rather than by continent (#269), each a catalogue and nothing else. A right-to-left check happens before the first right-to-left language needs it. |
| Licence | **AGPL-3.0-or-later** | A modified Postulo run as a service must offer its source. |
| Hosting | **Forgejo primary, GitHub mirror** | CI lives in `.forgejo/`, which GitHub ignores. Issues and pull requests belong on Forgejo. |

## 3. Stack

Every version below was verified against PyPI and installed successfully on Python
3.14.7 during M0.

| Layer | Choice | Rationale |
| --- | --- | --- |
| Runtime | Python 3.12 to 3.14, managed by `uv` | 3.14 pinned locally via `.python-version`; CI covers all three |
| Framework | **Django 6.1** | 5.2 does not support Python 3.14. Brings built-in CSP, template partials, the Tasks API and `MAILERS` |
| Database | SQLite by default, PostgreSQL via `POSTULO_DATABASE_URL` | Self-hosting sanity: one file to back up. PostgreSQL for those who want it |
| Interface | Django templates, htmx 2, Tailwind v4; django-cotton for components since 0.4.0 | Server-rendered. No SPA, and no API-first tax on an application of this scale. Alpine.js was dropped — see below. Cotton is server-side only and turns an include with a `with` chain into a tag with declared parameters (#263) |
| Authentication | django-allauth, email as identifier | Invite-only by default via `POSTULO_REGISTRATION_OPEN` |
| API | **django-ninja** | Pydantic schemas serve double duty as the plugin data contract. Verified working on Python 3.14 with Django 6.1 during M0 |
| PDF | **WeasyPrint** by default, installed with Postulo; Playwright Chromium as a fallback | WeasyPrint needs Pango, which is trivial on Linux and awkward on Windows. `POSTULO_PDF_BACKEND` overrides the auto-detection |
| Background work | Django's `django.tasks` API with **`django-tasks-db`** | Django 6.1 ships the API but no worker; this package supplies the ORM-backed backend and the `db_worker` process. No Redis, no Celery |
| Static files | WhiteNoise | Media is deliberately not served this way — see section 6 |
| Quality | ruff, pytest, pytest-django, factory-boy, coverage, pre-commit | `filterwarnings = error` stops deprecations from accumulating |

### Corrections made during M0

Two items in the original plan did not survive contact with the packages:

- **`django-tasks` was the wrong dependency.** As of 0.12.0 it is a pure backport of
  Django's Tasks API, which Django 6.1 already ships, and its database backend was split
  out into `django-tasks-db`. That is what Postulo depends on; the backport is
  unnecessary here.
- **`EMAIL_BACKEND` is deprecated in Django 6.1** in favour of `MAILERS`, and the two may
  not be combined. All settings use `MAILERS`. This was caught by treating warnings as
  errors, which is precisely why that setting is switched on.

### Corrections made during M1

- **Alpine.js was dropped.** Alpine evaluates its expressions with `new Function()`,
  which requires `script-src 'unsafe-eval'`. Weakening the Content-Security-Policy of an
  application that stores personal documents, in exchange for sprinkles of client-side
  state, is a poor trade. htmx needs no `eval`, and the small amount of behaviour left
  over is plain JavaScript.
- **The compiled stylesheet is committed.** Tailwind needs Node, and requiring it to run
  Postulo would be an unpleasant surprise for someone self-hosting a Python application.
  Node is needed only to *change* the CSS; CI rebuilds it and fails if the committed
  file has drifted.
- **allauth needs telling that the user model has no username**, via
  `ACCOUNT_USER_MODEL_USERNAME_FIELD = None`. Without it, its forms look for a column
  that does not exist. *(Reversed for 0.2.0: accounts have a username again, chosen at
  signup and usable to sign in alongside the address — see #1.)*

### Corrections made during M2

- **The separate `Note` model was dropped.** It would have duplicated the event log,
  which already stores a timestamped entry with a body. A note is simply an event of
  kind "note", and companies and contacts keep a plain notes field. One timeline is
  easier to read, to query and to explain than two overlapping records.
- **Status transitions go through a service function**, never a signal. A signal fires
  on fixtures, imports and admin edits, where an automatic timeline entry is usually
  wrong. Routing the edit form through the same function was necessary too: saving the
  field directly left a status the log could not account for.
- **Aggregation drops `Meta.ordering`.** The paginated company list needed an explicit
  `order_by`, or pagination could repeat and skip rows between pages.
- **Number grouping is left to Django's locale machinery.** Hard-coding a thousands
  separator in a project that ships French and Portuguese would have been wrong in two
  of its three languages.

### Corrections made during M3

- **Highlights are text, one bullet per line, not rows.** Separate rows would have
  bought per-bullet reordering at the price of a formset on every editing screen, and
  would have turned a per-variant override into a fiddly set of selections rather than a
  textarea. The plan called for ordered bullet children; this is simpler and does the
  same job.
- **Cover letters are never rendered by Django's template engine.** A letter is text a
  person wrote, usually with fragments pasted from a job advert. Handing that to the
  template engine would let `{% ... %}` in the source reach into the application, so
  substitution is a regular expression over a fixed set of names and can do nothing
  else. There is a test that proves an expression in a letter is not evaluated.
- **Themes are choices, not user-editable rows.** A theme is a Django template plus a
  stylesheet; letting people upload those would mean executing their markup while
  rendering. User themes belong behind a deliberate decision.
- **A generic relation carries a real cost.** Two different models can share a primary
  key, so filtering `CVItem` by `object_id` alone matches rows it should not. Every
  query pairs it with the content type. A test caught this the hard way.
- **"Installed" and "usable" are different questions.** WeasyPrint is a Python package
  that loads Pango through the system linker, so on a machine without those libraries it
  is installed, findable, and raises OSError on import. Availability is therefore decided
  by attempting the import, not by asking whether the package exists.

### Corrections made during M4

- **Fetching a user-supplied URL is the security story of this milestone**, not parsing.
  Postulo runs on the same network as a router, a NAS and a hypervisor, so capture
  refuses anything resolving off the public internet, revalidates every redirect, and has
  no setting to permit otherwise. The parsers were the easy half.
- **BeautifulSoup and lxml were not added.** Reading JSON-LD out of a `<script>` element
  needs no cleverness, and the text fallback only has to be tidy enough for somebody to
  edit. The standard library's HTML parser does both, and a C extension is a poor thing
  to ask of someone installing this on their own server.
- **A length constraint on a Pydantic field runs before validators.** Declaring
  `max_length` on the description would have rejected an over-long advert instead of
  letting the validator truncate it — the opposite of the intent, and caught by a test.
- **django-ninja deprecated returning `(status, body)` tuples** in favour of `Status()`.
  Treating warnings as errors surfaced it immediately rather than at the next upgrade.

### Corrections made during M5

- **Every figure is read from the event log, not from current statuses.** This is the
  reason M2 stored both. An application that interviewed and was then rejected has a
  current status of "rejected"; counting statuses would report a search that reached
  three final rounds as having reached none.
- **Import merges companies and only companies.** A company is an identity keyed by its
  name — the rule intake already uses — so a forced import attaches to employers that
  exist rather than colliding with the per-owner unique name. Everything else is content
  and gets duplicated, which is what "force" should mean. Found because the first
  version violated the constraint and the test said so.
- **Bars are inline SVG rather than styled `div`s.** A width can only be computed at
  render time, and the Content-Security-Policy forbids inline style attributes. An SVG
  width is a presentation attribute rather than CSS, so the policy did not need
  loosening to draw a chart.
- **The download endpoint's docstring claimed POST-only before the code enforced it.**
  A test written from the docstring caught the discrepancy.

## 4. Repository layout

```
postulo/
├── manage.py
├── pyproject.toml            # uv-managed; extras: postgres, chromium, server
├── docker/                   # Dockerfile, compose files, entrypoint            (M6)
├── docs/                     # PLAN.md, THREAT-MODEL.md, TRANSLATING.md; PLUGINS.md
│                             # only points at the wiki
├── src/postulo/
│   ├── config/               # settings/{base,dev,prod,test}.py, urls, wsgi, asgi
│   ├── core/                 # OwnedModel, scoped querysets, Tag, layout, server settings
│   ├── locale/               # Postulo's own catalogues, one per language
│   ├── accounts/             # User, Profile, invites, recovery, the settings pages (M1)
│   ├── resume/               # structured career content                        (M3)
│   ├── documents/            # CV variants, cover letters, uploads, rendering   (M3)
│   ├── jobs/                 # Company, Contact, JobPosting, listings, capture (M2/M4)
│   ├── applications/         # Application, events, reminders, calendar, insights (M2/M5)
│   ├── notifications/        # events, the dispatcher, transports, the scheduler
│   ├── plugins/              # registry, the api surface, policy, installing, and the
│   │   │                     # plugins Postulo ships -- each a package with its
│   │   │                     # manifest, locale/ and code, none of it in core, and
│   │   │                     # tests/test_plugin_surface.py saying so:
│   │   ├── builtin/  builtin_notifications/  europass/  email/  smtp/  own_mail/
│   │   ├── localstore/  browser/  file_formats/  multiple_fields/  identifiers/
│   │   ├── phone_numbers/  postal_rules/  email_addresses/  social_profiles/  websites/
│   │   ├── employer_structure/  repositories/  link_services/  messaging_services/
│   │   ├── messaging_contacts/  maps/  gdpr/  webhook/  wikidata/
│   │   └── publication_lookups/  register_lookup/
│   └── api/                  # ninja routers, tokens, the change feed            (M4)
└── tests/                    # incl. tests/security/ and the browser suite tests/e2e/
```

**Which way an import points.** Every module sits in one of six layers, bottom first:
*foundation* (what the settings import, and the small leaves every layer may use),
*contract* (what a plugin is, how one is found, and the guard every outbound request goes
through), *records* (the models and what their fields are built from), *governance*
(installing, trusting and switching plugins), *features* (every app's services and forms,
and any module the table does not name), and *interface* (views, URLs, the admin, template tags, commands, migrations and
the API). A module imports its own layer or one below it, never one above, and no two modules
import each other -- counting the imports written inside functions, which is where a cycle
used to hide -- except three pairs written down with the reason each stays (#248).
`tests/test_import_layers.py` holds the table and fails on an upward import or a new cycle,
and `tests/test_imports_alone.py` imports every module first, in an interpreter that has
loaded nothing of Postulo's.

**What is not in this tree.** The documentation is a repository of its own, the wiki
(`postulo.wiki`, since #169): installing, configuration, hardening, every feature page,
and *Writing a plugin*. So are the official plugins that live outside the box --
`postulo-imap`, `postulo-apprise`, `postulo-dav`, `postulo-paperless`, `postulo-mcp` -- the
two browser extensions, `postulo-chromium` and `postulo-firefox`, the Thunderbird extension
`postulo-thunderbird`, the reference plugin
`postulo-helloworld`, and `postulo-templates`, the curated document templates. Each follows
the guide and carries its own catalogues; none is needed to run Postulo.

## 5. Data model

**Accounts.** `User` (email as identifier, defined before the first migration),
`Profile` (contact block, links, locale, default theme), `Invite`.

**Resume.** Reusable career content, written once and drawn on by every CV variant:
`Experience`, `Education`, `Skill` and `SkillGroup`, `Project`, `Certification`,
`Language`, with ordered `Bullet` children where they apply.

**Documents.**

- `CV` — a named variant such as "Backend EN" or "Data PT", which selects and orders
  resume content through `CVItem`, and may **override bullets per variant** without
  touching the master content.
- `CoverLetter` — a Markdown body with `{{company}}` and `{{role}}` placeholders,
  reusable as a template or bound to a single application.
- `Theme` — the HTML and CSS templates used for rendering.
- `UploadedDocument` — an externally authored PDF or DOCX, versioned and tagged.
- `RenderedDocument` — an **immutable PDF snapshot** taken at the moment of sending.
  This is the piece most trackers get wrong: months later you need to know which CV that
  employer actually read, not what your CV says today.

**Jobs.** `Company` (owner-scoped, so nothing leaks between accounts), `Contact`, and
`JobPosting` (title, location, remote type, salary range, URL, raw and cleaned
description, source, captured and closed timestamps).

**Applications.** `Application` (posting, status, applied date, channel, the documents
actually sent, priority, deadline), `ApplicationEvent` (an append-only timeline: applied,
acknowledged, screening, interview, assessment, offer, then accepted, rejected, withdrawn
or ghosted), and `Reminder`.

Status is stored both as a field and as an event log: the field drives the board, and the
log drives the analytics and never lies about history.

## 6. Self-hosting requirements treated as features

- **Private media.** Uploaded CVs carry a home address and a full employment history.
  Files are served only through an ownership-checked view, using `X-Accel-Redirect` or
  `X-Sendfile` when a reverse proxy is present. WhiteNoise handles static assets only.
  **Two pictures are not files** (#662): an avatar and a company's logo are at most a
  mebibyte each, so each is a row (`ProfilePicture`, `CompanyLogo`) with a foreign key and
  `on_delete=CASCADE`, written only by `core.pictures.keep` and answered by a worker
  through the same ownership checks. The database deletes them with their owner, which no
  receiver has to remember; documents, renders and kept pages stay files.
- **Export everything.** One command and one button produce a JSON dump and a media
  archive. Data ownership you cannot walk away with is not ownership.
- **Hardened defaults.** `DEBUG=False`, a required `POSTULO_SECRET_KEY`, strict
  `ALLOWED_HOSTS`, secure cookies, a restrictive Content-Security-Policy, a relocatable
  admin path, and invite-only registration.
- **No telemetry**, and outbound requests only for the features listed in the wiki's
  *Hardening* page ("Where the server is allowed to dial").

## 7. Plugin architecture

Designed in M0 and built in M4. This is what keeps the browser extension an addition
rather than a rewrite.

- **Contract.** A `JobPostingData` Pydantic schema. Every source — the URL fetcher, a
  third-party plugin, the future extension — produces exactly this and is validated
  identically.
- **Discovery.** `importlib.metadata` entry points under the group `postulo.sources`.
  Installing a package registers a source; core needs no changes.
- **Interface.** `can_handle(url)` and `parse(url, html) -> JobPostingData`, plus a
  declared name and version for the administration listing.
- **Built-in source.** schema.org `JobPosting` JSON-LD extraction, which most large
  boards embed, falling back to readability text extraction and then to a pre-filled
  manual form. Captures always land in a review screen; nothing is saved on a guess.
  What the review saves is a listing (0.2.0, #25): the person then shortlists, discards
  or applies, and only *Apply* creates an application.
- **API surface.** `POST /api/v1/captures`, authenticated with per-device capture tokens
  that are hashed at rest, scoped and revocable.
- **Good citizenship.** A single page fetch that the user initiated, honouring
  `robots.txt`. No bulk crawling of job boards.

## 8. Milestones

| # | Deliverable | State |
| --- | --- | --- |
| **M0** | Repository, toolchain, Django skeleton, split settings, custom user model, i18n wiring, CI, documentation | **Complete** |
| **M1** | Accounts and foundations: allauth flows, invitations, `OwnedModel` with isolation tests, private media delivery, the Tailwind and htmx layout | **Complete** |
| **M2** | Jobs and applications: companies, contacts, postings, applications, the event timeline, board and table views, reminders, notes, tags | **Complete** |
| **M3** | Documents: resume content, CV variants with per-variant overrides, cover letters, uploads and versioning, PDF rendering, snapshot on send | **Complete** |
| **M4** | Capture and plugins: URL fetching, the JSON-LD parser, the plugin registry, the review screen, the capture API and tokens, `docs/PLUGINS.md` | **Complete** |
| **M5** | Insights and data ownership: funnel and response-rate analytics, time to response, source conversion, search and filters, export and import | **Complete** |
| **M6** | Ship: Dockerfile, compose files for SQLite and PostgreSQL, health checks, installation documentation, v0.1.0 | **Complete** |

Each milestone ends green: migrations applied, tests passing, and a working interface.
M2 is the first point at which the application earns its keep, so nothing before it
should be gold-plated.

### After v0.1.0

The lettered milestones gave way to numbered ones, tracked as Forgejo milestones and not
restated here: a table of them in this file said *complete, unreleased* of a version that
had shipped and *in progress* of one that had closed, and promised 0.3.0 things it did not
hold (#255). What each milestone holds and where it stands is the tracker's to say; what
each *shipped* is the changelog's. For the record of shape rather than state: 0.2.0
(2026-09-07) brought the twenty-four languages of the Union, passkeys and SSO, the audit
findings, arrangeable widgets, Europass import, ORCID, the log and the metrics; 0.3.0
(2026-09-16) the rest of Europe, parent and child companies, reports, and the second
audit's fixes; 0.4.0 (2026-10-04) Cotton and Basecoat components, the review sweep's fixes
and the bug sweeps of the milestones after it, email sent from the person's own address,
CV choices of which details print, and a listing's history; 0.5.0 (2026-11-01) sharing
with people and groups, the map with street geocoding, sync pairings and the plugin
surface for reminders and interviews, themed reports, printing and table export on A4 or
US Letter, company registers and publication look-ups, European Digital Credentials, and
the release's 56 selected languages (#347); 0.5.5 (2026-11-16) Postulo's own PDF viewer,
suggestion sources with ESCO and GeoNames as bundled plugins, plugins installed only through
a signed manifest with holds and update notices, message templates, interview pages and kept
form answers, and every environment variable declared once; 0.5.6 (2026-12-23) Django's
security release 6.1.4, made from the 0.5.5 tag (#1324). The languages that were to be Africa's
milestone are now ordered by speakers (#269) across the releases after it.

**What was "deliberately after v1" and is now built.** The browser extension (two of them,
Chromium and Firefox, on M4's API as intended), email ingestion (`postulo-imap`) and
calendar synchronisation (`postulo-dav`) all exist as separate repositories, and the French
and Portuguese translations are two of the twenty-four that shipped in 0.2.0. What remains
from that list is **LLM assistance for tailoring**, still wanted, still a plugin, still
disabled by default and never required.

## 9. Open assumptions

1. **Docker was never available on the development machine**, which held for every
   milestone. Resolved after the fact by building and running the image on a Raspberry
   Pi over SSH: arm64, Debian, a host already running a dozen other containers. That one
   session found three defects nothing local would have — 162 log lines per PDF export,
   a check script that assumed membership of the docker group, and a Compose project
   named after its own directory.
2. **Development runs on SQLite, and on Windows with Chromium**, because WeasyPrint's
   system libraries are impractical there. Servers and CI use WeasyPrint, which is the
   default. CI installs Pango so that the one test rendering a real PDF actually runs
   rather than skipping.
3. **`django-tasks-db` does not yet declare Django 6.1** in its classifiers, although it
   sets no upper pin and installs and migrates cleanly. It is installed and configured,
   `core/scheduler.py` holds the lease and the heartbeat the container's health check
   reads, and `config/sqlite.py` and the document views already reason about not blocking
   a worker. Since #247 the slow work *is* queued -- `core/errands.py` enqueues an errand
   when `POSTULO_BACKGROUND_WORK` is on -- and the `worker` profile in `docker/compose.yml`
   is the process that empties the queue the Overview counts; with it off the slow work
   runs in the request, as it always did. The classifier gap is still the open part: the
   assumption stands until `django-tasks-db` declares the Django this project runs.
4. **Translation catalogues depend on contributors** — which turned out to be the wrong
   assumption, and the right one is subtler. Twenty-four languages shipped in 0.2.0
   without waiting for anybody, machine-drafted and each entry flagged as a draft until a
   speaker reads it, because a translation somebody can correct beats an English gap
   nobody notices. What still depends on contributors is **review**: every one of those
   catalogues is complete and none has been read by a native speaker. That review happens
   in Weblate at translate.tiagoagueda.com, one component per catalogue set, and since
   #706 so does every translation: new strings are drafted there (Weblate's own machine
   drafting was switched off in October 2026, its drafts too often wrong), speakers correct
   and approve them, and Weblate sends them back as a pull request; a commit that writes a
   translation anywhere else is refused (`scripts/messages.py guard`). A release carries
   every string in the languages it selects, a draft counting (`messages_tool.SELECTED`,
   `gate --release`, #347). The twenty-nine
   African catalogues exist and are empty, and a language is not offered until somebody
   has begun its catalogue — offering a language and handing back English is a promise
   with nothing behind it. Which language is begun next is decided by speakers, not by
   continent (#269).
