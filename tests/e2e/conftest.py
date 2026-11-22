"""Browser tests: a real Chromium driven against a live server.

These are excluded from the default run (``-m "not e2e"`` in ``pyproject.toml``) because
they need a browser installed. Run them with::

    uv run playwright install chromium
    uv run pytest -m e2e

CI runs them on every push in their own job, and runs a failure again alone with a trace.

Every page is drawn in DejaVu Sans, from files in `fonts/` beside this one, on every machine:
`_drawn_in_the_suites_own_font` below says why and how.
"""

import functools
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import weakref
from pathlib import Path

import pytest

pytest.importorskip("playwright", reason="the browser tests need the e2e dependency group")


def pytest_collection_finish(session):
    """Switch Django's async-safety guard off, when this run selected a browser test.

    Playwright's synchronous API drives an event loop inside the test thread, and Django
    refuses ORM calls from a thread that has a running loop unless told otherwise. Here the
    test thread *is* that thread, on purpose. The guard protects production code from
    accidental blocking in async views; it has nothing to protect in a test that is blocking
    by design.

    Here, not in a line run when this file is imported: a unit run imports this file too (it
    collects `tests/e2e` and deselects by marker afterwards), and the line switched the guard
    off for every unit test in every worker (#1160). Nor in a fixture: a conftest's autouse
    fixtures are set up in alphabetical order, and the ones that start the browser and the
    database would have to sort after it for ever. This runs once what is selected is known
    and before any fixture exists.
    """
    here = Path(__file__).resolve().parent
    if any(here in Path(str(item.path)).resolve().parents for item in session.items):
        os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")


@pytest.fixture(scope="session")
def base_url() -> None:
    """No base URL: every page is opened by its full address on the live server.

    pytest-playwright 0.10 dropped pytest-base-url and brings its own stand-in for this
    fixture, written as a session fixture on an instance, which pytest 9.2 deprecates. The
    suite makes warnings errors, so that stand-in failed the first browser test and every
    one after it. This fixture takes its place; nothing here ever used a base URL.
    """
    return None


EMAIL = "alex.morgan@example.org"
PASSWORD = "correct-horse-battery-staple"  # a test account's password, not a secret


# ------------------------------------------------------------------ the live server's database
@pytest.fixture(scope="session")
def live_server(django_db_setup, live_server):
    """pytest-django's live server, started once the test database is there (#1024).

    A browser run keeps its database in a file, so that each request thread has a connection
    of its own (`django_db_modify_db_settings` in `tests/conftest.py` says why). pytest-django
    decides which connections to hand to the server's threads as it starts it, by asking each
    whether it is in memory -- and the font check below starts the server before any test has
    asked for the database, while the connection still names `:memory:`, the setting the file
    replaces. Asked then, it answered yes, and the server shared the test thread's connection
    all the same. With the database set up first, the server finds the file and shares nothing.
    """
    return live_server


# -------------------------------------------------------------------- live server cleanup
# Every database wrapper this process creates, beside a weak reference to the thread that
# created it. Held rather than looked up, because a wrapper a dead thread created is
# exactly the object nobody can reach any more (#294).
_WRAPPERS: dict[int, tuple[weakref.ref, object]] = {}


def _register_every_wrapper() -> None:
    from django.db.utils import ConnectionHandler

    original = ConnectionHandler.create_connection

    def create_connection(self, alias):
        wrapper = original(self, alias)
        _WRAPPERS[id(wrapper)] = (weakref.ref(threading.current_thread()), wrapper)
        return wrapper

    ConnectionHandler.create_connection = create_connection


_register_every_wrapper()


def _close_connections_left_behind() -> None:
    """Close the database connections of threads that are no longer running (#294).

    A connection still open in a wrapper whose thread has gone cannot be closed by that
    thread's own clean-up, and the collector finalising it is what raises the
    ResourceWarning the suite has been tripping over. Closing it here, from a thread
    that is running, is the same close, done on time.
    """
    for ident, (thread, wrapper) in list(_WRAPPERS.items()):
        if thread() is not None:
            continue
        connection = getattr(wrapper, "connection", None)
        if connection is None:
            _WRAPPERS.pop(ident, None)
            continue
        try:
            connection.close()
        except sqlite3.InterfaceError:
            pass
        wrapper.connection = None
        _WRAPPERS.pop(ident, None)


@pytest.fixture(autouse=True)
def _orphaned_live_server_connections():
    """No test leaves a database connection for the collector to find (#294).

    The live server answers each request on its own thread, and a database wrapper lives
    in storage a thread can only see from itself, so when such a thread goes away the
    connection it opened cannot be closed and waits for the collector, which finalises
    it with a ResourceWarning that pytest attributes to whichever test is running at the
    moment. That is how the suite has been failing on an innocent test about one run in
    two.

    The connection is born while a request thread hosts an event loop. The Chromium PDF
    backend drives Playwright's synchronous API from the request itself, and asgiref's
    thread-critical storage switches a looping thread from thread-local to context
    storage, so a `connections` read in that window starts a second, thread-private
    connection the thread's own clean-up never sees.

    After each test, the wrappers whose thread has gone are closed. The collector is
    left nothing to find, and the ResourceWarning stays free to announce a genuinely
    new leak.
    """
    yield
    _close_connections_left_behind()


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """No service worker, except in the tests about it (#895).

    Since Postulo installs as an app, every signed-in page registers the worker, and the
    worker fetches the offline page in the background as it installs: in a fresh context,
    which is every test, one more request the test never asked for, still in flight when
    it may already be over. A request answered after the session has shut the live
    server's database down fails a run whose tests all passed, which is what a connection
    left open by `test_web_app.py` did on the first push. So the rest of the suite runs as
    it did before, and the worker has `test_web_app.py` to itself, which allows it and
    takes it down before each test ends.
    """
    return {**browser_context_args, "service_workers": "block"}


def _blocking_service_workers(new_context):
    @functools.wraps(new_context)
    def wrapper(self, *args, **kwargs):
        kwargs.setdefault("service_workers", "block")
        return new_context(self, *args, **kwargs)

    return wrapper


@pytest.fixture(scope="session", autouse=True)
def _no_service_worker_in_a_context_a_test_opens_itself():
    """The same for a context a test opens with `browser.new_context()` (#1046).

    `browser_context_args` reaches only the `page` and `context` fixtures, and 79 contexts
    in 37 files are opened by hand -- a phone viewport, scripts off -- so in those the
    worker installed and fetched the offline page after all. The live server then shared
    one in-memory SQLite connection between its request threads, and that fetch, answered
    while the next test's page was asking for the job list, hung both requests inside
    SQLite until the five-minute timeout stopped the browser job, twice in a row on
    #1041. A browser run keeps its database in a file since #1024, so each request thread
    has a connection of its own (`django_db_modify_db_settings` in `tests/conftest.py`);
    the worker stays blocked all the same, as a request nobody asked for, still in flight
    when the test is over. A test that does want the worker still says
    `service_workers="allow"`.
    """
    from playwright.sync_api import Browser

    original = Browser.new_context
    Browser.new_context = _blocking_service_workers(original)
    yield
    Browser.new_context = original


def pytest_terminal_summary(terminalreporter):
    """Page loads a walk asked for twice, so a stall stays in the log without failing it."""
    # Only where this run loaded the walks: the unit job has no Playwright to import them with.
    walks = sys.modules.get("tests.e2e.test_reflow")
    stalls = walks.STALLS if walks else []
    if stalls:
        terminalreporter.section("page loads that stalled and arrived on a second try")
        for line in stalls:
            terminalreporter.line(line)


def pytest_sessionfinish(session, exitstatus):
    """Sweep once more after the server stops, so a worker that dies while the last
    response is still in flight leaves no connection behind either (#294). Every test
    is over by then, so whatever is left in the registry can go."""
    _close_connections_left_behind()
    for ident, (_thread, wrapper) in list(_WRAPPERS.items()):
        connection = getattr(wrapper, "connection", None)
        if connection is None:
            _WRAPPERS.pop(ident, None)
            continue
        try:
            connection.close()
        except sqlite3.InterfaceError:
            pass
        wrapper.connection = None
        _WRAPPERS.pop(ident, None)


# ---------------------------------------------------------------- the long ones go first
#: The tests that walk every page, each a minute or more where the rest take seconds. Run
#: first, so that under xdist no worker is left holding one while the others sit idle (#721).
WALKS = frozenset(
    {
        "test_every_page_in_light_with_every_instrument",
        "test_every_page_in_dark_has_no_violations",
        "test_nothing_is_lost_at_two_hundred_percent_zoom",
        "test_no_page_scrolls_sideways_at_320_pixels",
        "test_everything_is_still_big_enough_when_somebody_asks_for_less_room",
    }
)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    # Last, after pytest has grouped the parametrised ones, or it scatters the walks again.
    items.sort(key=lambda item: getattr(item, "originalname", item.name) not in WALKS)


# --------------------------------------------------------------- the font every page is drawn in
#: The application's stylesheet, whatever its name carries after `app`.
_STYLESHEET = re.compile(r"/static/css/app[^/]*\.css")

#: The suite's own copy of DejaVu Sans and DejaVu Sans Mono, regular and bold: the four files
#: Debian's `fonts-dejavu-core` 2.37-6 installs on CI, byte for byte, and their licence.
FONTS = Path(__file__).resolve().parent / "fonts"

#: Where the live server answers for them, under the static prefix, so the content security
#: policy's `font-src 'self'` already allows them.
_FONT_PATH = "e2e-fonts/"

#: Family names no machine has installed, so a page can only ever draw in the files above:
#: a desktop with the whole DejaVu family would otherwise lend its real oblique to text that
#: CI, with none installed, slants by itself.
SANS = "Postulo E2E Sans"
MONO = "Postulo E2E Mono"

#: Each face as the system names it, then the suite's file. Where DejaVu is installed -- CI,
#: and any machine with `fonts-dejavu-core` -- the browser draws the installed font: Chromium
#: on Linux renders a web font differently from the same font installed, and the masthead
#: wrapped on CI under the text spacing override (run 723) where the installed font had always
#: fitted. The files are for a machine with no DejaVu at all.
_FACES = (
    (SANS, "normal", "DejaVu Sans", "DejaVuSans.ttf"),
    (SANS, "bold", "DejaVu Sans Bold", "DejaVuSans-Bold.ttf"),
    (MONO, "normal", "DejaVu Sans Mono", "DejaVuSansMono.ttf"),
    (MONO, "bold", "DejaVu Sans Mono Bold", "DejaVuSansMono-Bold.ttf"),
)


@functools.cache
def drawn_in_dejavu_already() -> bool:
    """Whether this machine's own sans-serif is DejaVu Sans, as on CI's Debian.

    There the suite leaves every page alone. The interface draws in its own Geist since
    #1194, and what its stack falls back to for the scripts Geist lacks (`ui-sans-serif,
    system-ui, ...`) resolves to the installed DejaVu Sans through fontconfig, and forcing the
    same font through `@font-face` -- even `local()` -- drew each item of the masthead a pixel
    or two wider on CI and put the search box on a second line under the text spacing
    override (runs 723 and 725; a probe branch drew it with the override and without). The
    override is for the machines whose system font is not DejaVu, to draw as near to CI as
    they can.
    """
    matcher = shutil.which("fc-match") if sys.platform.startswith("linux") else None
    if not matcher:
        return False
    found = subprocess.run(  # noqa: S603 - fontconfig, asked a fixed question
        [matcher, "-f", "%{family}", "system-ui"], capture_output=True, text=True, check=False
    ).stdout
    return found.split(",")[0].strip() == "DejaVu Sans"


def _font_rules(static_url: str) -> bytes:
    faces = "".join(
        f'\n@font-face {{ font-family: "{family}"; font-weight: {weight}; '
        f'src: local("{installed}"), url("{static_url}{_FONT_PATH}{name}") format("truetype"); }}'
        for family, weight, installed, name in _FACES
    )
    return (
        faces
        + f'\n*, ::before, ::after {{ font-family: "Geist", "{SANS}" !important; }}'
        + "\ncode, code *, kbd, samp, pre, pre *, .figures, .figures *"
        + f' {{ font-family: "Geist Mono", "{MONO}" !important; }}\n'
    ).encode()


@pytest.fixture(scope="session", autouse=True)
def _drawn_in_the_suites_own_font():
    """Every page of every test is drawn in DejaVu Sans, from the suite's own files (#717).

    The interface used the reader's own system font until #1194, so the suite measured
    whatever the machine it ran on draws in: Segoe UI on a Windows desktop, DejaVu Sans on
    CI, which is wider. A title squeezed to 41 pixels on the calendar (#316), a footer on
    three rows (#212) and boxes clipped under the text spacing override each passed on a
    desktop and failed on CI. The cure used to be a switch somebody had to remember, and
    that drew in Times on a machine without DejaVu installed; now the suite brings the font
    with it.

    The live server serves the application's own stylesheet with `@font-face` rules and two
    rules after it -- everything in the sans, `code` and figures in the mono -- and serves
    the font files themselves under the static prefix. Since #1194 the interface brings its
    own Geist, which every machine draws alike, so the rules keep it first and put the
    suite's DejaVu after it, for the scripts Geist lacks: the order CI's installed DejaVu
    takes behind it too. A stylesheet and fonts from the application's own address are what
    the content security policy allows, so the policy stays on; the rules reach a page whose
    scripts are off and a context a test opened for itself; and the
    browser is left alone. It is not done by intercepting requests in the browser, because
    that turns the browser's cache off, and the tests that press *Back* are about what the
    cache brings back.
    """
    if drawn_in_dejavu_already():
        yield
        return

    from django.conf import settings
    from django.contrib.staticfiles import handlers
    from django.http import HttpResponse

    rules = _font_rules(settings.STATIC_URL)
    files = {name: (FONTS / name).read_bytes() for _family, _weight, _installed, name in _FACES}
    served = handlers.serve

    def in_the_font(request, path, **kwargs):
        # A file path by now, with Windows' separators on Windows.
        asked = path.replace("\\", "/")
        if asked.startswith(_FONT_PATH) and asked[len(_FONT_PATH) :] in files:
            answer = HttpResponse(files[asked[len(_FONT_PATH) :]], content_type="font/ttf")
            answer["Cache-Control"] = "max-age=86400"
            return answer
        response = served(request, path, **kwargs)
        if response.status_code != 200 or not _STYLESHEET.search(request.path):
            return response
        body = b"".join(response.streaming_content) if response.streaming else response.content
        response.close()
        answer = HttpResponse(body + rules, content_type=response["Content-Type"])
        if "Last-Modified" in response:
            answer["Last-Modified"] = response["Last-Modified"]
        return answer

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handlers, "serve", in_the_font)
        yield


#: Whether this process has seen a page draw in the suite's font yet.
_FONT_SEEN = []


@pytest.fixture(autouse=True)
def _the_suites_font_is_the_one_drawn(_drawn_in_the_suites_own_font, browser, live_server):
    """The run stops at once, saying why, if a page cannot load the suite's font.

    Otherwise every layout test would measure the browser's fallback and fail, or pass, for
    a reason nobody would guess from the message. Asked by the first test of each process,
    in a context of its own, once that test's database is there to draw a page from.
    """
    if _FONT_SEEN or drawn_in_dejavu_already():
        return
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(f"{live_server.url}/accounts/login/")
        loaded = page.evaluate(
            """async () => {
                const faces = await Promise.all([
                    document.fonts.load('16px "Postulo E2E Sans"'),
                    document.fonts.load('bold 16px "Postulo E2E Sans"'),
                    document.fonts.load('16px "Postulo E2E Mono"'),
                    document.fonts.load('16px Geist'),
                    document.fonts.load('16px "Geist Mono"'),
                ]);
                return faces.every((found) => found.length > 0);
            }"""
        )
    finally:
        context.close()
    if loaded:
        _FONT_SEEN.append(True)
    else:
        pytest.exit(
            "the browser did not load the suite's own DejaVu Sans from tests/e2e/fonts or the "
            "interface's Geist from static/fonts; "
            "every layout test would measure a fallback font instead",
            returncode=3,
        )


@pytest.fixture(autouse=True)
def _no_content_security_policy_violations(page):
    """Every browser test runs under the content security policy, and fails on a violation.

    The policy used to be production's alone, so the whole suite -- axe included -- ran
    without it, and an inline script or a `style=` attribute passed CI and broke in
    production (#232). Chromium reports each refusal on the console, which is where this
    reads them, with where it came from: a `style=` in the markup carries the page's
    address, a script the page loaded carries the script's, and a script the suite
    evaluated -- axe, the reflow walk, anything `page.evaluate` ran -- carries none. Only
    the first two are the application's, and only they fail the test: the instruments
    set inline styles of their own, and what they do is not what a visitor's browser
    would refuse.

    A `<script>` or `<style>` element with content is refused whoever adds it, so the
    suite injects axe through the DevTools protocol and its text-spacing override
    through a constructed stylesheet.
    """
    refused: list[str] = []

    def note(message):
        if "Content Security Policy" not in message.text:
            return
        where = message.location or {}
        if not where.get("url"):
            return  # evaluated by the suite, not served by the application
        refused.append(
            f"{message.text} ({where['url']}:{where.get('lineNumber', '?')} "
            f"on {message.page.url if message.page else '?'})"
        )

    page.on("console", note)
    yield
    assert not refused, "the content security policy refused something:\n" + "\n".join(refused)


@pytest.fixture(autouse=True)
def _a_fresh_limiter():
    """Every browser test starts with the sign-in limiter empty.

    Each of these signs in, all of them from one address, and the limit that stops a
    stranger guessing passwords cannot tell a suite from an attacker -- correctly. So the
    suite got a `429` somewhere in the middle once it grew past the allowance, and *which*
    test got it depended on how many ran before it, which is the worst shape a failure can
    have.

    Cleared per test rather than switched off, so the limiter is the real one and
    `tests/security/test_rate_limits.py` goes on holding it to its numbers.
    """
    from django.core.cache import cache

    cache.clear()
    yield


@pytest.fixture
def applicant(db):
    """A person with a verified address and one CV, ready to sign in and send things."""
    from allauth.account.models import EmailAddress
    from django.contrib.auth import get_user_model

    from postulo.documents.models import CV

    user = get_user_model().objects.create_user(
        email=EMAIL, password=PASSWORD, first_name="Alex", last_name="Morgan"
    )
    EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
    CV.objects.create(owner=user, name="Main CV", headline="Django developer")
    return user
