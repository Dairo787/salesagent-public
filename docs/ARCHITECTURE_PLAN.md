# Autonomous Website Sales Agent: Architecture & Plan

Status: **proposal, before implementation.** No code yet. The master reference website is **blocked until the owner approves it**.
Date: 2026-12-11

---

## Decisions log

- **2026-12-11: Budget.** Near-zero running cost. Cheap paid APIs are OK (Google Places kept under its free monthly cap with a hard request counter; Claude Haiku ~$2–4/month). Nothing expensive.
- **2026-12-11: Hosting.** The owner's Mac is low on resources (Intel i5, 8 GB RAM, ~1.8 GB free disk). Heavy jobs run on **GitHub Actions** (free tier), the production DB on **Neon** free Postgres (SQLite locally for development), and demos on **Cloudflare Pages**. The Mac is only a remote control (dashboard/CLI); Telegram works from the phone.
- **2026-12-11: Outreach.** The owner sends each DM manually (copy → open `ig.me/m/<handle>` → paste → send). Everything else is automated.
- **2026-12-11: Phase 1 approved.** The master reference site is still blocked until the owner approves it.
- **2026-12-20: Photos only with the owner's OK (owner decision, after a complaint).** A salon objected to a demo with her photos, phone and address (copyright, GDPR), and was erased. Demos are now photo-free until the owner says yes: the photos are free Unsplash stock for the trade (Unsplash License, hotlinked from Unsplash's CDN, list in `design-system/stock.json`), and it shows only facts (name, city, services and prices, opening hours, Google rating) plus the booking form. Their photos, profile picture, bio texts, review quotes, phone, address and email are left out, and their photos are not even downloaded. The DM says the photos are examples and asks whether to add their own or change anything. "They want their own photos" on the DM list (under All live demos) sets fact `photo_ok`; the next run rebuilds with photos and lists a short "here it is" DM. Company-page form requests count as consent (the form says so). `site-live` refuses a photo-free demo. `salesagent lead-erase <handle>` deletes everything about a lead and keeps only its handle and public IDs as do-not-contact. All 32 demos online were switched to stock photos on 2026-12-20.
- **2026-12-20: Going live.** `salesagent site-live <handle> <owner email> [--lang en] [--booking-only] [--domain x.dk]` re-renders the published demo from its stored spec in live mode: no ribbon, no noindex, canonical link, booking form posting to `/book/<slug>`, never expires (site status `live`, lead status `customer`). Photos stay in the demo's R2 folder. `--booking-only` keeps hero, services, booking form and visit. `--domain` writes `hosts/<domain>` so the Worker serves the folder on the owner's domain; the domain must also be added to Cloudflare and to the Worker routes in `worker/wrangler.toml` by hand. A bio line that only says how to book ("DM to book") is never used as headline or tagline.
- **2026-12-20: Booking page alone as a fallback offer (owner decision).** Not in the first DM: one offer per message. Leads that book by DM or phone (no booking system) get a ready reply on the DM list, under their live demo: the booking page alone for 795 kr. + 99 kr./md. (DK) or £89 + £11/month (GB), and what they paid counts toward the website later. Leads with Fresha, Timely and the like never get it. Prices: `outreach.prices.*.booking_*`. Booking requests are emailed to the owner by the Worker (`/book/<slug>`, see 9 below).
- **2026-12-19: Demo request form, no cold email (owner decision).** Danish law (Markedsføringsloven §10) bans unsolicited marketing email to businesses too, so there is no mass emailing. Instead the company page has a "get a free demo" form: the Worker stores each request in R2 (`requests/`, never served back since it may hold an email), the daily job turns requests into leads first (`salesagent/outreach/requests.py`), they always qualify, their demo is built first, and they sit on top of the DM list with a reply-style message, outside the daily 10. A bot honeypot and a cap of 300 waiting requests guard the form. Replies go by Instagram DM; automatic email needs a sending service and is not built. The company page also exists in English at `/en/` (UK prices); a request from it becomes a UK lead in English. Every DM on the list carries a Danish and an English version (switch per card); the list can be added to the iPhone home screen as an app and lists every live demo.
- **2026-12-16: Prices per country (owner decision).** DMs quote the price in the lead's own currency (`outreach.prices` in `config/settings.yaml`, by the lead's country): DK 2,495 / 1,495 / 199 kr., GB £279 / £169 / £22. A country without prices gets no DMs, so a wrong currency is never sent.
- **2026-12-14: Morning DM list (owner decision).** No robot touches Instagram: Meta forbids automated use and the account is new. Each morning the daily job reads yesterday's button taps, builds and publishes 10 new demos (2026-12-19: every day, also when earlier DMs are unsent; those stay on the list until sent or their demo expires), and publishes a private page (`/queue/<key>/`, key derived from the R2 secret, `salesagent queue-url`) with each lead's DM, written from its own signals (`salesagent/outreach/dm.py`). The owner taps Copy + open DM (Instagram's `ig.me/m/` link), pastes and sends by hand, then taps Sent; the one follow-up appears 4 days later. Leads whose own website already links or embeds a booking system are rejected when scored.
- **2026-12-13: Phase 3 started.** Real leads become demo sites (`salesagent/sitegen/leads.py`). Owner decision: pay nothing, so the default path is plain Python: template texts filled with facts, industry from bio/hashtag word counts, free local OCR (RapidOCR) to drop flyers and post graphics. A Claude step exists only behind `--ai`.
- **2026-12-13: Prices and outreach (owner decision).** 2,495 kr. one-time plus 199 kr. a month, excluding VAT; the first 5 customers pay 1,495 kr. one-time in return for being shown as a reference. The monthly fee is maintenance: hosting, domain, booking emails and any change the customer asks for (2026-12-14: the 30-minute monthly cap was dropped). A customer who stops paying can take the site files. The first message names one real problem found for that business, links the finished demo, states the price; at most one follow-up. (2026-12-14: the closing line telling them to ignore the message was dropped.)
- **2026-12-13: Demo links.** Readable addresses (`/nora-hair/`) instead of random codes, and a 1200x630 preview picture plus title and description so the link shows a proper card in Instagram. Demos hold only public information, so a guessable address costs nothing. Google opening hours that look wrong (24 hours, split shifts) are left out rather than shown. All demos share one domain (one yearly fee, about 100 kr.); a customer's own domain comes only after they buy and is covered by the monthly fee.
- **2026-12-13: Demo domain `salonside.dk`.** Denmark comes first, and Danish owners trust .dk more than .com ("side" is Danish for page). The short English .com names were taken, and names with get-/try-/your- prefixes read as spam. Five role-played reviewers (two Danish owners, one UK owner, a brand strategist, an anti-scam expert) rated 17 free names; salonside.dk scored highest for Denmark. Expanding abroad means adding a .com then (about 100 kr./year) and giving each lead its own base URL.
- **2026-12-13: Phase 2 approved and started.** The reference is built as the generation engine (`salesagent/sitegen/` + `design-system/`), with one theme (Atelier) and five fictional sample businesses. The owner asked for strong visual differentiation between sites and for the first theme to reach agency level before more themes are added.
- **2026-12-29: Demo redesign (owner request).** Demos must look clearly better than what the salon has now and show booking working. Colour-led: 13 palettes, each with a dark tone, a light tint and a pop colour, weighted per trade. The opening shows the next open days, so booking starts there; the form is service, day, time (from the real opening hours), details, and in a demo it ends with a preview of the email the owner would get (nothing is sent). The Google rating is shown when it is 4.3 or higher with at least 5 reviews. Menus shorter than six rows are filled with usual treatments marked "Example", which never reach a live site. A closing panel lists what already works and what is added after a yes. New stock photos per trade, in a different order for each salon. `site-restyle` refreshes demos already online without touching the lead's status, link or expiry date.
- **2026-12-29: Final quality pass on the demos.** Honest and varied before more design. Openings take the least-used stock photo first (57 different openings across 103 demos; no photo opens more than 3). Stars are filled to the exact rating. Stock photos sit under "Gallery", never "Recent work". The name is shortened for display and the city follows the Google address, which is never shown; the link stays the same. A bio line becomes a treatment only if it is one: addresses, shop names, people, job titles and slogans are dropped. The Book button is on the first screen in Instagram's browser (390x664). The demo form says that nothing is sent before the button is pressed, a skipped step is explained where it was skipped, and the closing panel says what to do next: reply on Instagram. Existing demos get all of this from `site-restyle`.
- **2026-12-29: Email outreach built, in test mode (owner request).** Replaces "no cold email" of 2026-12-19 for UK companies only: Denmark still needs prior consent, UK sole traders too. Every recipient is confirmed at Companies House, the volume starts at 3 a day, and one complaint pauses it. Sending needs the owner's activation. Law, limits and setup: docs/EMAIL_OUTREACH.md.
- **2027-01-01: Barbershops get their own black theme (owner request).** `themes/barber.json` + `barber.css`: black with one metal or bright accent and one deep colour, barber-sign lettering, a barber pole, and a "Pick your barber" section that also fills a step in the booking form. In a demo the three barbers and the menu are marked as examples. A finished site shows barbers only when named: `site-live ... --barbers "Ali, Sam"`; the chosen barber is then a line in the booking email. Other trades keep Atelier.

---

## 0. TL;DR (the decisions that matter)

1. **The concept is sound.** Showing a finished demo before you pitch is the strongest part of the plan. It also makes the business depend on three things: finding leads, sending DMs and website quality. Design around those three.
2. **Don't scrape Instagram with a logged-in bot, and don't automate cold DMs.** Both break Meta's terms, and Meta bans accounts for it. The official API cannot start a conversation: a business can only reply after the other person writes first. So outreach stays semi-manual: the system prepares everything, and you press send (about 30 seconds per lead). Once a business replies, the rest of the conversation **can** go through the official API.
3. **Use Google Maps (Places API) as the data spine and Instagram as the visual source.** Places tells us directly that a business has no website, and gives its address, phone, opening hours and rating as verified facts. Instagram gives photos, brand look and bio, through the official Business Discovery API.
4. **Generate sites from a spec, not by editing HTML.** The master reference becomes a design system: tokens, section variants and themes. Each business gets a validated `SiteSpec` JSON, and a deterministic renderer turns it into a static site. Edits and regeneration become cheap, safe and comparable.
5. **Every fact carries its source.** Each piece of content records where it came from. A section with no sourced data is left out, never filled in. A validator rejects any generated number, price, year or claim that doesn't appear in a source.
6. **Use Claude Haiku 5.5 for runtime AI, not local models.** It costs $0.10/$0.50 per million tokens, so a whole demo costs about $0.01–0.02 of AI. Local models would save almost nothing, need more upkeep and write worse in languages like Danish. Everything deterministic stays plain Python. Claude Code (Opus) is only for building the system.
7. **Build for worldwide, launch in 1–2 markets.** Payments work almost everywhere through Stripe. Language, legal rules and trust don't carry over that easily (details in §9).
8. **Test the market before automating it.** Phase 1 ends with about 10 semi-manual demos sent to real businesses. If almost nobody replies, the fix is in the offer or the message, not in more automation.
9. **Running cost is about $5–25/month** at 150 demos/month. The real cost is your time: about 5 hours a month for review and sending.

---

## 1. Concept analysis & challenges

| Area | Assessment | Recommendation |
|---|---|---|
| Demo-first selling | Strong; it gets past "do I need a website?" | Keep. Add **view tracking** (alert when they open the demo) and a **"Claim this site"** button on the demo |
| Instagram as discovery source | Weak: no official search by category or location, and scraping risks bans | Find leads through Places/OSM plus a one-click "capture" button while you browse IG; enrich through the official API |
| Instagram as sales channel | Good for reaching people, but cold DMs land in "Message requests" | Send manually, cap volume (20–40/day on a warmed-up account), one follow-up at most |
| Main competitor | **Fresha / Booksy / Treatwell**: free booking pages | Sell what they lack: your own brand, your own domain, Google visibility, and booking that works *with* their tool |
| Target "DM for booking" | Right signal: these businesses haven't adopted a booking tool | Booking on the site should deep-link to the IG DM, WhatsApp or their existing booking URL. Don't build a booking engine |
| Worldwide | Payments OK; language, legal and timezones are not trivial | Architecture handles any language; launch in DK + one English market |
| One-off sale | Low lifetime value, no recurring revenue | Offer **setup + monthly hosting/care plan** (Stripe Billing) |
| Fully autonomous | Not realistic for outreach (API limits), and not desirable for quality | "Autonomous up to the send button." Human steps: triage (3 s), review (60 s), send (30 s) |

---

## 2. System architecture

```
                 ┌──────────────── Discovery sources (plugins) ────────────────┐
                 │ Google Places │ OpenStreetMap │ IG capture button │ CSV/manual │
                 └──────┬────────────────┬──────────────┬───────────────────────┘
                        ▼                ▼              ▼
                 ┌─────────────────────────────────────────────┐
                 │ Ingest & Dedupe (normalized handle, IG id,  │
                 │ place_id, E.164 phone, fuzzy name+city)     │
                 └──────────────────┬──────────────────────────┘
                                    ▼
                 ┌─────────────────────────────────────────────┐
                 │ Enrich: IG Business Discovery API (bio,     │
                 │ website, counts, recent media) + Places     │
                 │ details (hours, phone, address, rating)     │
                 └──────────────────┬──────────────────────────┘
                                    ▼
                 ┌─────────────────────────────────────────────┐
                 │ Qualify: rule-based signals → score + reasons│──► Dashboard: Triage (approve/reject)
                 └──────────────────┬──────────────────────────┘
                                    ▼ (approved)
  ┌──────────────────────────── Site Generation Engine ───────────────────────────┐
  │ Asset pipeline → Brand analysis → Content synthesis → SiteSpec → Render → Build│
  └──────────────────┬────────────────────────────────────────────────────────────┘
                     ▼
                 ┌──────────────────┐   fail → auto-fix/regenerate (max 2) → human
                 │ QC (Playwright,  │
                 │ axe, vision QA)  │
                 └────────┬─────────┘
                          ▼ pass
                 ┌──────────────────┐        ┌────────────────────────────┐
                 │ Publish preview  │──────► │ Cloudflare R2 + Worker     │ ◄── view beacon
                 │ (unique slug)    │        │ preview.<brand>.com/<slug> │
                 └────────┬─────────┘        └────────────────────────────┘
                          ▼
                 Dashboard: Review queue (approve / tweak / regenerate)
                          ▼
                 Outreach: personalized DM draft → "Copy & open IG" → you send → mark sent
                          ▼
                 Inbox: IG Messaging API webhook ──► classify (Haiku) ──► Telegram alert
                          ▼
                 Close: pricing page on demo → Stripe Checkout/Billing → production deploy
```

### Process model
- **One Python package**, three entry points: `worker` (job queue + scheduler), `web` (FastAPI dashboard + webhook receiver), `cli` (admin and one-off runs).
- **Pipeline = state machine per business**, with idempotent stages:
  `discovered → enriched → qualified → approved → assets_ready → site_built → qc_passed → in_review → ready_to_send → contacted → replied → interested → won | lost | do_not_contact`
- **Jobs**: Huey with SQLite storage (small, reliable, retries and periodic tasks built in). Every stage is a job keyed by `(business_id, stage, input_hash)`, so a rerun is free if inputs haven't changed.
- **Audit**: an append-only `events` table records every state change, API call, AI call (with its cost), message and human action.

---

## 3. Technology stack (cheapest practical)

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.12, `uv` for env | Your preference; fast tooling |
| DB | SQLite (WAL) via SQLAlchemy 2.0 + Alembic | Switching to Postgres later is a change of connection string |
| Validation / models | Pydantic v2 | SiteSpec, API payloads, LLM structured output |
| Jobs / scheduling | Huey (SqliteHuey) | No Redis; retries, periodic tasks |
| HTTP | httpx + tenacity | Retries/backoff |
| Browser | Playwright (QC screenshots, checks; **not** IG scraping) | |
| Templates | Jinja2 → static HTML/CSS + ~5 KB vanilla JS | Fast, no build chain, Lighthouse 95+ |
| Images | Pillow + pillow-avif, imagehash (pHash), numpy k-means palette, OpenCV blur check | Local, free, deterministic |
| AI (runtime) | Anthropic API: **Claude Haiku 5.5** default; Sonnet 5.5 optional for top leads | Cost ≈ $0.01–0.02/demo |
| Dashboard | FastAPI + Jinja2 + HTMX (+ Alpine.js) | Python-only, no SPA build |
| Hosting (demos) | Cloudflare R2 (S3 API via boto3) + small Worker | Free tier ~10 GB, zero egress; per-site upload, no full redeploy |
| Hosting (sold sites) | Cloudflare Pages/R2 with custom domain | Free |
| Public webhooks | Cloudflare Tunnel (local) → later €5 VPS (Hetzner) | Free / cheap |
| Notifications | Telegram bot | Free, instant on phone |
| Payments | Stripe Checkout + Billing + Stripe Tax | Works worldwide; see §9 |

---

## 4. Python vs AI: where each belongs

**Deterministic Python (≈90% of operations)**
- Discovery API calls, pagination, rate limits, dedupe (rapidfuzz), normalization (phonenumbers, handles, URLs)
- Qualification signals: regex for "DM to book" in a multi-language phrase table (`dm for booking`, `book via dm`, `bestil tid via dm`, `reservas por dm`, ...), link-in-bio detection (linktree/fresha/booksy domains), activity (days since last post, posts/30d), follower and engagement ratios
- Scoring: weighted rules from YAML config, reasons emitted as strings
- Image processing: download, pHash dedupe, resolution/blur/exposure scores, smart crops, AVIF/WebP srcsets, color palette (k-means in LAB), WCAG contrast correction in OKLCH
- Rendering, deploys, link checks, layout checks, page-weight checks
- Outreach templates with slot filling; follow-up timers; state tracking

**AI (Haiku 5.5): only where judgment or language is needed**
| Task | Input | Output (structured JSON) | Est. cost |
|---|---|---|---|
| Image tagging | ~30 thumbnails | per image: subject (nail close-up / interior / staff / before-after / price list / promo graphic), quality 1–5, focal point, hero-worthy | ~$0.003 |
| Price-list extraction | images tagged "price list" + captions | services/prices **verbatim** + source image id | ~$0.001 |
| Aesthetic → theme | 6 best thumbnails + palette + bio | theme enum + 2 tone adjectives + reason | ~$0.001 |
| Site copy | bio, captions, Places data, language | tagline, intro, about, service blurbs, each with source ids | ~$0.002 |
| Visual QA | 3 screenshots (desktop/tablet/mobile) | pass/fail + issues list | ~$0.002 |
| DM personal line | 3 captions + theme reasons | one specific, honest observation | ~$0.0005 |
| Reply classification | conversation | category (7 classes) + urgency + suggested next action | ~$0.0003 |

Rule: **AI proposes, Python validates.** Example: in generated copy, every number, price, year, person name, award or "since XXXX" claim must appear in the source text, or the copy is rejected and regenerated.

---

## 5. Instagram discovery & qualification

### Discovery sources (pluggable `DiscoverySource` interface)
1. **Google Places API (New)**: Text Search for `"<category> in <city>"`. Field masks keep requests on cheap SKUs; Place Details (website, phone, hours) only for candidates. Missing `websiteUri` is a strong lead signal.
2. **OpenStreetMap Overpass** (free): `shop=beauty|hairdresser|nails`, `craft=…`. Sometimes includes `contact:instagram`.
3. **IG capture button** (Chrome extension or bookmarklet): while you browse IG normally (hashtags, locations, "suggested for you"), one click sends the handle to the local API. Realistic: 100–200 leads/hour, ban-safe, because the browsing is genuinely yours.
4. **Handle resolution** for Places leads: candidate handles from the name, checked through Business Discovery, plus the IG link if the business's Places/Maps profile lists one. Anything unmatched goes to a "resolve manually" queue.
5. Optional later: third-party IG data providers. They're a grey area under Meta's terms, so the plugin slot exists but nothing is enabled by default.

### Enrichment: IG Business Discovery API (official)
- Needs: your own IG **professional** account linked to a Facebook Page, a Meta app, "Instagram API with Facebook Login", and permissions per Meta App Review.
- Returns for other **business/creator** accounts: name, username, bio, website, follower/media counts, profile picture, recent media (URL, caption, timestamp, likes/comments, permalink).
- Doesn't return: personal accounts, story highlights (where salons often keep price lists), or category and contact buttons → fall back to bio/caption parsing and Places.
- Media URLs expire → download them right away into the local asset store.

### Qualification score (0–100, explainable)
| Signal | Weight (initial) |
|---|---|
| No website (bio + Places), or only linktree/IG | +25 |
| "DM to book" phrasing | +15 |
| No booking platform link found | +10 (if a Fresha/Booksy link exists: still a lead, different pitch) |
| Active: posted in last 14 days / ≥4 posts in 30 days | +10 / +5 |
| Content depth: ≥12 usable images with quality ≥3 | +15 |
| Real customers: engagement rate in normal band, ≥ N comments | +10 |
| Category match (configurable list) | +10 |
| Contact data available (phone/address/hours from Places) | +5 |
| Disqualifiers: chain/franchise, already has a decent site, inactive >90 days, <6 posts, private/personal account | hard reject |

The output stored is `score`, `reasons[]`, `disqualifiers[]` and `scoring_version`. Weights live in YAML and get recalibrated later against reply and win rates.

---

## 6. Master reference & generation engine

### The idea: a design system with constrained choices, not a template copy
The master reference (built **only after your go-ahead**) is made of:

1. **Design tokens** (CSS custom properties): color roles (bg, surface, ink, muted, accent, accent-ink), type scale, font pairing, spacing scale, radii, shadow, image treatment (sharp/rounded/arched), motion level.
2. **Section library**: each section has 2–4 layout variants plus a declared **content contract** (required fields, min images):
   `nav · hero (full-bleed | split | type-led | collage) · intro · services (list | cards | menu-board) · pricing (table | menu, only if sourced) · gallery (masonry | grid | featured+strip | carousel) · about · testimonials (only from sourced reviews) · booking/contact CTA · location+map · hours · footer`
3. **Themes**: curated combinations of tokens, preferred variants and a font pairing (5–6 to start):
   - *Atelier*: premium nails / luxury minimal (serif display, cream & ink)
   - *Editorial*: modern hair (large type, monochrome photography)
   - *Soft Studio*: lash/brow (pastel, rounded, airy)
   - *Barber Bold*: barbershop (dark, condensed sans, high contrast)
   - *Fresh*: bright, colorful, casual salons
   - *Clinic*: aesthetic/skin (clean, clinical, trust-focused)
4. **i18n microcopy packs** ("Book now", "Opening hours", ...) per language, translated once and stored as JSON.

### Generation pipeline (per business)
1. **Normalize** → `BusinessProfile`: every field is `{value, source, source_ref, confidence}`.
2. **Asset analysis** → rank images, assign roles (hero, gallery, about, texture), crop focal points, pick the logo candidate from the profile picture.
3. **Brand analysis** → palette from the logo and top images; theme choice (AI) and tone adjectives; the accent color comes from the brand, then gets corrected for contrast (WCAG AA).
4. **Layout composition** (deterministic): include a section only if its content contract is met; pick variants by content (e.g. low-res hero image → split or type-led hero; ≥12 images → masonry; no prices → services list with "Prices on request / DM for prices").
5. **Content synthesis** (AI, in the business's language) → validated against sources.
6. **`SiteSpec`** (pydantic, versioned, stored as JSON) → **render** (Jinja) → **build** (image derivatives, inline critical CSS, self-hosted fonts subset).
7. Demo-only overlay: a discreet "Concept preview created for @handle" ribbon, plus a "Claim this website" CTA. Pages are `noindex` and disallowed in robots.txt.

### Owner requirements (2026-12-13) and what they change
The owner set nine requirements for the reference: modular sections, config-driven customization, agency-level design, industry adaptability, mobile-first (opened from Instagram), image flexibility, automation readiness, no fabricated content, and separate preview URLs marked as concept demos. The plan above covers most of them. These points are added or made stricter:

1. **The reference is the engine, not a page.** No hand-written reference HTML that is converted later. The reference pages are the output of `render(spec)` from sample `SiteSpec` files, so the automated path is the only path from day one.
2. **Sections are an ordered list.** `SiteSpec.sections` is a list of `{type, variant, props}`. Each section is self-contained (own template and scoped CSS, no assumptions about its neighbours), so removing or reordering one cannot break the layout.
3. **Themes are data, named by look, not by industry.** A theme file holds tokens, fonts and preferred variants. Industry is a separate pack: default theme, vocabulary and default section order. A new industry is a new pack, with no template changes.
4. **Templates hold no business content.** No default text, prices, services or testimonials in templates or code. Sample content lives only in `design-system/samples/*.json` and is clearly fictional. A spec with only a name and a handle must still render a complete, good-looking page.
5. **Image slots never depend on the source photo.** Fixed aspect-ratio boxes, `object-fit: cover`, focal point from the spec. Each variant declares its minimum and maximum image count and minimum resolution; the composer picks the variant from what exists. Zero usable images gives a type-led layout.
6. **Designed at 375 px first, for Instagram's in-app browser.** `svh`/`dvh` units instead of `100vh`, a sticky bottom booking button, no hover-only interactions, tap targets of at least 44 px.
7. **One spec, two modes.** `mode: demo | live`. Demo adds the concept ribbon, `noindex`, the claim button and an expiry date; live removes them. Demo URLs sit on the agency's own domain, never on one that resembles the business.
8. **Depth before breadth.** One theme is finished to agency level first. The second theme and a second industry sample (for example a barbershop) exist to prove that tokens, variants and packs are truly separate.
9. **Booking is a request form on the site (owner decision, 2026-12-13).** The visitor picks a service, a date and a time (half-hour slots from the opening hours when known), and the owner is told by email. It is a request the owner confirms, not a live calendar: real availability, double-booking checks and reminders would be a separate product and can be a paid upgrade later. In a demo the form is a preview and sends nothing. On a live site it posts to `booking_endpoint` = `https://salonside.dk/book/<slug>`: the Worker emails the request to the owner through Cloudflare's free `send_email` binding (from booking@salonside.dk) and stores nothing about the client. `salesagent site-owner <slug> <email> --lang da|en` saves the owner's address in R2 (`owners/<slug>.json`, never served). On the free plan Cloudflare only mails verified addresses, so the owner's address is added under Email Routing > Destination addresses and the owner clicks Cloudflare's confirmation link once. Max 30 emails per site per day. A business that already has its own booking system keeps its link instead. Instagram, WhatsApp or phone stay as the second option beside the form.
10. **Every demo says it is only an example (owner decision, 2026-12-13).** A band above the footer states that text, photos, colours and layout can all be changed. The outreach message must say the same: the site is an example made for them, and everything in it can be changed. Changes are free until they buy; maintenance after launch is a monthly fee (price not decided yet).

### Handling missing information (never fabricate)
| Missing | Behavior |
|---|---|
| Prices | No pricing section; services shown without prices + "Message for prices" |
| Services | Derived only from explicit captions/bio/price-list images; otherwise a generic category intro without service claims |
| Testimonials | Omitted, unless real Google reviews exist (shown with attribution and link) |
| Hours | Omitted; CTA "Message us to book a time" |
| Address | City only; no map |
| Booking | DM deep link `ig.me/m/<handle>` → WhatsApp if a phone exists → their booking URL if found |

Editing in the dashboard means editing the `SiteSpec` (switch theme, pick a different hero, hide a section, edit text) and re-rendering. Each regeneration is a new version, so versions can be compared side by side.

---

## 7. Quality control (automatic gate before human review)

Playwright at 375 / 768 / 1440 px:
- No horizontal overflow (`scrollWidth > clientWidth`), no overlapping or clipped text, no empty sections
- Every `<img>` loaded (`naturalWidth > 0`), correct srcset sizes, no upscaling artifacts below a threshold
- Nav anchors resolve; external links return 2xx/3xx; `tel:`, `mailto:`, `ig.me`, `wa.me` well formed; CTA visible above the fold on mobile
- **axe-core** accessibility checks (contrast, alt text, landmarks)
- Performance: page weight < 1.5 MB, LCP image < 250 KB, Lighthouse CI run on a sample
- **Provenance check**: every rendered fact maps to a source; no lorem ipsum or placeholders
- **Sameness check**: tagline/intro is not too similar to the last N generated sites (detects template-feel)
- **Vision QA** (Haiku): screenshots scored against a rubric ("looks professionally designed", "images fit the brand", "nothing broken")

Result: `qc_score` plus issues, then auto-fix attempts (e.g. a different hero variant), then the human review queue with side-by-side screenshots.

---

## 8. Outreach, inbox intelligence & notifications

### Outreach (human sends)
- Draft = template variant (A/B tracked) + one AI-generated specific observation + demo link. Every draft states that the site is only an example and that text, photos and everything else can be changed. Keep it short, conversational, in the business's language.
- Dashboard "Send queue": message preview → **Copy & open profile** → you paste and send → **Mark sent**. About 30 seconds each.
- Rate guardrails: daily cap, spacing, warm-up schedule for new accounts.
- One manual follow-up after 4–5 days if the demo hasn't been viewed or nobody replied; then stop.
- `do_not_contact` list honored everywhere.

### Inbox (automated after they reply)
- IG Messaging API webhook (your own account; the "apps for your own business" path) → store messages → classify:
  `interested | wants_info | pricing_question | change_request | not_interested | unclear | needs_human`
- Within the 24 h window you can **reply from the dashboard** through the API (still human-approved).
- **Telegram alert** for interested / pricing / needs_human, with: business name, @handle, their message, demo URL, conversation summary, suggested next step, dashboard link.
- **Demo-view signals**: "@luna.nails opened their demo 3× today" is a strong hot-lead alert, even without a reply.
- Hard rule: the system never commits to prices or terms; any reply that would needs your approval.

---

## 9. Worldwide payments & legal

**Payments.** A Stripe account (Denmark is supported) can charge cards from customers in almost every country, in 135+ currencies, with local methods (MobilePay, Klarna, iDEAL, Bancontact...). Use Checkout for the setup fee and Billing for monthly plans. Fees per transaction only (roughly 1.5% + fee for EEA cards, higher for international; check current rates). Sanctioned countries are blocked.

**Tax (get an accountant).** EU B2B with a VAT number → reverse charge. Sole traders without VAT numbers count as consumers → VAT complexity (possibly OSS for hosting subscriptions). Non-EU B2B services → usually outside Danish VAT. Stripe Tax can calculate it. An alternative to check: a Merchant-of-Record (e.g. Paddle) for a pure "website-as-a-service subscription", which offloads global tax handling. You need a registered business (CVR) before charging.

**Legal risks to resolve in Phase 0 (not legal advice):**
- **GDPR**: data on sole-trader businesses is personal data. Needs a documented legitimate-interest assessment, a privacy notice linked in messages/demos, opt-out handling and a retention limit (e.g. delete unconverted leads after 90 days).
- **Danish Marketing Practices Act §10** (unsolicited electronic marketing) also covers businesses in Denmark, and DMs may fall under it. Check before targeting DK. Similar rules exist elsewhere (e.g. CASL in Canada).
- **Image rights**: their IG photos are their copyright. Lower the risk with unlisted, noindex demos, expiry after ~30 days, removal on request, and a clear "concept preview" label. After the sale, get written permission.
- **Meta terms**: official APIs only; no automated DMs; no logged-in scraping.

**Market recommendation:** start with **Denmark (Danish) + one English market** (UK or Australia: high salon density, IG-heavy, card payments, English copy). Add markets by adding a language pack and a phrase table.

---

## 10. Data model (core tables)

- `businesses`: id, display_name, category, city, country, language, status, score, score_reasons, created_at...
- `identities`: business_id, kind (`ig_handle`, `ig_user_id`, `place_id`, `phone_e164`, `domain`, `osm_id`), value: **unique (kind, value)** → dedupe backbone
- `source_snapshots`: raw JSON per source fetch (re-processable, auditable)
- `facts`: business_id, field, value, source, source_ref, confidence (provenance store)
- `assets`: business_id, kind, path, phash, w/h, quality, tags, role, focal_point
- `sites`: business_id, version, spec_json, theme, preview_slug, qc_score, status, published_at, expires_at
- `qc_runs`: site_id, checks_json, screenshots, passed
- `outreach`: business_id, site_id, template_variant, draft, approved_by, sent_at, follow_up_at, status
- `messages`: conversation_id, direction, text, ig_message_id, received_at
- `classifications`: message_id, label, confidence, suggested_action, model, cost
- `demo_views`: site_id, ts, ua_class, country
- `deals`: business_id, stage, price, stripe_ids, won_at
- `events`: append-only audit log
- `settings`: categories, locations, themes, schedules, notification prefs

---

## 11. Project layout (planned)

```
salesagent/
  core/        config, db, models, events, provenance, costs
  discovery/   sources/{google_places, osm, ig_capture, ig_business_discovery}, dedupe
  qualify/     signals, phrase_tables/*.yaml, scoring.yaml
  assets/      fetch, dedupe, quality, palette, tagging
  content/     extract, copywriter, validators
  sitegen/     spec, composer, render, build, i18n/
  qc/          checks, axe, vision_review
  publish/     r2, worker/ (view beacon)
  outreach/    templates/, personalize, queue
  inbox/       webhook, classify, notify_telegram
  sales/       stripe
  web/         FastAPI app, HTMX templates (dashboard)
  worker.py · cli.py
design-system/ (master reference: LOCKED until owner approval)
tests/
```

---

## 12. Operating cost estimate

Assumed volume per month: 1,000 businesses discovered → 300 qualified → 150 demos → 150 DMs → ~15 replies.

| Item | Monthly |
|---|---|
| Domain | ~$1 |
| Cloudflare R2 + Worker + Tunnel | $0 (free tier) |
| Google Places API | ~$0–20 (free monthly caps per SKU: Pro 5,000, Enterprise 1,000; then ~$32–35 per 1,000) |
| Meta Graph / Messaging APIs | $0 |
| Claude Haiku 5.5 (all runtime AI) | ~$2–4 |
| Optional Sonnet 5.5 art-direction on top leads | ~$5 |
| Telegram | $0 |
| VPS for 24/7 operation (later) | ~€5 |
| **Total** | **≈ $5–25** |
| Stripe | Per transaction only |
| **Your time** | ~2 min/lead triage + review + send → ~5 h/month |

Claude Code (building the system) is a one-off development cost spread over the phases, not an operating cost.

---

## 13. Bottlenecks & risks

| # | Bottleneck | Mitigation |
|---|---|---|
| 1 | Finding leads at scale without scraping | Places/OSM spine + capture button + handle resolution queue |
| 2 | Cold-DM throughput & deliverability | Manual send with prepared drafts; warmed account; strong demo; view-tracked follow-up; email as a second channel only where legal |
| 3 | Thin content (few good photos, no prices) | Content contracts + qualification threshold on content depth; graceful omission |
| 4 | "Looks like a template" | Strong design system, theme variety, brand-derived accents, sameness check, human review |
| 5 | Language quality | Haiku writes natively per language; microcopy packs reviewed once by a native speaker |
| 6 | Meta API access / app review | Start in development mode with your own account (enough for Business Discovery on your own token); apply for advanced access early |
| 7 | Legal (GDPR, DK §10, image rights) | Phase 0 checklist, retention jobs, DNC list, demo expiry |
| 8 | Reply-rate uncertainty | Validation sprint before deep automation; A/B message variants |

---

## 14. Phased roadmap

Each phase ends with something usable.

**Phase 0: Decisions & accounts (you + me, ~1–2 days)**
Brand name and domain; launch markets; pricing model; business registration/VAT; IG professional account + FB Page + Meta app; Google Cloud project (Places key); Cloudflare; Stripe; Telegram bot. Legal checklist.

**Phase 1: Data core + discovery + qualification (~1 week)**
Repo, config, DB + migrations, event log; Places + OSM sources; IG Business Discovery enrichment; dedupe; scoring; CLI.
*Exit:* `cli discover --category nails --city Copenhagen` → scored, deduped leads with reasons.

**Phase 2: Master reference design system (⚠️ starts only on your explicit go-ahead)**
Tokens, section library, 2 themes first, i18n packs. Built against 3 real (anonymized) lead profiles.
*Exit:* reference pages you'd be proud to show.

**Phase 3: Generation engine (~1–2 weeks)**
Asset pipeline, brand analysis, content synthesis + validators, SiteSpec, renderer, R2 publish, preview slugs.
*Exit:* qualified lead → live preview URL with no manual steps.
*Status 2026-12-13:* lead → photos (OCR filter), colour, template texts, versioned site, publish to R2 + Worker on one shared domain, daily expiry: done (publishing waits for the owner's Cloudflare setup and domain, see `worker/README.md`). Building and publishing in the daily GitHub job: done 2026-12-14 (morning DM list). Not done: self-hosted fonts, Google review texts.

**Phase 4: QC gate (~3–5 days)**
Playwright checks, axe, provenance and sameness checks, vision QA, auto-fix loop.

**Phase 5: Dashboard (~1 week)**
Overview KPIs, lead triage, lead detail, site review (desktop/mobile side by side, regenerate/tweak), settings.

**Phase 6: Outreach + inbox (~1 week)**
Draft generation, send queue, follow-ups, Messaging API webhook, classification, Telegram alerts, demo view tracking.
**→ Validation sprint:** 30–50 real sends, measure view, reply and interest rates; tune.

**Phase 7: Closing (~3–5 days)**
Pricing/claim page on demos, Stripe Checkout + Billing, production deploy with a custom domain, handover checklist.

**Phase 8: Hardening & scale**
VPS deploy, backups (Litestream for SQLite), cost and health dashboard, more themes and categories, Postgres if needed, A/B testing on scoring weights.

---

## 15. Open questions for you

1. Launch markets: DK + UK? Other preference?
2. Pricing model: one-off, monthly, or both? Rough price point?
3. Do you have (or will you set up) a registered business for invoicing/VAT?
4. Runtime host: your Mac (needs to stay on) or a small VPS from the start?
5. Do you already have an IG professional account suitable for outreach (aged, with a portfolio)?
6. Brand/agency name and domain for preview URLs?
