# Static export of djangosnippets.org

Renders the site as a read-only copy which GitHub Pages can host.

## 1. Freeze and copy the data

The dump contains email addresses and password hashes. Never commit or upload it.

    heroku maintenance:on -a APP     # takes the site offline, so nothing changes any more
    heroku pg:backups:capture -a APP
    heroku pg:backups:download -a APP
    createdb djangosnippets_export
    pg_restore --no-owner --no-acl -d djangosnippets_export latest.dump

To rehearse, skip `maintenance:on`. Your local Postgres must be at least as new
as the one on Heroku.

## 2. Export

    uv sync
    (cd theme/static_src && npm ci && npm run build)
    DATABASE_URL=postgres://localhost/djangosnippets_export \
      uv run python manage.py export_static --settings=djangosnippets.settings.static_export
    python3 -m http.server -d dist 8000

The command exits with an error and a list if any page could not be rendered.

## 3. Publish

Create a new repository, copy `dist/` into it as `site/`, and add `pages.yml`
(next to this file) as `.github/workflows/pages.yml`. In the repository settings:

1. Pages > Source: "GitHub Actions".
2. Pages > Custom domain: `djangosnippets.org`. Verify the domain for the
   organisation first, then change the DNS records as GitHub's documentation says.
3. Turn on "Enforce HTTPS" once the certificate has been issued.

All links are relative to the root of the domain, so a
`https://ORG.github.io/REPO/` address will look broken until the custom domain is set.

Shut Heroku down only after checking the new site. Keep an encrypted backup.

## What changes

- No login, posting, comments, rating, bookmarks, flagging or `/api/`.
- Search runs in the browser (Pagefind) and covers snippet pages.
- Pages: `?page=2` becomes `page/2/`. Old `?page=` links show page 1.
- Sorting tabs exist only on "All snippets", as `/snippets/by/<tab>/`.
- Feeds move from `/feeds/.../` to `/feeds/....xml`.
- `raw/` and `download/` show the code as an HTML page; the buttons use `.txt` files.
- Snippets flagged as spam are left out. Snippets flagged only as "inappropriate"
  are still published, as on the live site, so review those first.
- To remove a snippet later, delete it from the database copy and export again,
  or delete its files (it stays in listings, feeds and search until a new export).
