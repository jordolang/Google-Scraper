// Open and click tracking for outreach email.
//
// The desktop app gives every email a random token `m` and signs each link
// with UNSUBSCRIBE_SECRET (the same secret the unsubscribe links use):
//
//   /api/track?e=open&m=<token>&s=<sig>                 1×1 image in the email
//   /api/track?e=click&m=<token>&u=<url>&k=<sig>        every link in the email
//
// A valid request stores an empty marker at events/<token>/<kind>/<ms>-<rand>.json
// in the Blob store; the app lists that folder to count opens and clicks.
// Click links only forward to the exact URL that was signed, so this can never
// be used as an open redirect. Recording problems never break the email: the
// image is still returned and the click still forwards.

import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import { put } from "@vercel/blob";

const SIGNATURE_LENGTH = 32;
const PIXEL = Buffer.from(
  "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7", "base64");

export function eventSignature(secret, kind, token, extra = "") {
  return createHmac("sha256", secret)
    .update(`${kind}:${token}:${extra}`)
    .digest("hex")
    .slice(0, SIGNATURE_LENGTH);
}

export function validEvent(secret, kind, token, extra, given) {
  if (!secret || !/^[0-9a-f]{8,64}$/.test(token || "")) return false;
  if (!/^[0-9a-f]+$/.test(given || "")) return false;
  const expected = Buffer.from(eventSignature(secret, kind, token, extra));
  const supplied = Buffer.from(given);
  return expected.length === supplied.length && timingSafeEqual(expected, supplied);
}

export async function recordEvent(record, token, kind) {
  const name = `events/${token}/${kind}/${Date.now()}-${randomBytes(3).toString("hex")}.json`;
  try {
    await record(name, "{}", {
      access: "public",
      contentType: "application/json",
      addRandomSuffix: false,
      allowOverwrite: true,
    });
    return true;
  } catch (error) {
    console.error("could not record event", error);
    return false;
  }
}

function sendPixel(res) {
  res.statusCode = 200;
  res.setHeader("Content-Type", "image/gif");
  res.setHeader("Content-Length", PIXEL.length);
  res.end(PIXEL);
}

export function signingSecret() {
  return globalThis.process?.env?.UNSUBSCRIBE_SECRET || "";
}

export default async function handler(req, res, record = put) {
  const url = new URL(req.url, "https://localhost");
  const kind = url.searchParams.get("e") || "";
  const token = (url.searchParams.get("m") || "").toLowerCase();
  const secret = signingSecret();

  if (kind === "open") {
    const sig = (url.searchParams.get("s") || "").toLowerCase();
    if (validEvent(secret, "open", token, "", sig)) {
      await recordEvent(record, token, "open");
    }
    return sendPixel(res);
  }

  if (kind === "click") {
    const target = url.searchParams.get("u") || "";
    const sig = (url.searchParams.get("k") || "").toLowerCase();
    if (!/^https?:\/\//i.test(target) || !validEvent(secret, "click", token, target, sig)) {
      res.statusCode = 400;
      res.setHeader("Content-Type", "text/plain; charset=utf-8");
      return res.end("This link is incomplete.\n");
    }
    await recordEvent(record, token, "click");
    res.statusCode = 302;
    res.setHeader("Location", target);
    return res.end();
  }

  res.statusCode = 400;
  res.setHeader("Content-Type", "text/plain; charset=utf-8");
  return res.end("Unknown event.\n");
}
