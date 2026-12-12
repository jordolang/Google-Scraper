// Run with `node --test` from this folder. Expected signatures come from the
// Python side (tracking.event_signature), so the two can't drift apart.

import assert from "node:assert/strict";
import { test } from "node:test";

process.env.UNSUBSCRIBE_SECRET = "k1";
const { default: track, eventSignature, validEvent } = await import("../api/track.js");
const { default: audit, validAudit, renderAudit } = await import("../api/audit.js");

const M = "abcdef0123456789";
const OPEN = "c4b1c2a83239eb304a0799ce7c0ad05c";
const TARGET = "https://example.com/a?b=1";
const CLICK = "0154001ab6903b38e45f9d7d221d67c6";
const AUDIT_ID = "0011223344556677";
const AUDIT = "16b1069e3d6d4a25c2b70331700b150e";

function fakeRes() {
  return {
    statusCode: 200, headers: {}, body: "",
    setHeader(k, v) { this.headers[k.toLowerCase()] = v; },
    end(text = "") { this.body = text; },
  };
}

test("signatures match the desktop app", () => {
  assert.equal(eventSignature("k1", "open", M), OPEN);
  assert.equal(eventSignature("k1", "click", M, TARGET), CLICK);
  assert.equal(eventSignature("k1", "audit", M, AUDIT_ID), AUDIT);
  assert.ok(validEvent("k1", "open", M, "", OPEN));
  assert.ok(!validEvent("k1", "open", M, "", OPEN.replace(/.$/, "0")));
  assert.ok(!validEvent("", "open", M, "", OPEN));
  assert.ok(validAudit("k1", AUDIT_ID, M, AUDIT));
});

test("an open records an event and always returns the image", async () => {
  const stored = [];
  const res = fakeRes();
  await track({ url: `/api/track?e=open&m=${M}&s=${OPEN}` }, res,
    async (path) => stored.push(path));
  assert.equal(res.headers["content-type"], "image/gif");
  assert.match(stored[0], new RegExp(`^events/${M}/open/\\d+-[0-9a-f]+\\.json$`));

  const bad = fakeRes();
  const none = [];
  await track({ url: `/api/track?e=open&m=${M}&s=0000` }, bad, async (p) => none.push(p));
  assert.equal(bad.headers["content-type"], "image/gif");
  assert.equal(none.length, 0);
});

test("a click records and forwards only to the signed address", async () => {
  const stored = [];
  const res = fakeRes();
  const u = encodeURIComponent(TARGET);
  await track({ url: `/api/track?e=click&m=${M}&u=${u}&k=${CLICK}` }, res,
    async (path) => stored.push(path));
  assert.equal(res.statusCode, 302);
  assert.equal(res.headers.location, TARGET);
  assert.match(stored[0], /\/click\//);

  const evil = fakeRes();
  await track({ url: `/api/track?e=click&m=${M}&u=${encodeURIComponent("https://evil.example")}&k=${CLICK}` },
    evil, async () => {});
  assert.equal(evil.statusCode, 400);
});

test("a recording failure still forwards the click", async () => {
  const res = fakeRes();
  await track({ url: `/api/track?e=click&m=${M}&u=${encodeURIComponent(TARGET)}&k=${CLICK}` },
    res, async () => { throw new Error("blob down"); });
  assert.equal(res.statusCode, 302);
});

test("the audit page renders and records a view", async () => {
  const stored = [];
  const res = fakeRes();
  await audit({ url: `/api/audit?a=${AUDIT_ID}&m=${M}&s=${AUDIT}` }, res, {
    load: async () => ({ business: "Acme <Roofing>", score: 42, grade: "Weak",
      website: "acme.com", generated: "2026-12-12",
      checks: [{ name: "Works on phones", passed: false, points: 0, of: 15,
        detail: "No mobile layout", why: "Most searches are on phones" }] }),
    record: async (path) => stored.push(path),
  });
  assert.equal(res.statusCode, 200);
  assert.match(res.body, /Acme &lt;Roofing&gt;/);
  assert.match(res.body, />42</);
  assert.match(stored[0], /\/audit\//);

  const bad = fakeRes();
  await audit({ url: `/api/audit?a=${AUDIT_ID}&m=${M}&s=dead` }, bad, {});
  assert.equal(bad.statusCode, 400);
  assert.match(renderAudit({ checks: [] }), /out of 100/);
});
