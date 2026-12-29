# Email outreach

`salesagent mail-daily` finds UK companies whose website a new one would clearly improve, makes a demo for each, and writes to them once, with at most one follow-up. It runs on GitHub Actions (`.github/workflows/mail.yml`), without the Mac. It starts in test mode: everything runs except sending to businesses.

Numbers and names are on a private page: the DM list address plus `email.html`. The public job log only shows counts.

## Who may be emailed

| Recipient | Rule | What the system does |
|---|---|---|
| Danish business | Marketing by email needs prior consent, also between businesses (Markedsføringsloven § 10) | Never sends |
| UK sole trader or ordinary partnership | Counts as an individual: needs consent (PECR reg. 22) | Never sends |
| UK company, LLP, Scottish partnership | No consent needed; must show who sends and how to stop (PECR reg. 23) | Sends when Companies House confirms it |
| Not sure | | Never sends |

A business is confirmed when its company number and company name are both on its own website, or when the register has the same name at the same postcode, and the company is active. Only shared mailboxes on the company's own domain are used (info@, hello@, the salon's name). People's addresses and Gmail-type addresses are skipped.

Each email names the sender, the business and its postal address, says that it is marketing and where the address came from, and has a stop link. Any objection puts the address on a stop list and closes the lead on every channel (UK GDPR art. 21). `/en/privacy/` gives the information required when data comes from public sources (art. 14).

Open legal point: a Danish sender writing to UK companies. The Danish Consumer Ombudsman's 2026 guide says the rules of the recipient's country apply (section 4.4), but it describes mail to Danish recipients, not from Denmark to abroad. Get this confirmed before activation; an advance opinion can be requested through virk.dk ("Forhåndsbesked"). This file is not legal advice.

The same guide counts private messages on social media as electronic mail. Unsolicited Instagram DMs to Danish salons are therefore covered by the same ban.

Sources, read 2026-12-29:
- PECR [reg. 2](https://www.legislation.gov.uk/uksi/2003/2426/regulation/2), [22](https://www.legislation.gov.uk/uksi/2003/2426/regulation/22), [23](https://www.legislation.gov.uk/uksi/2003/2426/regulation/23); ICO on [business-to-business marketing](https://ico.org.uk/for-organisations/direct-marketing-and-privacy-and-electronic-communications/business-to-business-marketing/) (read through search extracts only: the site blocks automatic reading)
- UK GDPR [art. 14](https://www.legislation.gov.uk/eur/2016/679/article/14), [art. 21](https://www.legislation.gov.uk/eur/2016/679/article/21)
- [Markedsføringsloven § 10](https://danskelove.dk/markedsføringsloven/10); Forbrugerombudsmanden: [spam rules](https://forbrugerombudsmanden.dk/alle-emner/uanmodede-henvendelser/uanmodede-elektroniske-henvendelser-spam), [2026 guide](https://forbrugerombudsmanden.dk/media/1czlccaz/spamvejledningen-2026.pdf)

## Which websites count

Only signs that a visitor can check, read from the business's own pages (`salesagent/enrich/contact.py`):

| Strong: one is enough | Weak: two are needed |
|---|---|
| Not set up for phones (checked again as an iPhone) | No way to book online |
| Not secure: no working https | The booking button leads to a phone number, an email or the contact page |
| Built with old techniques (frames, Flash, very old builders) | A link that leads nowhere |
| | A year in the footer that is three or more years old |
| | No prices on any page |

- Missing online booking alone is no reason to write to anybody. A modern website with online booking has no signs and stays out.
- Unsure means not listed: pages drawn by scripts, booking pages we cannot judge, years that a script may finish.
- "Unprofessional design" is not judged. Code cannot do that reliably, and the email may only say what is true.
- The email opens with the strongest sign. The website is read again right before the first email; when the sign is gone, nothing is sent.

## Where businesses come from

1. UK leads we already have.
2. OpenStreetMap (free, no limit of our own): all UK hair and beauty shops that list a website, 1/60 of them a day. A website shared by three or more shops is a chain and is skipped.
3. Google Places: five searches a day through 60 UK towns, inside the free monthly allowance. A good business from the map is looked up there once for its rating and opening hours.

The search stops when 40 businesses wait for a first email, or after 25 minutes.

## How many there are (measured 2026-12-29)

OpenStreetMap lists 44,260 UK hair and beauty shops; 5,849 have a website link, which gives 4,764 websites of their own after chains, booking platforms and social pages are taken out. A random sample of 300 of those was read with the code above:

| Step | Of 300 | 95% range |
|---|---|---|
| Website can be read | 224 (75%) | 69 to 79% |
| Business mailbox on their own domain | 67 (22%) | 18 to 27% |
| and a website that needs work | 9 (3.0%) | 1.6 to 5.6% |

So the map holds about 140 (75 to 270) such businesses, before the check on the public register. How many pass that check cannot be measured without the free key: 4 of the 9 name a limited company on their website.

Expect about 2 new businesses a day (estimate, 1 to 4), for about two months; after that mostly new and changed websites. Two rules decide this number:
- Counting missing online booking alone: 13 instead of 9 of 300.
- Allowing a Gmail-type address shown on the website: 9 more of 300, which doubles it.

## How many a day, and why

Start: 3 a day, weekdays, follow-ups included. The number grows only with healthy mail: 5 a day after 30 emails, 8 after 80, 12 after 160, 15 after 300. Any pause starts it again at 3.

- Supply: about 2 new businesses a day, so with follow-ups about 4 emails a day. The higher steps are only used if more turn up.
- New domain: Spamhaus says most threat-intelligence companies flag a domain for its first 30 days, so the first send is 30 days after the sending domain was registered (`domains_registered` in `config/settings.yaml`). The industry group M3AAWG suggests about six weeks of slow growth.
- Room for error: Amazon SES asks senders to stay below 2% bounces, and Google below 0.1% spam reports. At this size one complaint is already over the line, so one complaint or one block pauses everything, and so do two dead addresses in the last 100 emails.

No number guarantees the inbox. There is no artificial warm-up, no tracking pixel, no domain that imitates somebody else and no rotating mailboxes: M3AAWG calls those abusive.

## What stops it

Before every batch: EMAIL_MODE is live, not paused, mailbox and identity set, SPF, DKIM, DMARC and MX in DNS, the sending domain at least 30 days old, the test email confirmed, and the privacy page online with the postal address. If replies cannot be read, nothing is sent. `salesagent mail-status` lists what is open.

An email is saved before it is handed to the mail server, so a crash never sends it twice. Temporary refusals are tried on three runs. The next of the three daily runs makes up for a failed one.

Pause and Resume are buttons on the private report page and work from a phone. The press is stored in R2 and read before every single email, so a pause also stops a run that is under way. If the button cannot be read, nothing is sent.

GitHub switches schedules off after 60 days without a commit. Both workflows ask GitHub every day to enable them again (`keep-alive` job), which is the known way to prevent that; it can only be proven after 60 quiet days. The report page turns red when the last run is older than 36 hours.

## Activate (owner)

1. Get the mailbox at [Mailforge](https://www.mailforge.ai/pricing): 10 mailbox slots is the minimum ($30 a month, one is used) plus a separate domain ($14 a year for .com). Use a domain of its own with the Salonside name in it, not salonside.dk: Mailforge takes over a domain's mail settings, and the booking emails need the ones salonside.dk has now. It does not accept subdomains.
2. Mailforge sets MX, SPF, DKIM and DMARC. Add the domain and its registration date to `domains_registered` in `config/settings.yaml`. The 30 days start on that date.
3. Get a free key for the public register at developer.company-information.service.gov.uk (live application, REST key).
4. In GitHub, Settings > Secrets and variables > Actions:
   - Secrets: `MAIL_USER`, `MAIL_PASSWORD`, `MAIL_SENDER_NAME` (a real name), `MAIL_LEGAL_NAME` (with CVR number if there is one), `MAIL_POSTAL_ADDRESS`, `MAIL_TEST_TO`, `COMPANIES_HOUSE_API_KEY`
   - Variables: `MAIL_SMTP_HOST`, `MAIL_IMAP_HOST`, `MAIL_DKIM_SELECTOR` (hosts are in Mailforge's exported CSV file, the selector in its DNS records), and `MAIL_SMTP_PORT` if it is not 465
5. Put the same business name and address in `worker/wrangler.toml` (`[vars]`) and deploy the Worker.
6. Actions > mail > Run workflow > test. Check the email as it says, and answer it with OK.
7. Read the "Next emails" on the private report for a few days.
8. Set the variable `EMAIL_MODE` to `live`.

Pause or resume from a phone: the button on the report page (or Actions > mail > Run workflow > pause / resume). Off completely: `EMAIL_MODE` = `off`.

## Why this provider (read 2026-12-29)

| Provider | Emails to companies that did not ask | Works with our code | Price a month |
|---|---|---|---|
| Mailforge | Allowed in its [terms, 3.4](https://www.mailforge.ai/terms), with an "Unsubscribe" link | [Yes](https://help.salesforge.ai/en/articles/9829200-connect-mailforge-and-infraforge-mailboxes-to-other-sending-platforms-smtpimap): SMTP 465, IMAP 993, password | $30 + $14 a year |
| Google Workspace | [Policy](https://workspace.google.com/terms/use_policy/) lists unsolicited promotions, advertisements and solicitations as spam; [Gmail's](https://support.google.com/mail/answer/16734397) forbids unsolicited commercial mail | Yes, with an app password | about €7 |
| Simply.com | [Forbidden](https://www.simply.com/dk/support/faq/mail/612-mail-graenser-og-politikker/) on its mail server | SMTP yes, IMAP only on another port | |

Resend, Zoho Mail, Migadu, Fastmail, MXroute, IONOS and Amazon SES do not allow it either. Weak points of Mailforge: shared sending addresses, no free trial, prepaid months are not refunded.

## By hand

- Answer replies yourself, from the mailbox. The report lists them.
- Google Postmaster Tools can show the domain's reputation, but shows little at this size.
- A business without Instagram is handled by its demo name: `salesagent lead-erase nora-hair`.
