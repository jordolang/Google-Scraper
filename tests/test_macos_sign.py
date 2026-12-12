"""The Mac signing helper's pure parts, which run anywhere."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def load():
    spec = importlib.util.spec_from_file_location(
        "macos_sign", ROOT / "packaging" / "macos_sign.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def macho(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xcf\xfa\xed\xfe" + b"\0" * 60)
    return path


def test_recognises_mach_o_but_not_java_or_text(tmp_path):
    sign = load()
    assert sign.is_macho(macho(tmp_path / "bin"))
    fat = tmp_path / "fat"
    fat.write_bytes(b"\xca\xfe\xba\xbe" + (2).to_bytes(4, "big") + b"\0" * 40)
    assert sign.is_macho(fat)
    java = tmp_path / "A.class"
    java.write_bytes(b"\xca\xfe\xba\xbe" + b"\x00\x00\x00\x34" + b"\0" * 40)
    assert not sign.is_macho(java)
    text = tmp_path / "notes.txt"
    text.write_text("hello")
    assert not sign.is_macho(text)


def test_signs_the_inside_of_a_bundle_before_the_bundle(tmp_path):
    sign = load()
    app = tmp_path / "chrome-mac" / "Chromium.app"
    framework = app / "Contents" / "Frameworks" / "Chromium Framework.framework"
    helper = framework / "Versions" / "A" / "Helpers" / "Chromium Helper.app"
    lib = macho(framework / "Versions" / "A" / "Libraries" / "libEGL.dylib")
    main = macho(app / "Contents" / "MacOS" / "Chromium")
    helper_bin = macho(helper / "Contents" / "MacOS" / "Chromium Helper")
    (app / "Contents" / "Info.plist").write_text("<plist/>")

    order = sign.signing_order(tmp_path / "chrome-mac")
    position = {path: index for index, path in enumerate(order)}

    for item in (lib, main, helper_bin, helper, framework, app):
        assert item in position
    assert (app / "Contents" / "Info.plist") not in position
    assert position[helper_bin] < position[helper] < position[framework] < position[app]
    assert position[lib] < position[framework]
    assert position[main] < position[app]
    assert order[-1] == app


def test_signs_a_loose_tool_given_as_the_root(tmp_path):
    sign = load()
    driver = macho(tmp_path / "chromedriver")
    assert sign.signing_order(driver) == [driver]
    notes = tmp_path / "LICENSE"
    notes.write_text("BSD")
    assert sign.signing_order(notes) == []


def test_skips_symlinks(tmp_path):
    sign = load()
    framework = tmp_path / "X.framework"
    binary = macho(framework / "Versions" / "A" / "X")
    (framework / "Versions" / "Current").symlink_to("A")
    (framework / "X").symlink_to("Versions/Current/X")
    order = sign.signing_order(framework)
    assert order == [binary, framework]


def test_notarisation_needs_a_complete_set_of_credentials(tmp_path, monkeypatch):
    sign = load()
    for name in ("APPLE_API_KEY", "APPLE_API_KEY_ID", "APPLE_API_ISSUER_ID",
                 "APPLE_ID", "APPLE_APP_PASSWORD", "APPLE_TEAM_ID"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit):
        sign.notary_auth(tmp_path)

    monkeypatch.setenv("APPLE_ID", "dev@example.com")
    monkeypatch.setenv("APPLE_APP_PASSWORD", "placeholder")
    monkeypatch.setenv("APPLE_TEAM_ID", "ABCDE12345")
    assert sign.notary_auth(tmp_path)[:2] == ["--apple-id", "dev@example.com"]

    monkeypatch.setenv("APPLE_API_KEY", "placeholder-key-text")
    monkeypatch.setenv("APPLE_API_KEY_ID", "KEY123")
    monkeypatch.setenv("APPLE_API_ISSUER_ID", "issuer-uuid")
    auth = sign.notary_auth(tmp_path)
    assert auth[0] == "--key" and Path(auth[1]).name == "AuthKey_KEY123.p8"
    assert "--key-id" in auth and "KEY123" in auth


def test_no_identity_means_ad_hoc(monkeypatch):
    sign = load()
    monkeypatch.delenv("MACOS_SIGNING_IDENTITY", raising=False)
    assert sign.identity() == ""
    assert sign.main(["app", "whatever.app"]) == 1
