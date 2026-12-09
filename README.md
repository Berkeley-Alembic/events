# events.berkeleyalembic.org

A small static site that lists The Berkeley Alembic's upcoming events in a form
search engines and AI agents can read. Each event gets its own page with
schema.org `Event` markup, plus an index page, `sitemap.xml`, `llms.txt` and
`events.json`.

The data comes from Momence. A GitHub Actions job rebuilds the whole site once a
day, so events that have ended drop off automatically. Tickets are always sold
on Momence; every page links there.

## How it works

1. `build.py` logs in to the Momence API, fetches sessions for the next 90 days,
   and drops drafts, cancelled sessions and anything that has already ended.
2. It writes the site to `_site/`, copying only whitelisted fields. Zoom links,
   stream URLs and meeting passwords that Momence returns are never written out.
3. `.github/workflows/build.yml` runs the build daily (and on demand) and
   publishes `_site/` to GitHub Pages.

If Momence can't be reached, or returns zero upcoming events, the job fails and
the previous version of the site stays live.

## One-time setup

1. **Secrets** (repository Settings → Secrets and variables → Actions →
   New repository secret). Enter them there only, never in code or chat:
   - `MOMENCE_CLIENT_ID` and `MOMENCE_CLIENT_SECRET`: from Momence →
     Apps & Integrations → Developer API (public API client)
   - `MOMENCE_USERNAME` and `MOMENCE_PASSWORD`: the Momence staff login the job
     uses
2. **Pages** (Settings → Pages): set Source to **GitHub Actions**. Set Custom
   domain to `events.berkeleyalembic.org`. Once the certificate is issued,
   tick **Enforce HTTPS**.
3. **Run it** (Actions → Build and publish events site → Run workflow).

DNS (already done): CNAME `events` → `berkeley-alembic.github.io`, plus the
`_github-pages-challenge-berkeley-alembic` TXT record, which must stay in place.

## Editing

- Address, time zone, how far ahead to list, and the Momence host slug used in
  ticket links are in `config.json`.
- Test locally without Momence: `python build.py --sample sample_sessions.json
  --now 2026-12-10T00:00:00Z`, then open `_site/index.html`.

## Notes

- Ticket links are built as
  `https://momence.com/Berkeley-Alembic/<Event-Name>/<session id>`, matching
  existing Momence URLs. The Momence API does not return a public link field.
- Prices aren't shown because the sessions API doesn't return them.
