#!/usr/bin/env python3
"""Build a static, agent-readable events site from Momence sessions.

Usage:
  python build.py                     # fetch live data (needs MOMENCE_HOST_ID + MOMENCE_TOKEN)
  python build.py --sample sample.json  # build from a local JSON list of sessions

Output goes to ./_site. Every run rebuilds from scratch, so past events
disappear automatically.

Only whitelisted fields are ever written to pages. Zoom links, stream URLs
and passwords that Momence returns are never read into the output.
"""

import argparse
import base64
import datetime as dt
import html
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "_site"
API = "https://api.momence.com"


# ---------------------------------------------------------------- Momence API

USER_AGENT = ("Mozilla/5.0 (compatible; BerkeleyAlembicEventsSync/1.0; "
              "+https://events.berkeleyalembic.org)")


def _request(url, data=None, headers=None):
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        # Never print the URL: the legacy API carries the token in the query string.
        body = err.read(400).decode("utf-8", "replace").replace("\n", " ")
        host = urllib.parse.urlsplit(url).netloc
        sys.exit(f"Momence request to {host} failed: HTTP {err.code} {err.reason}. "
                 f"Response starts: {body!r}")


def get_token():
    env = os.environ
    missing = [k for k in ("MOMENCE_CLIENT_ID", "MOMENCE_CLIENT_SECRET",
                           "MOMENCE_USERNAME", "MOMENCE_PASSWORD") if not env.get(k)]
    if missing:
        sys.exit("Set MOMENCE_HOST_ID and MOMENCE_TOKEN (legacy API, recommended), "
                 f"or the v2 credentials. Missing: {', '.join(missing)}")
    basic = base64.b64encode(
        f"{env['MOMENCE_CLIENT_ID']}:{env['MOMENCE_CLIENT_SECRET']}".encode()).decode()
    body = urllib.parse.urlencode({
        "grant_type": "password",
        "username": env["MOMENCE_USERNAME"],
        "password": env["MOMENCE_PASSWORD"],
    }).encode()
    data = _request(f"{API}/api/v2/auth/token", data=body, headers={
        "Authorization": f"Basic {basic}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    })
    token = data.get("access_token") or data.get("accessToken")
    if not token:
        sys.exit("Momence login succeeded but returned no access token. "
                 f"Response keys: {sorted(data)}")
    return token


LEGACY_API = "https://momence.com/_api/primary/api/v1"


def fetch_legacy_events():
    """Momence legacy plugin API: public schedule only, no staff login."""
    qs = urllib.parse.urlencode({"hostId": os.environ["MOMENCE_HOST_ID"],
                                 "token": os.environ["MOMENCE_TOKEN"]})
    data = _request(f"{LEGACY_API}/Events?{qs}", headers={"Accept": "application/json"})
    if not isinstance(data, list):
        sys.exit(f"Unexpected Momence response (expected a list); keys: "
                 f"{sorted(data) if isinstance(data, dict) else type(data).__name__}")
    return [normalize_legacy(e) for e in data]


def normalize_legacy(e):
    """Map a legacy-API event onto the field names the rest of this script uses."""
    capacity, remaining = e.get("capacity"), e.get("spotsRemaining")
    booked = (capacity - remaining) if isinstance(capacity, int) and isinstance(remaining, int) else None
    teacher = e.get("teacher")
    location = None if e.get("isLocationPrivate") else e.get("location")
    tags = []
    raw_tags = e.get("tags") or []
    for t in raw_tags if isinstance(raw_tags, list) else [raw_tags]:
        name = t.get("name") if isinstance(t, dict) else t
        if name:
            tags.append({"name": str(name)})
    return {
        "id": e.get("id"),
        "name": e.get("title"),
        "description": e.get("description"),
        "startsAt": e.get("dateTime"),
        "durationInMinutes": e.get("duration"),
        "capacity": capacity,
        "bookingCount": booked,
        "teacher": {"firstName": teacher} if isinstance(teacher, str) and teacher else None,
        "isInPerson": not e.get("online", False),
        "inPersonLocation": {"name": location} if location else None,
        "bannerImageUrl": e.get("image1"),
        "isDraft": e.get("published") is False,
        "isCancelled": bool(e.get("isCancelled") or e.get("isDeleted")),
        "link": e.get("link"),
        "tags": tags,
    }


def fetch_sessions(now_utc, days_ahead):
    if os.environ.get("MOMENCE_HOST_ID") and os.environ.get("MOMENCE_TOKEN"):
        return fetch_legacy_events()
    token = get_token()
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    start_before = now_utc + dt.timedelta(days=days_ahead)
    sessions, page = [], 0
    while True:
        params = urllib.parse.urlencode({
            "page": page,
            "pageSize": 200,
            "sortBy": "startsAt",
            "sortOrder": "ASC",
            "includeCancelled": "false",
            "endAfter": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "startBefore": start_before.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        data = _request(f"{API}/api/v2/host/sessions?{params}", headers=headers)
        batch = data.get("payload") or []
        sessions.extend(batch)
        total = (data.get("pagination") or {}).get("totalCount")
        if not batch or (total is not None and len(sessions) >= total) or len(batch) < 200:
            break
        page += 1
    return sessions


# ------------------------------------------------------------------ cleaning

class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}

    SKIP = {"script", "style", "iframe", "noscript"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip_depth += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("• ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip_depth:
            self.skip_depth -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)


def html_to_paragraphs(raw):
    """Turn Momence's description (possibly HTML) into plain paragraphs."""
    if not raw:
        return []
    p = _TextExtractor()
    p.feed(raw)
    text = html.unescape("".join(p.parts))
    text = re.sub(r"[ \t ]+", " ", text)
    paras = [re.sub(r"\s*\n\s*", "\n", blk).strip() for blk in re.split(r"\n\s*\n+", text)]
    return [x for x in paras if x]


def slugify(name):
    s = re.sub(r"[^A-Za-z0-9]+", "-", name or "").strip("-").lower()
    return s[:80] or "event"


def parse_time(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def teacher_name(t):
    if not t:
        return None
    name = " ".join(x for x in (t.get("firstName"), t.get("lastName")) if x).strip()
    return name or None


def clean_session(s, cfg, now_utc):
    """Return a safe, whitelisted event dict, or None if it should not be published."""
    if s.get("isDraft") or s.get("isCancelled"):
        return None
    if not s.get("id") or not s.get("name") or not s.get("startsAt"):
        return None
    starts = parse_time(s["startsAt"])
    ends = parse_time(s["endsAt"]) if s.get("endsAt") else starts + dt.timedelta(
        minutes=s.get("durationInMinutes") or 60)
    if ends <= now_utc or starts > now_utc + dt.timedelta(days=cfg["days_ahead"]):
        return None

    tz = ZoneInfo(cfg["timezone"])
    name = s["name"].strip()
    link = s.get("link")
    if isinstance(link, str) and link.startswith("https://"):
        momence_url = link
    else:
        momence_url = f"https://momence.com/s/{s['id']}"

    teachers = [teacher_name(s.get("teacher"))]
    teachers += [teacher_name(t) for t in (s.get("additionalTeachers") or [])]
    hidden = {x.lower() for x in cfg.get("hidden_teachers", [])}
    teachers = [t.strip() for t in dict.fromkeys(teachers) if t and t.strip().lower() not in hidden]

    capacity = s.get("capacity")
    booked = s.get("bookingCount")
    sold_out = bool(capacity) and booked is not None and booked >= capacity

    room = ((s.get("inPersonLocation") or {}).get("name") or "").strip() or None
    if room and room.lower() in {x.lower() for x in cfg.get("non_room_locations", [])}:
        room = None
    tags = [t.get("name") for t in (s.get("tags") or []) if isinstance(t, dict) and t.get("name")]

    return {
        "id": s["id"],
        "name": name,
        "slug": f"{s['id']}-{slugify(name)}",
        "paragraphs": html_to_paragraphs(s.get("description")),
        "starts": starts.astimezone(tz),
        "ends": ends.astimezone(tz),
        "in_person": bool(s.get("isInPerson", True)),
        "room": room,
        "teachers": teachers,
        "image": s.get("bannerImageUrl") or None,
        "momence_url": momence_url,
        "sold_out": sold_out,
        "tags": clean_tags(tags, teachers, cfg),
    }


def clean_tags(tags, teachers, cfg):
    """Keep real categories: drop internal labels and tags that are a teacher's name."""
    aliases = {k.lower(): v for k, v in cfg.get("tag_aliases", {}).items()}
    excluded = {slugify(x) for x in cfg.get("excluded_tags", [])}
    excluded |= {slugify(t) for t in teachers}
    out = []
    for t in tags:
        t = (t or "").strip()
        t = aliases.get(t.lower(), t)
        if not t or slugify(t) in excluded:
            continue
        if t == t.lower():
            t = t[:1].upper() + t[1:]
        out.append(t)
    return list(dict.fromkeys(out))


def is_group(name, cfg):
    groups = {x.lower() for x in cfg.get("group_teachers", [])}
    return name.lower() in groups or " & " in name or " and " in name


# --------------------------------------------------------------- rendering

CSS = """
:root{--ink:#1d1b26;--muted:#5d5a6b;--line:#e4e1ea;--accent:#5b3f8c;--bg:#fbfaf7}
*{box-sizing:border-box}body{margin:0;font:17px/1.6 Georgia,'Iowan Old Style',serif;color:var(--ink);background:var(--bg)}
a{color:var(--accent)}main{max-width:760px;margin:0 auto;padding:32px 20px 64px}
header.site{border-bottom:1px solid var(--line);padding:16px 20px}header.site a{text-decoration:none;color:var(--ink);font-weight:bold}
h1{font-size:2rem;line-height:1.2;margin:.2em 0 .4em}h2{font-size:1.15rem;margin:2em 0 .5em;color:var(--muted);font-weight:normal;text-transform:uppercase;letter-spacing:.06em}
.meta{color:var(--muted);margin:0 0 1em}.meta dt{font-weight:bold;color:var(--ink);display:inline}.meta dd{display:inline;margin:0 0 0 .3em}.meta div{margin:.15em 0}
img.banner{width:100%;height:auto;border-radius:6px;margin:8px 0 16px}
.book{display:inline-block;background:var(--accent);color:#fff;padding:10px 20px;border-radius:6px;text-decoration:none;font-family:system-ui,sans-serif;margin:8px 0 24px}
.soldout{font-family:system-ui,sans-serif;color:#a33;font-weight:bold}
ul.list{list-style:none;padding:0;margin:0}ul.list li{padding:10px 0;border-bottom:1px solid var(--line)}
ul.list .when{display:block;color:var(--muted);font-size:.9rem;font-family:system-ui,sans-serif}
footer{color:var(--muted);font-size:.85rem;border-top:1px solid var(--line);margin-top:48px;padding-top:16px}
"""


def fmt_day(d):
    return d.strftime("%A, %B ") + str(d.day) + d.strftime(", %Y")


def fmt_time(d):
    return d.strftime("%I:%M %p").lstrip("0")


def jsonld_for(ev, cfg):
    addr = dict(cfg["address"], **{"@type": "PostalAddress"})
    place = {"@type": "Place", "name": cfg["org_name"], "address": addr}
    if ev["in_person"]:
        location, mode = place, "https://schema.org/OfflineEventAttendanceMode"
    else:
        location = {"@type": "VirtualLocation", "url": ev["momence_url"]}
        mode = "https://schema.org/OnlineEventAttendanceMode"
    data = {
        "@context": "https://schema.org",
        "@type": "Event",
        "name": ev["name"],
        "startDate": ev["starts"].isoformat(),
        "endDate": ev["ends"].isoformat(),
        "eventStatus": "https://schema.org/EventScheduled",
        "eventAttendanceMode": mode,
        "location": location,
        "url": f"{cfg['site_url']}/e/{ev['slug']}/",
        "organizer": {"@type": "Organization", "name": cfg["org_name"],
                      "url": cfg["main_site_url"]},
        "offers": {
            "@type": "Offer",
            "url": ev["momence_url"],
            "availability": "https://schema.org/SoldOut" if ev["sold_out"]
            else "https://schema.org/InStock",
        },
    }
    if ev["paragraphs"]:
        data["description"] = "\n\n".join(ev["paragraphs"])[:5000]
    if ev["image"]:
        data["image"] = [ev["image"]]
    if ev["teachers"]:
        data["performer"] = [{"@type": "PerformingGroup" if is_group(t, cfg) else "Person",
                              "name": t} for t in ev["teachers"]]
    return json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")


def page(title, description, canonical, body, cfg, jsonld=None, image=None):
    e = html.escape
    head_extra = ""
    if image:
        head_extra += f'<meta property="og:image" content="{e(image)}">\n'
    if jsonld:
        head_extra += f'<script type="application/ld+json">\n{jsonld}\n</script>\n'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(description)}">
<link rel="canonical" href="{e(canonical)}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(description)}">
<meta property="og:url" content="{e(canonical)}">
<meta property="og:type" content="website">
{head_extra}<style>{CSS}</style>
</head>
<body>
<header class="site"><a href="{e(cfg['site_url'])}/">{e(cfg['org_name'])} · Events</a></header>
<main>
{body}
<footer>
<p>{e(cfg['org_name'])} · {e(cfg['address']['streetAddress'])}, {e(cfg['address']['addressLocality'])}, {e(cfg['address']['addressRegion'])} {e(cfg['address']['postalCode'])} ·
<a href="{e(cfg['main_site_url'])}">{e(cfg['main_site_url'].replace('https://', ''))}</a></p>
<p>Tickets and registration are handled on Momence. This page is updated automatically every day.</p>
</footer>
</main>
</body>
</html>
"""


def short_desc(ev, cfg):
    when = f"{fmt_day(ev['starts'])}, {fmt_time(ev['starts'])}"
    first = ev["paragraphs"][0] if ev["paragraphs"] else ""
    text = f"{when} at {cfg['org_name']}, Berkeley. {first}"
    return (text[:157] + "…") if len(text) > 158 else text


def render_event(ev, cfg):
    e = html.escape
    rows = [("When", f"{fmt_day(ev['starts'])}, {fmt_time(ev['starts'])}–{fmt_time(ev['ends'])} (Pacific)")]
    if ev["in_person"]:
        where = cfg["org_name"] + (f", {ev['room']}" if ev["room"] else "")
        where += f" · {cfg['address']['streetAddress']}, {cfg['address']['addressLocality']}"
    else:
        where = "Online (link sent after registration)"
    rows.append(("Where", where))
    if ev["teachers"]:
        rows.append(("With", ", ".join(ev["teachers"])))
    meta = "\n".join(f"<div><dt>{e(k)}:</dt><dd>{e(v)}</dd></div>" for k, v in rows)
    img = f'<img class="banner" src="{e(ev["image"])}" alt="">' if ev["image"] else ""
    paras = "\n".join("<p>" + e(p).replace("\n", "<br>") + "</p>" for p in ev["paragraphs"])
    cta = ('<p class="soldout">This event is currently full.</p>'
           f'<a class="book" href="{e(ev["momence_url"])}">Check waitlist on Momence</a>'
           if ev["sold_out"] else
           f'<a class="book" href="{e(ev["momence_url"])}">Tickets &amp; registration on Momence</a>')
    body = f"""<article>
<h1>{e(ev['name'])}</h1>
<dl class="meta">
{meta}
</dl>
{img}
{cta}
{paras}
</article>
<p><a href="{e(cfg['site_url'])}/">← All upcoming events</a></p>"""
    canonical = f"{cfg['site_url']}/e/{ev['slug']}/"
    title = f"{ev['name']} · {fmt_day(ev['starts'])} · {cfg['org_name']}"
    return page(title, short_desc(ev, cfg), canonical, body, cfg,
                jsonld=jsonld_for(ev, cfg), image=ev["image"])


def group_events(events, field):
    """Map slug -> (display name, [events]) for teachers or tags."""
    groups = {}
    for ev in events:
        for name in ev[field]:
            slug = slugify(name)
            if slug == "event":
                continue
            groups.setdefault(slug, (name, []))[1].append(ev)
    return dict(sorted(groups.items(), key=lambda kv: kv[1][0].lower()))


def render_event_list(events):
    e = html.escape
    parts, current_day = [], None
    for ev in events:
        day = fmt_day(ev["starts"])
        if day != current_day:
            if current_day is not None:
                parts.append("</ul>")
            parts.append(f"<h2>{e(day)}</h2>\n<ul class=\"list\">")
            current_day = day
        extra = f" · {e(', '.join(ev['teachers']))}" if ev["teachers"] else ""
        full = " · <span class=\"soldout\">Full</span>" if ev["sold_out"] else ""
        parts.append(
            f'<li><a href="/e/{e(ev["slug"])}/">{e(ev["name"])}</a>'
            f'<span class="when">{e(fmt_time(ev["starts"]))}–{e(fmt_time(ev["ends"]))}'
            f'{" · " + e(ev["room"]) if ev["room"] and ev["in_person"] else ""}'
            f'{"" if ev["in_person"] else " · Online"}{extra}{full}</span></li>')
    if current_day is not None:
        parts.append("</ul>")
    return "\n".join(parts)


def itemlist_jsonld(events, cfg):
    data = {"@context": "https://schema.org", "@type": "ItemList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1,
                                 "url": f"{cfg['site_url']}/e/{ev['slug']}/"}
                                for i, ev in enumerate(events)]}
    return json.dumps(data, ensure_ascii=False, indent=2).replace("</", "<\\/")


def render_group(kind, name, slug, events, cfg, now_local):
    e = html.escape
    if kind == "t":
        h1 = f"Upcoming events with {name} at {cfg['org_name']}"
        title = f"{name} · upcoming events · {cfg['org_name']}, Berkeley"
        desc = (f"{name} is leading {len(events)} upcoming event"
                f"{'s' if len(events) != 1 else ''} at {cfg['org_name']} in Berkeley, CA. "
                "Dates, times and registration links.")
    else:
        h1 = f"Upcoming {name} events at {cfg['org_name']}"
        title = f"{name} in Berkeley · upcoming events · {cfg['org_name']}"
        desc = (f"{len(events)} upcoming {name} event{'s' if len(events) != 1 else ''} "
                f"at {cfg['org_name']} in Berkeley, CA. Dates, times and registration links.")
    body = (f"<h1>{e(h1)}</h1>\n<p>{e(desc)} Updated {e(fmt_day(now_local))}.</p>\n"
            + render_event_list(events)
            + f'\n<p><a href="{e(cfg["site_url"])}/">← All upcoming events</a></p>')
    return page(title, desc, f"{cfg['site_url']}/{kind}/{slug}/", body, cfg,
                jsonld=itemlist_jsonld(events, cfg))


def render_browse(teachers, tags):
    e = html.escape
    out = []
    for heading, kind, groups in (("Browse by teacher or group", "t", teachers),
                                  ("Browse by category", "c", tags)):
        if groups:
            links = " · ".join(f'<a href="/{kind}/{e(s)}/">{e(n)}</a> ({len(evs)})'
                               for s, (n, evs) in groups.items())
            out.append(f"<h2>{heading}</h2>\n<p>{links}</p>")
    return "\n".join(out)


def render_index(events, cfg, now_local, teachers=None, tags=None):
    e = html.escape
    parts = [f"<h1>Upcoming events at {e(cfg['org_name'])}</h1>",
             f"<p>{e(cfg['org_description'])} Updated {e(fmt_day(now_local))}.</p>"]
    if not events:
        parts.append("<p>No upcoming events are listed right now.</p>")
    parts.append(render_event_list(events))
    parts.append(render_browse(teachers or {}, tags or {}))
    return page(f"Upcoming events · {cfg['org_name']}, Berkeley",
                f"Upcoming meditation, movement, music, talks and workshops at {cfg['org_name']} in Berkeley, CA.",
                f"{cfg['site_url']}/", "\n".join(parts), cfg)


def render_llms(events, cfg, now_local, teachers=None, tags=None):
    lines = [f"# {cfg['org_name']} — upcoming events", "",
             f"> {cfg['org_description']} Address: {cfg['address']['streetAddress']}, "
             f"{cfg['address']['addressLocality']}, {cfg['address']['addressRegion']} "
             f"{cfg['address']['postalCode']}. Main site: {cfg['main_site_url']}. "
             f"Tickets are sold on Momence. List regenerated {now_local.date().isoformat()}; "
             f"machine-readable copy at {cfg['site_url']}/events.json.", "", "## Events", ""]
    for ev in events:
        bits = [f"{fmt_day(ev['starts'])} {fmt_time(ev['starts'])}–{fmt_time(ev['ends'])} Pacific"]
        if ev["teachers"]:
            bits.append("with " + ", ".join(ev["teachers"]))
        bits.append(ev["room"] or "" if ev["in_person"] else "online")
        if ev["sold_out"]:
            bits.append("FULL")
        lines.append(f"- [{ev['name']}]({cfg['site_url']}/e/{ev['slug']}/): "
                     + "; ".join(b for b in bits if b))
    for heading, kind, groups in (("Teachers and groups", "t", teachers or {}),
                                  ("Categories", "c", tags or {})):
        if groups:
            lines += ["", f"## {heading}", ""]
            lines += [f"- [{n}]({cfg['site_url']}/{kind}/{s}/): {len(evs)} upcoming"
                      for s, (n, evs) in groups.items()]
    return "\n".join(lines) + "\n"


def events_json(events, cfg, now_utc):
    return json.dumps({
        "generated": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "organizer": cfg["org_name"],
        "events": [{
            "name": ev["name"],
            "start": ev["starts"].isoformat(),
            "end": ev["ends"].isoformat(),
            "room": ev["room"] if ev["in_person"] else None,
            "online": not ev["in_person"],
            "teachers": ev["teachers"],
            "categories": ev["tags"],
            "description": "\n\n".join(ev["paragraphs"]),
            "image": ev["image"],
            "page": f"{cfg['site_url']}/e/{ev['slug']}/",
            "tickets": ev["momence_url"],
            "full": ev["sold_out"],
        } for ev in events],
    }, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------- main

def build(raw_sessions, cfg, now_utc):
    events = [c for c in (clean_session(s, cfg, now_utc) for s in raw_sessions) if c]
    events.sort(key=lambda ev: (ev["starts"], ev["name"]))
    now_local = now_utc.astimezone(ZoneInfo(cfg["timezone"]))

    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "e").mkdir(parents=True)

    for ev in events:
        d = OUT / "e" / ev["slug"]
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(render_event(ev, cfg), encoding="utf-8")

    # Teacher and category pages exist only while they have upcoming events;
    # the whole site is rebuilt from scratch each run, so stale ones vanish.
    teachers = group_events(events, "teachers")
    tags = group_events(events, "tags")
    group_urls = []
    for kind, groups in (("t", teachers), ("c", tags)):
        for slug, (name, evs) in groups.items():
            d = OUT / kind / slug
            d.mkdir(parents=True, exist_ok=True)
            (d / "index.html").write_text(
                render_group(kind, name, slug, evs, cfg, now_local), encoding="utf-8")
            group_urls.append(f"{cfg['site_url']}/{kind}/{slug}/")

    (OUT / "index.html").write_text(render_index(events, cfg, now_local, teachers, tags),
                                    encoding="utf-8")
    (OUT / "llms.txt").write_text(render_llms(events, cfg, now_local, teachers, tags),
                                  encoding="utf-8")
    (OUT / "events.json").write_text(events_json(events, cfg, now_utc), encoding="utf-8")
    (OUT / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {cfg['site_url']}/sitemap.xml\n", encoding="utf-8")
    today = now_local.date().isoformat()
    urls = ([f"{cfg['site_url']}/"] + group_urls
            + [f"{cfg['site_url']}/e/{ev['slug']}/" for ev in events])
    (OUT / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"<url><loc>{html.escape(u)}</loc><lastmod>{today}</lastmod></url>\n" for u in urls)
        + "</urlset>\n", encoding="utf-8")
    (OUT / "404.html").write_text(page(
        f"Event not found · {cfg['org_name']}",
        "This event has ended or is no longer listed.",
        f"{cfg['site_url']}/",
        f"<h1>This event has ended or is no longer listed</h1>"
        f"<p><a href=\"{html.escape(cfg['site_url'])}/\">See upcoming events</a></p>", cfg),
        encoding="utf-8")
    (OUT / "CNAME").write_text(cfg["site_url"].replace("https://", "") + "\n", encoding="utf-8")
    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    return events


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", help="build from a local JSON file of Momence sessions")
    ap.add_argument("--now", help="override current time (ISO 8601, for testing)")
    ap.add_argument("--allow-empty", action="store_true",
                    help="publish even if no events are found")
    args = ap.parse_args()

    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    now_utc = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)

    if args.sample:
        raw = json.loads(Path(args.sample).read_text(encoding="utf-8"))
        raw = raw.get("payload", raw) if isinstance(raw, dict) else raw
        raw = [normalize_legacy(e) if "dateTime" in e else e for e in raw]
    else:
        raw = fetch_sessions(now_utc, cfg["days_ahead"])

    events = build(raw, cfg, now_utc)
    print(f"Fetched {len(raw)} sessions; published {len(events)} upcoming events to {OUT}")
    if not events and not args.allow_empty:
        # Fail so the previous deployment stays live instead of an empty site.
        sys.exit("No upcoming events found; refusing to publish an empty site.")


if __name__ == "__main__":
    main()
