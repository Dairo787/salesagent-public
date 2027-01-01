# Website Sales Agent

Finds appointment-based businesses (nail, hair, lash/brow, barber, beauty), checks
whether they lack a good website, and scores them as leads. Later phases generate
website demos, prepare Instagram messages and watch replies.

Full plan: [docs/ARCHITECTURE_PLAN.md](docs/ARCHITECTURE_PLAN.md).
**Phase 1 (this code):** discovery → Instagram enrichment → qualification score.

## Run locally

```bash
uv sync
uv run salesagent db-upgrade
uv run salesagent discover --category nails --city Copenhagen --source osm
uv run salesagent leads --status all
```

Other commands: `add @username`, `import-csv file.csv`, `enrich`, `qualify`,
`run --category … --city …`, `show <id>`, `dnc <id>`, `stats`. Use `--help` on any of them.

Secrets go in `.env` (copy `.env.example`). Without keys, OpenStreetMap discovery
still works; Google Places and Instagram steps are skipped with a message.

## Configuration (no code changes needed)

| File | What it controls |
|---|---|
| `config/settings.yaml` | categories, search words, cities, daily schedule |
| `config/scoring.yaml` | lead score weights and limits |
| `config/phrases.yaml` | "DM to book" phrases per language |
| `config/domains.yaml` | which links count as social, link-in-bio, booking platform, free builder |

## Accounts needed (one-time)

| Service | Used for | Cost |
|---|---|---|
| Meta developer app + Instagram professional account linked to a Facebook Page | Business Discovery (Instagram data) | Free |
| Google Cloud project with Places API (New) | Map leads with website/phone/hours | Free up to the monthly allowance; hard cap in `.env` |
| Neon | Production Postgres database | Free tier |
| GitHub (private repo) | Daily automatic runs (`.github/workflows/pipeline.yml`) | Free tier |

GitHub secrets for the daily run: `DATABASE_URL` (Neon's connection string as-is,
`postgresql://user:pass@host/db?sslmode=require`), `GOOGLE_PLACES_API_KEY`,
`META_ACCESS_TOKEN`, `META_IG_USER_ID`.

## How duplicates are prevented

Every business has identities (Google place id, OSM id, Instagram username, phone
number, website domain), each unique in the database. A new result that shares any
identity, or has a very similar name in the same city within 250 m, is merged into the
existing record. Every fact keeps its source.

## Site engine (Phase 2)

One engine turns a business profile into a finished one-page site. Nothing is written by hand per business.

```bash
uv run salesagent site-build
```

That builds the five fictional sample businesses into `out/sites/<name>/index.html`. Pass your own profile files to build those instead, and `--mode live` to drop the demo ribbon.

- `salesagent/sitegen/spec.py`: the data shapes. `Profile` is what we know about a business; `SiteSpec` is the profile plus every design decision.
- `salesagent/sitegen/compose.py`: picks palette, typography, shapes, section order and layouts. Same business, same result every time.
- `salesagent/sitegen/render.py`: turns a `SiteSpec` into one HTML file.
- `design-system/`: everything visual, as data and templates.
  - `themes/atelier.json`: palettes, type pairings, shapes and how often each is picked.
  - `themes/barber.json` and `themes/barber.css`: the black barbershop look. An industry file picks a theme with `"theme"`; the default is `atelier`.
  - `industries/*.json`: per-industry preferences and words ("Treatments", "Cuts & shaves").
  - `i18n/*.json`: interface text per language (English and Danish so far).
  - `sections/`: one template and one stylesheet per section.
  - `samples/`: fictional businesses used to judge the design. Real content never goes in templates.

Rules the engine keeps:

- A section appears only if the business has the content for it. Prices, reviews, hours and addresses are never made up.
- A photo is used only where it fits: the hero needs a large, good photo, and with no usable photos the page leads with type.
- Booking is a request form (service, date, time, name, phone). In a demo it sends nothing; a live site needs `booking_endpoint`, and the service behind it is not built yet.
- Demo pages carry a fixed "concept preview, not the official website" ribbon and are hidden from search engines.

## Demo sites for real leads (Phase 3)

```bash
uv sync --extra ocr                       # once: free local text detection (about 270 MB)
uv run salesagent site-leads              # the 5 best qualified leads without a site
uv run salesagent site-leads mia.nails    # specific Instagram handles
```

Everything runs in plain Python and costs nothing:

- Photos: downloaded from Instagram, measured (size, sharpness, light), duplicates dropped. Free local OCR
  (RapidOCR) leaves out flyers, price lists and post graphics: anything where text covers 2% or more of the photo.
- Industry: counted from words and hashtags in the bio and captions. A studio doing several things (hair, makeup,
  lashes) is called a beauty salon.
- Services: the list lines in the bio.
- Texts: sentences from `design-system/copy/<lang>.json`, filled only with facts (name, city, services, Google
  rating of 4.5+ from 10+ reviews), plus the studio's own describing line from its bio.

Each build is stored as a new version in the `sites` table and the lead moves to `site_built`. Check every demo
before sending it: the hero photo is the sharpest one, not always the best one.

Paid option, off unless you pass `--ai`: one Claude call per lead writes the texts and judges photos; its output is
checked by the same rules (named services only, every number from the business's own text, no "best"/"award" claims).

Settings in `.env`:

- `ANTHROPIC_API_KEY`: only for `--ai` (about $0.10 per site with Claude Opus 5.5). `AI_MONTHLY_CAP` (default 300) stops it there.
- `SITE_BASE_URL`: the public address demos are published at. Link previews (the picture and title Instagram shows under a link) only work with it. Demo addresses are readable, e.g. `/nora-hair/`: random codes look like spam, and demos only hold public information.

Putting demos online (after the one-time Cloudflare setup in `worker/README.md`):

```bash
uv sync --extra publish                     # once: the R2 upload client
uv run salesagent site-leads nora.hair      # build with SITE_BASE_URL set
uv run salesagent site-publish nora.hair    # -> https://<domain>/nora-hair/
uv run salesagent site-restyle              # give demos already online the current design
uv run salesagent site-expire               # take down demos older than DEMO_DAYS (the daily job runs this)
```
- `DEMO_DAYS`: how long a demo stays up (default 30).

To preview locally: `python3 -m http.server 4173 --directory out`, then open `http://localhost:4173/sites/`.

## Outreach by email

`salesagent mail-daily` writes to UK companies only, and sends nothing until every condition in [docs/EMAIL_OUTREACH.md](docs/EMAIL_OUTREACH.md) is met. `salesagent mail-status` lists what is open; `mail-pause` and `mail-resume` stop and start it.
