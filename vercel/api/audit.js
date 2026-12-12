// The free website check an outreach email links to.
//
//   /api/audit?a=<audit id>&m=<email token>&s=<sig>
//
// The desktop app uploads the check's results to audits/<id>.json in the Blob
// store and signs the link with UNSUBSCRIBE_SECRET. This page reads that file,
// renders the report, and records an `audit` view for the email it came from —
// a strong sign the business is interested.

import { timingSafeEqual } from "node:crypto";
import { head, put } from "@vercel/blob";
import { eventSignature, recordEvent, signingSecret } from "./track.js";

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

export function validAudit(secret, auditId, token, given) {
  if (!secret || !/^[0-9a-f]{8,64}$/.test(auditId || "")) return false;
  if (token && !/^[0-9a-f]{8,64}$/.test(token)) return false;
  if (!/^[0-9a-f]+$/.test(given || "")) return false;
  const expected = Buffer.from(eventSignature(secret, "audit", token || "", auditId));
  const supplied = Buffer.from(given);
  return expected.length === supplied.length && timingSafeEqual(expected, supplied);
}

export function renderAudit(data) {
  const score = Number(data.score) || 0;
  const colour = score >= 80 ? "#16a34a" : score >= 60 ? "#ca8a04" : "#dc2626";
  const rows = (data.checks || []).map((check) => {
    const tint = check.passed ? "#16a34a" : "#dc2626";
    const why = !check.passed && check.why ? `<div class="w">${escapeHtml(check.why)}</div>` : "";
    return `<tr><td style="color:${tint};font-weight:700;width:28px">${check.passed ? "✓" : "✗"}</td>` +
      `<td><strong>${escapeHtml(check.name)}</strong><div class="d">${escapeHtml(check.detail)}</div>${why}</td>` +
      `<td class="p">${Number(check.points) || 0}/${Number(check.of) || 0}</td></tr>`;
  }).join("");
  const contact = data.sender_email
    ? `<p class="cta">Questions? Reply to the email, or write to <a href="mailto:${escapeHtml(data.sender_email)}">${escapeHtml(data.sender_name || data.sender_email)}</a>.</p>`
    : "";
  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Website check — ${escapeHtml(data.business)}</title>
<style>body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;max-width:40rem;
margin:6vh auto;padding:0 1rem;color:#1f2937;line-height:1.5}h1{font-size:1.5rem;margin:0}
.sub{color:#6b7280;margin:.25rem 0 1.5rem}.score{display:flex;align-items:center;gap:1rem;margin-bottom:1.5rem}
.ring{width:96px;height:96px;border-radius:50%;border:8px solid ${colour};display:flex;align-items:center;
justify-content:center;font-size:1.8rem;font-weight:800;color:${colour}}table{width:100%;border-collapse:collapse}
td{padding:.7rem .4rem;border-top:1px solid #e5e7eb;vertical-align:top}.d{color:#4b5563;font-size:.92rem}
.w{color:#9a3412;font-size:.88rem;margin-top:.2rem}.p{text-align:right;color:#6b7280;white-space:nowrap}
.cta{margin-top:1.5rem;padding:1rem;background:#f3f4f6;border-radius:10px}</style></head><body>
<h1>Website check for ${escapeHtml(data.business)}</h1>
<p class="sub">${escapeHtml(data.website || "No website found")} · ${escapeHtml(data.generated)}</p>
<div class="score"><div class="ring">${score}</div><div><strong>${escapeHtml(data.grade)}</strong>
<div class="d">out of 100, from ${(data.checks || []).length} checks customers notice</div></div></div>
<table>${rows}</table>${contact}</body></html>`;
}

function page(res, status, body) {
  res.statusCode = status;
  res.setHeader("Content-Type", "text/html; charset=utf-8");
  res.end(body);
}

async function loadAudit(auditId) {
  const blob = await head(`audits/${auditId}.json`);
  const response = await fetch(blob.url, { cache: "no-store" });
  if (!response.ok) throw new Error(`blob fetch ${response.status}`);
  return response.json();
}

export default async function handler(req, res, deps = {}) {
  const load = deps.load || loadAudit;
  const record = deps.record || put;
  const url = new URL(req.url, "https://localhost");
  const auditId = (url.searchParams.get("a") || "").toLowerCase();
  const token = (url.searchParams.get("m") || "").toLowerCase();
  const sig = (url.searchParams.get("s") || "").toLowerCase();
  if (!validAudit(signingSecret(), auditId, token, sig)) {
    return page(res, 400, "<!doctype html><p>This report link is incomplete.</p>");
  }
  let data;
  try {
    data = await load(auditId);
  } catch (error) {
    console.error("could not load audit", error);
    return page(res, 404, "<!doctype html><p>This report is no longer available.</p>");
  }
  if (token) await recordEvent(record, token, "audit");
  return page(res, 200, renderAudit(data));
}
