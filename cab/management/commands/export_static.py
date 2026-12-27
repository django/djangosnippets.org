"""
Render djangosnippets.org as a read-only static site.

Run it against a *copy* of the production database. The command removes spam
inside a transaction which is always rolled back, so the database is not changed.
"""

import html
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, quote

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.flatpages.models import FlatPage
from django.contrib.sites.models import Site
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, override_settings
from django_comments.models import Comment
from taggit.models import Tag

from cab.main import SnippetList
from cab.models import Language, Snippet, SnippetFlag

MARKER = ".nojekyll"
PAGES_LIMIT = 1_000_000_000
OK = 200
SLUG = re.compile(r"^[-a-zA-Z0-9_]+$")
QUERY_LINK = re.compile(r'href="\?([^"]*)"')
FEED_LINK = re.compile(r'href="(/feeds/[^"]+?)/"')


class Command(BaseCommand):
    help = "Export the site as static files, for example for GitHub Pages."

    def add_arguments(self, parser):
        parser.add_argument("--output", default="dist", help="Output directory (default: dist)")
        parser.add_argument("--domain", default="djangosnippets.org", help="Used in feed URLs")
        parser.add_argument("--skip-search", action="store_true", help="Do not run Pagefind")

    def handle(self, *args, **options):
        if not getattr(settings, "STATIC_EXPORT", False):
            raise CommandError("Run with --settings=djangosnippets.settings.static_export")

        css = Path(settings.BASE_DIR) / "theme/static/css/dist/styles.css"
        if not css.exists():
            msg = "Build the CSS first: cd theme/static_src && npm ci && npm run build"
            raise CommandError(msg)

        self.output = Path(options["output"]).resolve()
        self.prepare_output()
        self.domain = options["domain"]
        self.client = Client(HTTP_HOST=self.domain)
        self.failures = []
        self.warnings = []
        self.count = 0

        with transaction.atomic():
            try:
                self.export()
            finally:
                transaction.set_rollback(True)
        Site.objects.clear_cache()

        self.collect_static()
        if not options["skip_search"]:
            self.build_search_index()

        size = sum(f.stat().st_size for f in self.output.rglob("*") if f.is_file())
        self.stdout.write(f"Wrote {self.count} files, {size / 1e6:.1f} MB, to {self.output}")
        if size > PAGES_LIMIT:
            self.stderr.write("This is over the 1 GB limit for a published GitHub Pages site.")
        for warning in self.warnings:
            self.stderr.write(warning)
        if self.failures:
            for failure in self.failures:
                self.stderr.write(failure)
            msg = f"{len(self.failures)} item(s) could not be exported, see above."
            raise CommandError(msg)

    # What to export

    def export(self):  # noqa: C901
        Site.objects.update_or_create(
            pk=settings.SITE_ID,
            defaults={"domain": self.domain, "name": self.domain},
        )
        Site.objects.clear_cache()

        spam = Snippet.objects.filter(flags__flag=SnippetFlag.FLAG_SPAM).distinct()
        spam_ids = list(spam.values_list("pk", flat=True))
        for snippet in Snippet.objects.filter(pk__in=spam_ids):
            snippet.delete()
        self.stdout.write(f"Leaving out {len(spam_ids)} snippet(s) flagged as spam")

        self.page("/")
        self.listing("/snippets/")
        for tab in SnippetList.sorting_tabs:
            self.listing("/snippets/", tab=tab)

        for snippet in Snippet.objects.select_related("language").iterator(chunk_size=500):
            self.snippet(snippet)

        self.listing("/languages/")
        self.listing("/popular/languages/")
        self.feed("/feeds/latest/")
        for language in Language.objects.all():
            self.listing(f"/languages/{language.slug}/")
            self.feed(f"/feeds/language/{language.slug}/")

        self.listing("/tags/")
        used = Tag.objects.filter(pk__in=[tag.pk for tag in Snippet.tags.most_common()])
        for tag in used:
            if not SLUG.match(tag.slug):
                # The live site cannot serve these either, so this is not a failure.
                self.warnings.append(f"Skipped tag {tag.name!r}: no valid URL for {tag.slug!r}")
                continue
            self.listing(f"/tags/{tag.slug}/")
            self.feed(f"/feeds/tag/{tag.slug}/")

        # Authors of snippets, plus commenters, because comments link to their page.
        self.listing("/users/")
        authors = set(User.objects.filter(snippet__isnull=False).values_list("username", flat=True))
        commenters = set(
            Comment.objects.filter(
                is_public=True,
                is_removed=False,
                user__isnull=False,
            ).values_list("user__username", flat=True),
        )
        for username in sorted(authors | commenters):
            if username in {".", ".."} or "/" in username:
                self.failures.append(f"User {username!r}: cannot be used as a directory name")
                continue
            self.listing(f"/users/{username}/")
            if username in authors:
                self.feed(f"/feeds/author/{username}/")

        flatpages = FlatPage.objects.filter(sites=settings.SITE_ID, registration_required=False)
        for flatpage in flatpages:
            self.page(flatpage.url)

        self.page("/search/", self.render("search/static.html", "/search/"))
        not_found = self.render("404.html", "/404.html")
        self.write("404.html", FEED_LINK.sub(r'href="\1.xml"', not_found))

    def snippet(self, snippet):
        base = f"snippets/{snippet.pk}"
        self.page(f"/{base}/")
        # Plain .txt files: user code must never be served as HTML or JavaScript.
        self.write(f"{base}/raw.txt", snippet.code)
        self.write(f"{base}/download.txt", snippet.code)
        # Keep the old URLs working, with the code escaped.
        escaped = (
            '<!DOCTYPE html>\n<meta charset="utf-8">\n'
            f"<title>Snippet {snippet.pk}</title>\n<pre>{html.escape(snippet.code)}</pre>\n"
        )
        self.write(f"{base}/raw/index.html", escaped)
        self.write(f"{base}/download/index.html", escaped)

    # Rendering

    def render(self, template, path):
        request = RequestFactory().get(path)
        request.user = AnonymousUser()
        return render_to_string(template, request=request)

    def fetch(self, path, params=None):
        try:
            response = self.client.get(quote(path), params or {}, secure=True)
        except Exception as e:  # noqa: BLE001  report everything at the end
            self.failures.append(f"{path} {params or ''}: {type(e).__name__}: {e}")
            return None
        if response.status_code != OK:
            self.failures.append(f"{path} {params or ''}: HTTP {response.status_code}")
            return None
        return response.content.decode()

    def page(self, path, content=None):
        content = self.fetch(path) if content is None else content
        if content is not None:
            self.write(f"{path.strip('/')}/index.html", FEED_LINK.sub(r'href="\1.xml"', content))

    def feed(self, path):
        content = self.fetch(path)
        if content is not None:
            # The feed's link to itself has moved too.
            content = content.replace(
                f'{quote(path)}" rel="self"',
                f'{quote(path)[:-1]}.xml" rel="self"',
            )
            self.write(f"{path.strip('/')}.xml", content)

    def listing(self, path, tab=None):
        """Turn ?page=N (and ?tab=X) into directories, which static hosts can serve."""

        def url(tab_name, number):
            result = path
            if tab_name:
                result += f"by/{tab_name}/"
            if number > 1:
                result += f"page/{number}/"
            return result

        number = last = 1
        while number <= last:
            params = {"page": number}
            if tab:
                params["tab"] = tab
            content = self.fetch(path, params)
            if content is None:
                return
            for query in QUERY_LINK.findall(content):
                linked = parse_qs(html.unescape(query)).get("page")
                if linked:
                    last = max(last, int(linked[0]))

            def rewrite(match, current=number):
                query = parse_qs(html.unescape(match[1]))
                target_tab = query.get("tab", [tab])[0]
                # A link to another tab starts at its first page.
                target = int(query.get("page", [1 if "tab" in query else current])[0])
                return f'href="{quote(url(target_tab, target))}"'

            self.page(url(tab, number), QUERY_LINK.sub(rewrite, content))
            number += 1

    # Files

    def prepare_output(self):
        if self.output.exists() and any(self.output.iterdir()):
            if not (self.output / MARKER).exists():
                msg = f"{self.output} is not empty and was not made by this command"
                raise CommandError(msg)
            shutil.rmtree(self.output)
        self.output.mkdir(parents=True, exist_ok=True)
        (self.output / MARKER).touch()

    def write(self, relative, content):
        target = (self.output / relative.lstrip("/")).resolve()
        if not target.is_relative_to(self.output):
            self.failures.append(f"{relative}: outside of the output directory")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.count += 1

    def collect_static(self):
        root = self.output / settings.STATIC_URL.strip("/")
        with override_settings(STATIC_ROOT=str(root)):
            call_command(
                "collectstatic",
                interactive=False,
                verbosity=0,
                ignore_patterns=["admin", "rest_framework", "django_extensions", "*.scss"],
            )

    def build_search_index(self):
        self.stdout.write("Building the search index with Pagefind")
        try:
            subprocess.run(
                ["npx", "--yes", "pagefind@1", "--site", str(self.output)],
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as e:
            msg = f"Pagefind failed: {e}"
            raise CommandError(msg) from e
