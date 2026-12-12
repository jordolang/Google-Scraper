# Signing and notarising the Mac app

With these secrets in place, every Mac release is signed with your Developer ID
Application certificate, built with the hardened runtime, notarised by Apple,
and stapled (both the `.app` and the `.dmg`). People who download it just open
it, with no "Apple could not verify" warning and no trip to Privacy & Security.

Without the secrets, the build still works and produces the same ad-hoc signed
app as before. Nothing breaks if you add them later, or remove them.

You do this once. It takes about 15 minutes. **Put every value into GitHub's
settings page (step 3). Never paste them into a chat, an issue or a commit.**

---

## 1. Create the Developer ID Application certificate and export it as a .p12

Only the **Account Holder** of the Apple Developer account can create a
Developer ID certificate. Do this on your Mac.

1. Open **Keychain Access** (Applications → Utilities).
2. In the menu bar choose **Keychain Access → Certificate Assistant → Request a
   Certificate From a Certificate Authority…**
3. Enter your email and your name as the Common Name, leave CA Email empty,
   choose **Saved to disk**, click **Continue**, and save
   `CertificateSigningRequest.certSigningRequest` to the Desktop.
4. Go to <https://developer.apple.com/account/resources/certificates/add> and
   sign in.
5. Under **Software**, pick **Developer ID Application** and click **Continue**.
6. Choose the **G2 Sub-CA (Xcode 11.4.1 or later)** profile type, upload the
   `.certSigningRequest` file from step 3, and click **Continue**.
7. Click **Download**, then double-click the downloaded
   `developerID_application.cer`. It is added to your **login** keychain.
8. In Keychain Access, select the **login** keychain and the **My
   Certificates** tab. Find **Developer ID Application: Your Name (TEAMID)**
   and click the ▸ arrow next to it. A private key must appear underneath; if
   not, the request in step 3 was made on another Mac, so start again there.
9. Right-click the certificate (the row itself, not the key) → **Export
   "Developer ID Application: …"**. Choose the format **Personal Information
   Exchange (.p12)**, save it to the Desktop as `DeveloperID.p12`, and set a
   strong password when asked. You will need that password in step 3.
10. Open **Terminal** and run this, which copies the file to the clipboard as
    text:

    ```
    base64 -i ~/Desktop/DeveloperID.p12 | pbcopy
    ```

    Go straight to step 3 and paste it into the `MACOS_CERTIFICATE_P12_BASE64`
    secret.

(If you have Xcode, **Xcode → Settings → Accounts → Manage Certificates → + →
Developer ID Application** creates the certificate and key in one go; then
continue from step 8.)

## 2. Create the notarisation credentials

Use **one** of these two. The API key is recommended: it is not tied to your
Apple ID password and you can revoke it on its own.

### Option A (recommended): App Store Connect API key

1. Go to <https://appstoreconnect.apple.com/access/integrations/api> (Users and
   Access → **Integrations** → **App Store Connect API**). The first time,
   click **Request Access** and accept the terms.
2. Under **Team Keys**, click **+** (Generate API Key).
3. Name it `GitHub notarization`, set **Access** to **Developer**, and click
   **Generate**.
4. Note the **Issuer ID** shown above the list of keys, and the **Key ID** in
   the new key's row.
5. Click **Download** on the new key. It saves `AuthKey_XXXXXXXXXX.p8`. Apple
   lets you download it **only once**, so keep a copy somewhere safe, such as
   your password manager.
6. To copy its contents for step 3, run in Terminal (with your file's name):

   ```
   pbcopy < ~/Downloads/AuthKey_XXXXXXXXXX.p8
   ```

### Option B: app-specific password

1. Go to <https://account.apple.com> → **Sign-In and Security** →
   **App-Specific Passwords** → **+**. Name it `GitHub notarization` and copy
   the password it shows (format `abcd-efgh-ijkl-mnop`).
2. Find your **Team ID**: <https://developer.apple.com/account> →
   **Membership details** → **Team ID** (10 characters). It is also the part in
   brackets in the certificate's name.

## 3. Add the repository secrets on GitHub

1. Open <https://github.com/jordolang/Google-Scraper/settings/secrets/actions>.
2. For each row below, click **New repository secret**, type the **Name**
   exactly as shown, paste the value, and click **Add secret**.

Always add these two:

| Name | Value |
| --- | --- |
| `MACOS_CERTIFICATE_P12_BASE64` | The text copied in step 1.10 |
| `MACOS_CERTIFICATE_PASSWORD` | The password you set when exporting the .p12 |

Then the three for the option you chose in step 2.

Option A, API key:

| Name | Value |
| --- | --- |
| `APPLE_API_KEY` | The whole contents of the `.p8` file, including the `-----BEGIN PRIVATE KEY-----` and `-----END PRIVATE KEY-----` lines |
| `APPLE_API_KEY_ID` | The Key ID, e.g. `2X9R4HXF34` |
| `APPLE_API_ISSUER_ID` | The Issuer ID, e.g. `57246542-96fe-1a63-e053-0824d011072a` |

Option B, Apple ID:

| Name | Value |
| --- | --- |
| `APPLE_ID` | The email of your Apple Developer account |
| `APPLE_APP_PASSWORD` | The app-specific password |
| `APPLE_TEAM_ID` | Your 10-character Team ID |

When you are done, delete `DeveloperID.p12` and the `.certSigningRequest` from
the Desktop. Keep the backup of the `.p8` from step 2A.

## What the build does with them

`.github/workflows/macos-build.yml`, on each Mac runner:

1. Imports the certificate into a temporary keychain (deleted at the end).
2. Re-signs the bundled Chromium and chromedriver with your Developer ID and
   the hardened runtime (`packaging/macos_sign.py payload`), because Apple's
   notary service checks the binaries inside the app's browser archive too.
3. Builds the app with PyInstaller, which signs every library it collects and
   the executable with the same identity and the hardened runtime
   (`packaging/entitlements/app.plist`).
4. Signs the finished bundle, runs the launch self-test, then sends the app to
   Apple and staples the ticket to it.
5. Builds the `.dmg` (without the "Open Anyway" steps), signs it, notarises it
   and staples it.
6. Checks with `spctl` that Gatekeeper accepts the `.dmg` and the app, and
   fails the build if it does not.

Notarising happens on release builds and on manual runs (**Actions → macOS App
→ Run workflow**). Pull request builds are never signed, so code in a pull
request can't use your certificate. If only the certificate secrets are set, releases are signed but not
notarised, and the run shows a warning saying which secrets are missing.

## Checking a download yourself

On any Mac, after downloading the `.dmg`:

```
spctl -a -vvv -t open --context context:primary-signature LocalLeadScraperPro-macos-apple-silicon.dmg
xcrun stapler validate LocalLeadScraperPro-macos-apple-silicon.dmg
```

The first should say `accepted` and `source=Notarized Developer ID`.

## Renewing

A Developer ID certificate lasts five years. When it expires, repeat step 1 and
replace the two `MACOS_CERTIFICATE_*` secrets. Apps signed before expiry keep
working, because notarisation timestamps them.
