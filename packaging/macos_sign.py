#!/usr/bin/env python3
"""Developer ID signing and notarisation for the Mac build.

Everything here is optional. With no ``MACOS_SIGNING_IDENTITY`` in the
environment the build stays ad-hoc signed, exactly as before; with one, every
piece of code the release ships is signed with that certificate and the
hardened runtime, which is what Apple's notary service requires.

    python packaging/macos_sign.py payload             # sign the bundled browser
    python packaging/macos_sign.py app  "dist/X.app"   # sign the app bundle
    python packaging/macos_sign.py file out.dmg        # sign a disk image
    python packaging/macos_sign.py notarize "dist/X.app"   # notarise + staple
    python packaging/macos_sign.py notarize out.dmg

Notarisation reads its credentials from the environment, one of:

* an App Store Connect API key: ``APPLE_API_KEY`` (the .p8 file's text),
  ``APPLE_API_KEY_ID`` and ``APPLE_API_ISSUER_ID``; or
* an Apple ID: ``APPLE_ID``, ``APPLE_APP_PASSWORD`` (app-specific) and
  ``APPLE_TEAM_ID``.

Why the browser needs its own pass: the payload is a zip inside the app, and
the notary service opens nested archives. The Chromium snapshot inside is only
ad-hoc signed, so left alone it would fail notarisation for the whole app.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENTITLEMENTS = ROOT / "entitlements"
APP_ENTITLEMENTS = ENTITLEMENTS / "app.plist"
BROWSER_ENTITLEMENTS = ENTITLEMENTS / "chromium.plist"
PAYLOAD = ROOT / "browser" / "browser-payload.zip"

IDENTITY_ENV = "MACOS_SIGNING_IDENTITY"

#: The first four bytes of a Mach-O file: thin 32/64-bit in either byte
#: order, and the fat (universal) headers.
MACHO_MAGIC = {
    b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca",
}

#: Directories codesign treats as one signed unit.
BUNDLE_SUFFIXES = (".app", ".framework", ".xpc", ".appex", ".bundle", ".plugin")


def identity() -> str:
    """The signing identity to use, or "" for an ad-hoc build."""
    return os.environ.get(IDENTITY_ENV, "").strip()


def is_macho(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    if head not in MACHO_MAGIC:
        return False
    if head == b"\xca\xfe\xba\xbe":
        # Java class files share the fat magic; a real fat header follows it
        # with a small architecture count, a class file with its version.
        with path.open("rb") as handle:
            handle.seek(4)
            count = int.from_bytes(handle.read(4), "big")
        return 0 < count < 32
    return True


def signing_order(root: Path) -> list:
    """Everything under ``root`` that needs a signature, innermost first.

    codesign seals a bundle over what is inside it, so the inside has to be
    signed first. Anything inside a bundle sits deeper in the tree than the
    bundle itself, which makes "deepest path first" the right order. Symlinks
    are skipped: they point at something that is signed in its own right.
    """
    if root.is_file() and not root.is_symlink():
        # A loose tool at the top of an archive, such as chromedriver.
        return [root] if is_macho(root) else []
    found = []
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        for name in dirs:
            path = here / name
            if not path.is_symlink() and name.endswith(BUNDLE_SUFFIXES):
                found.append(path)
        for name in files:
            path = here / name
            if not path.is_symlink() and is_macho(path):
                found.append(path)
    if root.name.endswith(BUNDLE_SUFFIXES) and root not in found:
        found.append(root)
    return sorted(found, key=lambda p: (len(p.parts), str(p)), reverse=True)


def codesign(path: Path, ident: str, entitlements: Path | None = None) -> None:
    command = ["codesign", "--force", "--timestamp", "--options", "runtime",
               "--sign", ident]
    if entitlements is not None:
        command += ["--entitlements", str(entitlements)]
    # A fixed tool name and an argument list (no shell); the identity comes
    # from the build's own keychain and the path from this script's walk.
    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
    subprocess.run(command + [str(path)], check=True)  # noqa: S603


def sign_tree(root: Path, ident: str, entitlements: Path) -> int:
    items = signing_order(root)
    for item in items:
        codesign(item, ident, entitlements)
    return len(items)


def verify(path: Path) -> None:
    subprocess.run(["codesign", "--verify", "--deep", "--strict",
                    "--verbose=2", str(path)], check=True)


def outermost_apps(root: Path) -> list:
    """The .app bundles under ``root`` that are not inside another bundle."""
    apps = []
    for app in root.rglob("*.app"):
        inner = app.relative_to(root).parts[:-1]
        if not any(part.endswith(BUNDLE_SUFFIXES) for part in inner):
            apps.append(app)
    return apps


# --------------------------------------------------------------------- payload

def sign_payload(payload: Path, ident: str) -> int:
    """Re-sign every binary in the browser payload with ``ident``.

    The payload is a zip of zips (see fetch_chromium.py). Each inner archive
    is unpacked with ditto, which keeps the symlinks a .app's frameworks are
    made of, signed inside-out, and packed again with ``zip -y`` so the
    symlinks and executable bits survive for gui/runtime.py to restore.
    """
    if not payload.is_file():
        print(f"no payload at {payload}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        rebuilt = tmp / "payload.zip"
        with zipfile.ZipFile(payload) as source, \
                zipfile.ZipFile(rebuilt, "w", zipfile.ZIP_STORED) as out:
            for info in source.infolist():
                data = source.read(info)
                if not info.filename.endswith(".zip"):
                    out.writestr(info, data)
                    continue
                name = Path(info.filename).name
                work = tmp / name.removesuffix(".zip")
                work.mkdir()
                inner = tmp / name
                inner.write_bytes(data)
                subprocess.run(["ditto", "-x", "-k", str(inner), str(work)],
                               check=True)
                count = 0
                # Sign each top-level entry: an .app as one unit (its inside
                # first), a folder of loose tools file by file.
                for entry in sorted(work.iterdir()):
                    count += sign_tree(entry, ident, BROWSER_ENTITLEMENTS)
                for app in outermost_apps(work):
                    verify(app)
                repacked = tmp / ("signed-" + name)
                subprocess.run(["zip", "-q", "-r", "-y", str(repacked), "."],
                               cwd=work, check=True)
                out.writestr(info, repacked.read_bytes())
                print(f"  {name}: signed {count} items")
        shutil.copyfile(rebuilt, payload)
    print(f"re-signed {payload.name} with {ident}")
    return 0


# ------------------------------------------------------------------ notarising

def notary_auth(tmp: Path) -> list:
    """notarytool's credential arguments, from whichever set is present."""
    key = os.environ.get("APPLE_API_KEY", "").strip()
    key_id = os.environ.get("APPLE_API_KEY_ID", "").strip()
    issuer = os.environ.get("APPLE_API_ISSUER_ID", "").strip()
    if key and key_id and issuer:
        key_file = tmp / f"AuthKey_{key_id}.p8"
        key_file.write_text(key + "\n", encoding="utf-8")
        key_file.chmod(0o600)
        return ["--key", str(key_file), "--key-id", key_id, "--issuer", issuer]

    apple_id = os.environ.get("APPLE_ID", "").strip()
    password = os.environ.get("APPLE_APP_PASSWORD", "").strip()
    team = os.environ.get("APPLE_TEAM_ID", "").strip()
    if apple_id and password and team:
        return ["--apple-id", apple_id, "--password", password, "--team-id", team]

    raise SystemExit(
        "no notarisation credentials: set APPLE_API_KEY, APPLE_API_KEY_ID and "
        "APPLE_API_ISSUER_ID, or APPLE_ID, APPLE_APP_PASSWORD and APPLE_TEAM_ID")


def notarize(target: Path) -> int:
    """Submit ``target`` to Apple, wait for the verdict, then staple it."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        auth = notary_auth(tmp)
        upload = target
        if target.is_dir():
            # notarytool takes a zip, dmg or pkg; an .app goes up as a zip and
            # the ticket is stapled to the bundle itself afterwards.
            upload = tmp / (target.stem + ".zip")
            subprocess.run(["ditto", "-c", "-k", "--keepParent", str(target),
                            str(upload)], check=True)
        print(f"submitting {target.name} for notarisation…", flush=True)
        result = subprocess.run(
            ["xcrun", "notarytool", "submit", str(upload), *auth,
             "--wait", "--timeout", "50m", "--output-format", "json"],
            capture_output=True, text=True)
        print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        try:
            outcome = json.loads(result.stdout)
        except ValueError:
            outcome = {}
        status = outcome.get("status", "")
        submission = outcome.get("id", "")
        if submission:
            # The log names each file Apple objected to; print it either way,
            # since an accepted submission can still carry warnings.
            subprocess.run(["xcrun", "notarytool", "log", submission, *auth])
        if status != "Accepted":
            print(f"notarisation of {target.name} ended as {status or 'unknown'}",
                  file=sys.stderr)
            return 1
    subprocess.run(["xcrun", "stapler", "staple", str(target)], check=True)
    subprocess.run(["xcrun", "stapler", "validate", str(target)], check=True)
    print(f"{target.name}: notarised and stapled")
    return 0


# ------------------------------------------------------------------------ main

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    payload = sub.add_parser("payload", help="sign the browser payload")
    payload.add_argument("path", nargs="?", type=Path, default=PAYLOAD)
    app = sub.add_parser("app", help="sign an .app bundle")
    app.add_argument("path", type=Path)
    one = sub.add_parser("file", help="sign one file, such as a .dmg")
    one.add_argument("path", type=Path)
    notary = sub.add_parser("notarize", help="notarise and staple")
    notary.add_argument("path", type=Path)
    args = parser.parse_args(argv)

    if args.command == "notarize":
        return notarize(args.path)

    ident = identity()
    if not ident:
        print(f"{IDENTITY_ENV} is not set; nothing to sign", file=sys.stderr)
        return 1
    if args.command == "payload":
        return sign_payload(args.path, ident)
    if args.command == "app":
        codesign(args.path, ident, APP_ENTITLEMENTS)
        verify(args.path)
        print(f"signed {args.path.name} with {ident}")
        return 0
    subprocess.run(["codesign", "--force", "--timestamp", "--sign", ident,
                    str(args.path)], check=True)
    print(f"signed {args.path.name} with {ident}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
