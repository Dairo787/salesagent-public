// node worker/test.mjs : the Worker's own code against a bucket in memory
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const src = new URL("./src/", import.meta.url);
const code = fs.readFileSync(new URL("index.js", src), "utf8").replace(/^import (\w+) from "\.\/([\w.]+)";.*$/gm,
  (_, name, file) => `const ${name} = ${JSON.stringify(fs.readFileSync(new URL(file, src), "utf8"))};`);
const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "worker-")), "index.mjs");
fs.writeFileSync(file, code);
const worker = (await import(file)).default;

const store = new Map([["nora-hair/index.html", "<h1>Nora</h1>"], ["sold/index.html", "x"], ["live/sold", "1"], ["mail/" + "a".repeat(24), "1"]]);
const obj = (v) => v === undefined ? null : { body: v, httpEtag: '"1"', writeHttpMetadata() {}, text: async () => v, json: async () => JSON.parse(v) };
const env = { DEMOS: { get: async (k) => obj(store.get(k)), head: async (k) => obj(store.get(k)), put: async (k, v) => void store.set(k, v) } };
const get = async (path, init = {}, e = env) => {
  const jobs = [];
  const r = await worker.fetch(new Request("https://salonside.dk" + path, { headers: { "user-agent": "Mozilla/5.0 (iPhone) Instagram 361.0" }, ...init }),
    e, { waitUntil: (p) => jobs.push(p) });
  await Promise.all(jobs);
  return r;
};
const good = "/stop/" + "a".repeat(24), unknown = "/stop/" + "b".repeat(24);

// demos: same address, still hidden from search, opening is counted without data about the visitor
let r = await get("/nora-hair/");
assert.equal(r.status, 200); assert.match(r.headers.get("x-robots-tag"), /noindex/); assert.equal(store.get("views/nora-hair"), "1");
assert.equal((await get("/nora-hair/?igsh=abc&utm_source=ig")).status, 200); // Instagram adds these to links
assert.equal((await get("/nora-hair", { redirect: "manual" })).status, 301);
await get("/sold/"); assert.ok(!store.has("views/sold"));
store.delete("views/nora-hair");
await get("/nora-hair/", { headers: { "user-agent": "facebookexternalhit/1.1" } }); assert.ok(!store.has("views/nora-hair"));
r = await get("/nora-hair/", {}, { DEMOS: { ...env.DEMOS, put: async () => { throw new Error("quota"); } } }); assert.equal(r.status, 200);
// stop link: a scanner's GET changes nothing, the button does, and a made-up link writes nothing
r = await get(good); assert.equal(r.status, 200); assert.ok(!store.has(good.slice(1).replace("stop/", "stops/")));
r = await get(good, { method: "POST" }); assert.equal(r.status, 200); assert.ok(store.has("stops/" + "a".repeat(24)));
assert.equal((await get(unknown, { method: "POST" })).status, 404); assert.ok(!store.has("stops/" + "b".repeat(24)));
// private data is never served
for (const p of ["/mail/" + "a".repeat(24) + "/", "/stops/x.json", "/views/nora-hair.txt", "/owners/x.json", "/requests/x.json"]) assert.equal((await get(p)).status, 404, p);
// pause and resume from the phone: only next to a report that exists, only those two words, and the page can read it back
const list = "/queue/" + "c".repeat(24), press = (path, body) => get(path, { method: "POST", body });
assert.equal((await press(list + "/mail", '{"action":"pause"}')).status, 404); assert.ok(!store.has(list.slice(1) + "/mail-button.json"));
store.set(list.slice(1) + "/email.html", "report");
for (const bad of ['{"action":"send"}', "null", "x"]) assert.equal((await press(list + "/mail", bad)).status, 400, bad);
r = await press(list + "/mail", '{"action":"pause"}'); assert.equal(r.status, 200); assert.equal((await r.json()).action, "pause");
r = await get(list + "/mail-button.json"); assert.equal(r.status, 200); assert.ok(Date.parse((await r.json()).at));
// privacy page only with the owner's details
assert.equal((await get("/en/privacy/")).status, 404);
r = await get("/en/privacy/", {}, { ...env, LEGAL_NAME: "Salon & Side", POSTAL_ADDRESS: "Example Street 1" });
const text = await r.text(); assert.ok(text.includes("Salon &#38; Side") && text.includes("Example Street 1") && !text.includes("{{"));
assert.equal((await get("/en/")).status, 200); assert.equal((await get("/")).status, 200);
// a booking request: the chosen barber is in the owner's email, and only when there is one
store.set("owners/harbour.json", '{"email":"o@example.com","lang":"en"}');
const sent = [], mailEnv = { ...env, EMAIL: { send: async (m) => void sent.push(m.text) } };
const ask = (more) => get("/book/harbour", { method: "POST", body: new URLSearchParams({ service: "Skin fade", date: "2027-02-01", time: "10:00", name: "Jo", phone: "12345678", ...more }) }, mailEnv);
assert.equal((await ask({ barber: "Ali\nBcc: x" })).status, 204); assert.match(sent[0], /^Barber: Ali Bcc: x$/m);
assert.equal((await ask({})).status, 204); assert.ok(!sent[1].includes("Barber"));
console.log("worker ok");
