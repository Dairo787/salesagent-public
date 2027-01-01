// Serves demo sites from the R2 bucket: /nora-hair/ -> nora-hair/index.html, /nora-hair/img/x.webp -> the photo.
// Uploads and expiry are done by `salesagent site-publish` / `site-expire`. The one write: buttons on the private
// DM list (/queue/<key>/) store a small marker that `salesagent outreach-daily` reads the next morning, and the
// demo request form on the company page stores requests/<time>-<handle>.json for `salesagent run-scheduled`.
// A sold site's booking form posts to /book/<slug>: the request is emailed to the owner (owners/<slug>.json,
// set with `salesagent site-owner`), and nothing about the client is stored.
// Outreach emails link to /stop/<token>: its button stores stops/<token> for `salesagent mail-daily`. Opening a demo
// updates views/<slug> with the time only: no cookie, no address, nothing about the visitor.
// Pause and Resume on the private email report store queue/<key>/mail-button.json, read before every email.
// Sold sites (`salesagent site-live`) are marked live/<slug>: no noindex, no expiry. A customer's own domain maps
// to its folder through hosts/<domain>, so polishedbynora.co.uk/ serves polished-by-nora/index.html.

import HOME from "./home.html"; // company page on the bare domain (wrangler imports .html as text)
import HOME_EN from "./home_en.html"; // the same in English at /en/
import PRIVACY from "./privacy_en.html"; // how outreach by email handles data, at /en/privacy/

const OUR_HOSTS = ["salonside.dk", "www.salonside.dk"];
const PRIVATE = /^(requests|owners|hosts|live|mail|stops|views)\//; // emails and routing data: never served

const HEADERS = {
  "x-robots-tag": "noindex, nofollow, noarchive", // demos must never show up in search results
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
  "strict-transport-security": "max-age=31536000",
};

function notFound() {
  return new Response("<!doctype html><meta charset=utf-8><title>Ikke fundet</title><p style=\"font:18px system-ui;margin:3rem\">Denne side findes ikke længere.</p>",
    { status: 404, headers: { ...HEADERS, "content-type": "text/html; charset=utf-8" } });
}

// --- outreach email: the stop link ---------------------------------------------
const STOP = /^\/stop\/([a-f0-9]{24})\/?$/;
const BOT = /bot|crawl|spider|preview|scan|facebookexternalhit|python|curl|wget|salesagent/i;

async function stop(request, env, token) {
  if (!(await env.DEMOS.head(`mail/${token}`))) return notFound(); // only links from an email we sent
  // a GET only shows the button: mail scanners open every link, and that must not count as an answer
  if (request.method !== "POST") {
    return page(200, "en", "No more emails?", `Press the button and Salonside will not write to you again.</p><form method="post"><button style="font:inherit;padding:.8rem 1.4rem">Stop emails</button></form><p>`);
  }
  await env.DEMOS.put(`stops/${token}`, new Date().toISOString());
  return page(200, "en", "Done", "You will not get any more emails from Salonside.");
}

const MARK = /^\/queue\/([a-f0-9]{24})\/sent$/;
const KINDS = ["dm", "followup", "replied", "skip", "photos"];

async function mark(request, env, key) {
  // only a key whose DM list exists may write, so the bucket can't be filled from outside
  if (!(await env.DEMOS.head(`queue/${key}/index.html`))) return notFound();
  const { handle, kind } = await request.json().catch(() => ({}));
  if (typeof handle !== "string" || !/^[a-z0-9._]{1,30}$/.test(handle) || !KINDS.includes(kind)) {
    return new Response("Bad request", { status: 400 });
  }
  await env.DEMOS.put(`queue/${key}/sent/${handle}/${kind}`, new Date().toISOString());
  return new Response(null, { status: 204 });
}

// Pause and Resume on the private email report: stored next to it, read by `salesagent mail-daily` before every email
const MAIL_BUTTON = /^\/queue\/([a-f0-9]{24})\/mail$/;

async function mailButton(request, env, key) {
  if (!(await env.DEMOS.head(`queue/${key}/email.html`))) return notFound(); // only for a report that exists
  const { action } = (await request.json().catch(() => null)) ?? {};
  if (!["pause", "resume"].includes(action)) return new Response("Bad request", { status: 400 });
  const at = new Date().toISOString();
  await env.DEMOS.put(`queue/${key}/mail-button.json`, JSON.stringify({ action, at }),
    { httpMetadata: { contentType: "application/json", cacheControl: "no-store" } });
  return Response.json({ action, at }, { headers: { "cache-control": "no-store" } });
}

const REQUEST_CAP = 300; // flood guard: stop taking requests while this many are waiting to be read

function page(status, lang, title, text) {
  const back = lang === "en" ? "Back to the front page" : "Tilbage til forsiden";
  const html = `<!doctype html><html lang="${lang}"><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>${title}</title>`
    + `<body style="margin:0;background:#f6f2ec;color:#1d1a17;font:18px/1.6 system-ui,sans-serif"><main style="max-width:36rem;margin:0 auto;padding:3rem 1.5rem">`
    + `<h1 style="font:400 2rem/1.2 Georgia,serif">${title}</h1><p>${text}</p><p><a href="${lang === "en" ? "/en/" : "/"}" style="color:inherit">${back}</a></p></main>`;
  return new Response(html, { status, headers: { ...HEADERS, "content-type": "text/html; charset=utf-8" } });
}

const TEXT = {
  da: {
    thanks: ["Tak!", "Vi laver dit udkast og sender dig linket i en DM på Instagram inden for 1–2 hverdage."],
    missing: ["Noget mangler", "Skriv salonens navn og dit Instagram-brugernavn (fx @dinsalon), og tjek mailadressen. Gå tilbage og prøv igen."],
    full: ["Prøv igen senere", "Vi har mange forespørgsler lige nu. Prøv igen i morgen, eller skriv til kontakt@salonside.dk."],
  },
  en: {
    thanks: ["Thank you!", "We'll make your draft and send you the link in a DM on Instagram within 1–2 working days."],
    missing: ["Something is missing", "Write the salon's name and your Instagram username (e.g. @yoursalon), and check the email address. Go back and try again."],
    full: ["Please try again later", "We have a lot of requests right now. Try again tomorrow, or write to kontakt@salonside.dk."],
  },
};

async function demoRequest(request, env) {
  const form = await request.formData().catch(() => null);
  const field = (k, max) => String(form?.get(k) ?? "").trim().slice(0, max);
  const lang = field("lang", 2) === "en" ? "en" : "da";
  const t = TEXT[lang];
  const thanks = () => page(200, lang, ...t.thanks);
  if (form && field("website", 200)) return thanks(); // honeypot: hidden field only bots fill in
  const name = field("name", 80);
  const ig = field("instagram", 200).toLowerCase().replace(/^https?:\/\/(www\.)?instagram\.com\//, "").replace(/^@/, "").replace(/[/?#].*$/, "");
  const email = field("email", 120);
  if (!name || !/^[a-z0-9._]{1,30}$/.test(ig) || (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email))) {
    return page(400, lang, ...t.missing);
  }
  const waiting = await env.DEMOS.list({ prefix: "requests/", limit: REQUEST_CAP });
  if (waiting.objects.length >= REQUEST_CAP) {
    return page(503, lang, ...t.full);
  }
  await env.DEMOS.put(`requests/${Date.now()}-${ig}.json`,
    JSON.stringify({ name, instagram: ig, email, lang, at: new Date().toISOString() }),
    { httpMetadata: { contentType: "application/json" } });
  return thanks();
}

const BOOK = /^\/book\/([a-z0-9-]{1,60})$/;
const BOOK_CAP = 30; // emails per site per day: keeps a spam run from using up the daily send quota
const CORS = { "access-control-allow-origin": "*" }; // the form lives on the owner's own domain

const MAIL = {
  da: {
    subject: (r) => `Ny bookingforespørgsel: ${r.name}, ${r.date} ${r.time}`,
    intro: "Ny bookingforespørgsel fra din hjemmeside.",
    labels: ["Behandling", "Dato", "Tid", "Navn", "Telefon", "Besked"],
    any: "Ikke valgt",
    outro: (r) => `Ring eller skriv til ${r.name} for at bekræfte tiden. Kunden har ikke fået nogen bekræftelse endnu.`,
  },
  en: {
    subject: (r) => `New booking request: ${r.name}, ${r.date} ${r.time}`,
    intro: "New booking request from your website.",
    labels: ["Service", "Date", "Time", "Name", "Phone", "Note"],
    any: "Not chosen",
    outro: (r) => `Call or text ${r.name} to confirm the time. The client has not had a confirmation yet.`,
  },
};

async function booking(request, env, slug) {
  const reply = (status) => new Response(null, { status, headers: CORS });
  const owner = await (await env.DEMOS.get(`owners/${slug}.json`))?.json().catch(() => null);
  if (!owner?.email) return reply(404); // only sold sites with an owner address take bookings
  const form = await request.formData().catch(() => null);
  const line = (k, max) => String(form?.get(k) ?? "").replace(/\s+/g, " ").trim().slice(0, max); // one line: no header tricks
  if (!form || line("company", 200)) return reply(204); // honeypot: hidden field only bots fill in
  const r = { service: line("service", 100), barber: line("barber", 60), date: line("date", 10), time: line("time", 30), name: line("name", 80),
    phone: line("phone", 30), note: String(form.get("note") ?? "").trim().slice(0, 1000) };
  if (!r.name || !/^[\d +()./-]{6,30}$/.test(r.phone) || !/^\d{4}-\d{2}-\d{2}$/.test(r.date) || !r.time) return reply(400);

  const day = new Date().toISOString().slice(0, 10);
  const countKey = `owners/${slug}.count`;
  const count = await (await env.DEMOS.get(countKey))?.json().catch(() => null);
  const n = count?.day === day ? count.n : 0;
  if (n >= BOOK_CAP) return reply(429);

  const t = MAIL[owner.lang === "en" ? "en" : "da"];
  const [y, m, d] = r.date.split("-");
  const shown = { ...r, date: owner.lang === "en" ? `${d}/${m}/${y}` : `${d}.${m}.${y}` };
  const rows = [r.service || t.any, shown.date, r.time, r.name, r.phone, r.note || "-"];
  const text = [t.intro, "", ...t.labels.map((l, i) => `${l}: ${rows[i]}`), ...(r.barber ? [`Barber: ${r.barber}`] : []), "", t.outro(r), "", "Salonside"].join("\n");
  try {
    await env.EMAIL.send({ to: owner.email, from: { email: "booking@salonside.dk", name: "Salonside booking" },
      subject: t.subject(shown), text });
  } catch (e) {
    console.log("booking mail failed", slug, String(e?.code || e?.message || e)); // no client data in the log
    return reply(502); // the form shows its error text, so the client knows to call instead
  }
  await env.DEMOS.put(countKey, JSON.stringify({ day, n: n + 1 }));
  return reply(204);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const m = url.pathname.match(MARK);
    if (request.method === "POST" && m) return mark(request, env, m[1]);
    const p = url.pathname.match(MAIL_BUTTON);
    if (request.method === "POST" && p) return mailButton(request, env, p[1]);
    if (request.method === "POST" && url.pathname === "/demo") return demoRequest(request, env);
    const s = url.pathname.match(STOP);
    if (s && ["GET", "POST"].includes(request.method)) return stop(request, env, s[1]);
    const b = url.pathname.match(BOOK);
    if (request.method === "POST" && b) return booking(request, env, b[1]);
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method not allowed", { status: 405, headers: { allow: "GET, HEAD" } });
    }
    let key = decodeURIComponent(url.pathname).replace(/^\/+/, "");
    let own = null; // a customer's own domain: its folder in the bucket
    if (!OUR_HOSTS.includes(url.hostname)) {
      own = await (await env.DEMOS.get(`hosts/${url.hostname}`))?.text();
      if (!own) return notFound();
    }
    if (!own && (!key || key === "en/")) {
      // the company page is the one page search engines may show, so no noindex here
      const { "x-robots-tag": _, ...headers } = HEADERS;
      return new Response(request.method === "HEAD" ? null : key ? HOME_EN : HOME,
        { headers: { ...headers, "content-type": "text/html; charset=utf-8", "cache-control": "public, max-age=300" } });
    }
    if (!own && key === "en/privacy/") {
      if (!env.LEGAL_NAME || !env.POSTAL_ADDRESS) return notFound(); // set in wrangler.toml before emailing starts
      const esc = (v) => v.replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
      return new Response(PRIVACY.replaceAll("{{NAME}}", () => esc(env.LEGAL_NAME)).replaceAll("{{ADDRESS}}", () => esc(env.POSTAL_ADDRESS)),
        { headers: { ...HEADERS, "content-type": "text/html; charset=utf-8", "cache-control": "public, max-age=300" } });
    }
    if (key.includes("..") || PRIVATE.test(key)) return notFound();
    const last = key.split("/").pop();
    if (last && !last.includes(".")) return Response.redirect(`${url.origin}${url.pathname}/${url.search}`, 301);
    if (key.endsWith("/") || !key) key += "index.html";
    if (own) key = `${own}/${key}`;

    const obj = await env.DEMOS.get(key);
    if (!obj) return notFound();
    const headers = new Headers(HEADERS);
    // sold sites should be found on Google; demos never
    const slug = key.split("/")[0];
    const sold = own || (await env.DEMOS.head(`live/${slug}`));
    if (sold) headers.delete("x-robots-tag");
    else if (request.method === "GET" && key === `${slug}/index.html` && !BOT.test(request.headers.get("user-agent") || "bot")) {
      ctx.waitUntil(env.DEMOS.put(`views/${slug}`, "1").catch(() => {})); // a failed count must never break the page
    }
    obj.writeHttpMetadata(headers); // content type and cache time set at upload
    headers.set("etag", obj.httpEtag);
    return new Response(request.method === "HEAD" ? null : obj.body, { headers });
  },
};
