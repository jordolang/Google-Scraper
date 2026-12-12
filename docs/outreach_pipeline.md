# Lead Pipeline, follow-ups, tracking and scheduled sending

What the app now does after a search, and the few things to switch on.

| Feature | Where | Needs |
|---|---|---|
| Lead database: every business you find is remembered across searches; anyone already emailed, replied, bounced or unsubscribed is never emailed again | Automatic. See it on **Lead Pipeline** | Nothing |
| Batch searches: several zips or cities in one run | Dashboard → Location (`43215; 43004`, or **Batch…** for one per line) | Nothing |
| Website score (0–100) and a free audit report | Dashboard → **Score Websites** | Optional `PAGESPEED_API_KEY` |
| Lead score and smart sorting (Hot / Warm / Cool) | Dashboard sort box, Email Campaigns recipients | Nothing |
| Follow-ups that stop on reply | Lead Pipeline → **Send Due Follow-ups Now** or Autopilot | Inbox (IMAP) access for replies |
| Open, click and report-view tracking | Lead Pipeline → **Update Opens & Clicks** | The unsubscribe site redeployed (step 1) |
| Daily cap, warm-up and sending hours | Settings → Follow-ups, Replies & Sending Schedule; Email Campaigns → **Schedule** | Nothing |

## Step 1 — Redeploy the Vercel site (tracking and audit reports)

The site you set up for unsubscribes (`docs/unsubscribe.md`) now also serves
`/api/track` (opens and clicks) and `/api/audit` (the free website report). It
uses the same `UNSUBSCRIBE_SECRET` and Blob store, so there is nothing new to
configure.

1. Once this change is merged into `main`, Vercel redeploys the project by
   itself if it was imported from GitHub. Open **vercel.com → your unsubscribe
   project → Deployments** and check the newest one says **Ready**.
2. If the project was not imported from GitHub: on that page press the **⋯**
   next to the latest deployment → **Redeploy**.
3. Check it: open `https://<your-site>/api/track?e=open&m=0000000000000000&s=x`
   in a browser. You should get a blank page (a 1×1 image), not a 404.

Until this is done the app still sends normally; tracked links and the report
link are simply left out.

## Step 2 — Let the app read replies (stops follow-ups automatically)

Replies are read with the **same app-specific password you already send with**,
read-only: nothing in the inbox is marked as read or moved.

1. Open **Settings → Follow-ups, Replies & Sending Schedule**.
2. **Inbox (IMAP) Server**: leave blank for iCloud, Gmail, Outlook, Yahoo,
   Fastmail and Zoho (worked out from your SMTP server). Otherwise enter your
   provider's IMAP host, e.g. `imap.example.com`.
3. **Inbox Username**: leave blank to use the SMTP username. For an iCloud
   custom domain this is the Apple ID that owns the domain.
4. Press **Test Inbox**. "Inbox connected" means it works. Then **Save Settings**.
5. Gmail only: Gmail settings → **See all settings → Forwarding and POP/IMAP →
   Enable IMAP**, and use a Google **App password** (myaccount.google.com →
   Security → 2-Step Verification → App passwords).
6. Sending through Resend? Resend cannot read your inbox, so fill in the IMAP
   server and username of the mailbox replies go to, and enter that mailbox's
   app password when the Lead Pipeline asks for it.

## Step 3 (optional) — Google PageSpeed key for more accurate site scores

Without a key, PageSpeed works but is rate limited; scores still come out,
just with "speed not measured" on some sites.

1. Go to **console.cloud.google.com → APIs & Services → Library**, search
   **PageSpeed Insights API**, press **Enable**.
2. **APIs & Services → Credentials → Create credentials → API key**. Copy it.
3. Add a line `PAGESPEED_API_KEY=<the key>` to the app's `.env` file (Settings
   → **Open Settings Folder** shows where it lives), then restart the app.

## Day to day

1. Search (several places at once if you like), tick businesses, **Score
   Websites**, then **Website Scraper** for emails.
2. On **Email Campaigns**, the recipients are sorted best lead first. Either
   **Send Emails** now (anything over today's limit can be queued), or
   **Schedule** to let them go out during your sending hours.
3. Open **Lead Pipeline** and tick **Autopilot**. While the app is open it
   checks for replies, updates opens and clicks, and sends due follow-ups and
   queued emails, never more than the day's cap.
4. Anyone who replies shows as **Replied** (blue). Call them, then mark them
   **Won** or **Not interested** with **Set Status**.

The default follow-ups go out 3 and 7 days after the first email, in the same
thread, and you can rewrite both on the Settings page. Warm-up starts a new
sending address at 15 a day and adds 10 a week up to your daily limit.
