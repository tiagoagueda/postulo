"""The search page: one box, results grouped by kind."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from . import search as searching


@login_required
def search_page(request: HttpRequest):
    # This page reads `q` and nothing else, and its address says so. With scripts off, the
    # masthead's *Search everything* on a table page is a second submit button on the form
    # that narrows the table (#313), and that form carries the table's filters and its sort
    # so that Enter keeps them -- so they arrive here too, where they mean nothing:
    # `/search/?q=unit&location=ohio&sort=-name`. The answer was right and the address was
    # not, and an address is what gets bookmarked and sent to somebody. A redirect rather
    # than a script taking the fields out, because without a script is exactly when it
    # happens; to the words alone, or to the bare page where there were none.
    query = searching.clean_query(request.GET.get("q", ""))
    if any(name != "q" for name in request.GET):
        return redirect(f"{request.path}?{urlencode({'q': query})}" if query else request.path)
    groups = searching.search(request.user, query)
    return render(
        request,
        "core/search.html",
        {
            "query": query,
            "groups": groups,
            "too_short": 0 < len(query) < searching.MIN_QUERY_LENGTH,
            "total": sum(group.total for group in groups),
        },
    )


#: How many hits of each kind the command bar shows: a glance, not the page.
JUMP_LIMIT = 3


@login_required
@require_GET
def jump_results(request: HttpRequest):
    """The command bar's records for what is typed so far (#1199): the search, a few of each.

    The same search as the page, through the same owner-scoped functions, capped lower. The
    answer is the listbox's rows and nothing else, for the script to put in the dialog; asked
    for as a page, it is the search page, which is what the address means.
    """
    query = searching.clean_query(request.GET.get("q", ""))
    if not getattr(request, "htmx", False):
        return redirect(
            f"{reverse('core:search')}?{urlencode({'q': query})}" if query else "core:search"
        )
    if len(query) < searching.MIN_QUERY_LENGTH:
        # Too short to be a question; the pages and actions are all the bar shows.
        query = ""
    groups = searching.search(request.user, query, limit=JUMP_LIMIT)
    return render(
        request,
        "core/partials/jump_results.html",
        {
            "query": query,
            "groups": groups,
            "total": sum(group.total for group in groups),
            "all_url": f"{reverse('core:search')}?{urlencode({'q': query})}",
        },
    )


@login_required
@require_GET
def command_bar(request: HttpRequest):
    """The command bar's dialog, for the script to put in the page the first time it opens (#1199).

    Its pages and actions are the person's own: what they may do, in their language. Asked for
    as a page, it is the search page, which is where the bar's button goes without a script.
    """
    if not getattr(request, "htmx", False):
        return redirect("core:search")
    return render(request, "core/partials/command_bar.html")
