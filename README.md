# events.berkeleyalembic.org

A small static site that lists The Berkeley Alembic's upcoming events in a form
search engines and AI agents can read. Each event gets its own page with
schema.org `Event` markup, plus an index page, `sitemap.xml`, `llms.txt` and
`events.json`.

The data comes from Momence. A GitHub Actions job rebuilds the whole site once a
day, so events that have ended drop off automatically. Tickets are always sold
on Momence; every page links there.

## How it works

1. `build.py` reads the public schedule from Momence's legacy API (host ID +
   token, no staff login), keeps the next 90 days, and drops unpublished,
   cancelled and deleted sessions and anything that has already ended.
2. It writes the site to `_site/`, copying only whitelisted fields. Zoom links,
   stream URLs and meeting passwords that Momence returns are never written out.
3. `.github/workflows/build.yml` runs the build daily (and on demand) and
   publishes `_site/` to GitHub Pages.

If Momence can't be reached, or returns zero upcoming events, the job fails and
the previous version of the site stays live.

## One-time setup

1. **Secrets** (repository Settings → Secrets and variables → Actions →
   New repository secret). Enter them there only, never in code or chat:
   - `MOMENCE_HOST_ID`: the host ID shown on Momence's Developer API page
   - `MOMENCE_TOKEN`: the token shown on the same page

   No Momence staff login is needed. (The script also supports Momence's v2
   API with `MOMENCE_CLIENT_ID`, `MOMENCE_CLIENT_SECRET`, `MOMENCE_USERNAME`
   and `MOMENCE_PASSWORD`, but that needs a stored staff password.)
2. **Pages** (Settings → Pages): set Source to **GitHub Actions**. Set Custom
   domain to `events.berkeleyalembic.org`. Once the certificate is issued,
   tick **Enforce HTTPS**.
3. **Run it** (Actions → Build and publish events site → Run workflow).

DNS (already done): CNAME `events` → `berkeley-alembic.github.io`, plus the
`_github-pages-challenge-berkeley-alembic` TXT record, which must stay in place.

## Editing

- Address, time zone and how far ahead to list are in `config.json`.
- Test locally without Momence: `python build.py --sample sample_legacy.json
  --now 2026-12-10T00:00:00Z`, then open `_site/index.html`.

## Notes

- Ticket links use the event's `link` from Momence, falling back to
  `https://momence.com/s/<id>`.
- The legacy API's field names come from other public projects that use it,
  not from Momence documentation. If a build fails with "Unexpected Momence
  response", check the Actions log.
