"""Unit tests for scripts/generate-mac-appcast.py (Sparkle 2 appcast feed generator)."""

from __future__ import annotations

import hashlib
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "generate-mac-appcast.py"
SPARKLE_NS = "http://www.andymatuschak.org/xml-namespaces/sparkle"
NS = {"sparkle": SPARKLE_NS}


def _run_appcast(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _make_sample_dmg(tmp_path: Path, payload: bytes = b"UDZO-fake-youros-dmg-payload-v1" * 64) -> Path:
    dmg = tmp_path / "yourOS.dmg"
    dmg.write_bytes(payload)
    return dmg


def test_generate_and_verify_valid_sparkle2_feed(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    expected_bytes = dmg.read_bytes()
    expected_len = str(len(expected_bytes))
    expected_sha256 = hashlib.sha256(expected_bytes).hexdigest()
    out_xml = tmp_path / "appcast.xml"

    res = _run_appcast(
        "--version",
        "0.4.2",
        "--build-number",
        "1042",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.4.2.dmg",
        "--eddsa-signature",
        "bWFjLWFwcGNhc3QtZWRkc2Etc2lnbmF0dXJlLXRlc3Q=",
        "--release-notes",
        "Native menu bar status, isolated runtime, and coordinated updates.",
        "--min-macos",
        "14.0",
        "--channel",
        "stable",
        "--out",
        str(out_xml),
    )
    assert res.returncode == 0, f"Generator failed: {res.stderr}"
    assert out_xml.is_file()

    tree = ET.parse(out_xml)
    root = tree.getroot()
    assert root.tag == "rss"
    assert root.attrib.get("version") == "2.0"

    items = root.findall("./channel/item")
    assert len(items) == 1
    item = items[0]

    assert item.findtext("sparkle:version", namespaces=NS) == "1042"
    assert item.findtext("sparkle:shortVersionString", namespaces=NS) == "0.4.2"
    assert item.findtext("sparkle:minimumSystemVersion", namespaces=NS) == "14.0"
    assert item.find("sparkle:channel", namespaces=NS) is None

    enclosure = item.find("enclosure")
    assert enclosure is not None
    assert enclosure.attrib["url"] == "https://downloads.getyouros.com/mac/yourOS-0.4.2.dmg"
    assert enclosure.attrib["length"] == expected_len
    assert enclosure.attrib["type"] == "application/octet-stream"
    assert enclosure.attrib[f"{{{SPARKLE_NS}}}edSignature"] == "bWFjLWFwcGNhc3QtZWRkc2Etc2lnbmF0dXJlLXRlc3Q="
    assert enclosure.attrib[f"{{{SPARKLE_NS}}}sha256"] == expected_sha256
    assert enclosure.attrib[f"{{{SPARKLE_NS}}}version"] == "1042"
    assert enclosure.attrib[f"{{{SPARKLE_NS}}}shortVersionString"] == "0.4.2"

    verify_res = _run_appcast(
        "--verify",
        "--out",
        str(out_xml),
        "--dmg-path",
        str(dmg),
    )
    assert verify_res.returncode == 0, f"Verification failed: {verify_res.stderr}"


def test_generate_beta_channel_includes_sparkle_channel_tag(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-beta.xml"

    res = _run_appcast(
        "--version",
        "0.5.0-beta.1",
        "--build-number",
        "1050",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.5.0-beta.1.dmg",
        "--eddsa-signature",
        "YmV0YS1jaGFubmVsLWVkZHNhLXNpZ25hdHVyZS10ZXN0PQ==",
        "--release-notes",
        "Beta channel preview build.",
        "--min-macos",
        "14.0",
        "--channel",
        "beta",
        "--out",
        str(out_xml),
        "--verify",
    )
    assert res.returncode == 0, f"Beta generator failed: {res.stderr}"

    root = ET.parse(out_xml).getroot()
    item = root.find("./channel/item")
    assert item is not None
    assert item.findtext("sparkle:channel", namespaces=NS) == "beta"


def test_xml_escaping_prevents_tag_injection_in_release_notes(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-escaped.xml"
    tricky_notes = (
        'Fixes R&D <script>alert("xss")</script> & '
        "'</description><item><title>Injected</title></item><description>' "
        'with "double" & \'single\' quotes > 0 < 1.'
    )

    res = _run_appcast(
        "--version",
        "0.4.3",
        "--build-number",
        "1043",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.4.3.dmg",
        "--eddsa-signature",
        "ZXNjYXBlZC1ub3Rlcy1zaWduYXR1cmUtdGVzdD0=",
        "--release-notes",
        tricky_notes,
        "--out",
        str(out_xml),
        "--verify",
    )
    assert res.returncode == 0, f"Escaping run failed: {res.stderr}"

    raw_xml = out_xml.read_text(encoding="utf-8")
    assert "<script>" not in raw_xml
    assert "<title>Injected</title>" not in raw_xml

    root = ET.parse(out_xml).getroot()
    items = root.findall("./channel/item")
    assert len(items) == 1
    assert items[0].findtext("description") == tricky_notes


@pytest.mark.parametrize("sig_args", [[], ["--eddsa-signature", ""], ["--eddsa-signature", "   "]])
def test_strict_mode_rejects_missing_or_blank_eddsa_signature(
    tmp_path: Path, sig_args: list[str]
) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-unsigned.xml"

    res = _run_appcast(
        "--version",
        "0.4.4",
        "--build-number",
        "1044",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.4.4.dmg",
        *sig_args,
        "--out",
        str(out_xml),
    )
    assert res.returncode != 0
    assert "eddsa" in res.stderr.lower() or "signature" in res.stderr.lower()
    assert not out_xml.exists()


def test_strict_mode_rejects_non_https_download_url(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-http.xml"

    res = _run_appcast(
        "--version",
        "0.4.4",
        "--build-number",
        "1044",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "http://downloads.getyouros.com/mac/yourOS-0.4.4.dmg",
        "--eddsa-signature",
        "aHR0cC1yZWplY3Rpb24tdGVzdC1zaWduYXR1cmU=",
        "--out",
        str(out_xml),
    )
    assert res.returncode != 0
    assert "https://" in res.stderr.lower()
    assert not out_xml.exists()


def test_verify_detects_tampered_dmg_sha256_with_identical_byte_length(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-tamper-sha.xml"

    gen = _run_appcast(
        "--version",
        "0.4.5",
        "--build-number",
        "1045",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.4.5.dmg",
        "--eddsa-signature",
        "dGFtcGVyLXNoYTI1Ni10ZXN0LXNpZ25hdHVyZQ==",
        "--out",
        str(out_xml),
    )
    assert gen.returncode == 0

    original = bytearray(dmg.read_bytes())
    original[10] ^= 0xFF
    dmg.write_bytes(bytes(original))

    verify = _run_appcast("--verify", "--out", str(out_xml), "--dmg-path", str(dmg))
    assert verify.returncode != 0
    assert "sha-256" in verify.stderr.lower() or "sha256" in verify.stderr.lower()


def test_verify_detects_tampered_dmg_byte_length(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-tamper-len.xml"

    gen = _run_appcast(
        "--version",
        "0.4.6",
        "--build-number",
        "1046",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.4.6.dmg",
        "--eddsa-signature",
        "dGFtcGVyLWxlbmd0aC10ZXN0LXNpZ25hdHVyZQ==",
        "--out",
        str(out_xml),
    )
    assert gen.returncode == 0

    dmg.write_bytes(dmg.read_bytes() + b"extra-trailing-bytes")

    verify = _run_appcast("--verify", "--out", str(out_xml), "--dmg-path", str(dmg))
    assert verify.returncode != 0
    assert "length" in verify.stderr.lower() or "size" in verify.stderr.lower()


def test_verify_rejects_stripped_signature_and_doctype_declarations(tmp_path: Path) -> None:
    dmg = _make_sample_dmg(tmp_path)
    out_xml = tmp_path / "appcast-tamper-xml.xml"

    gen = _run_appcast(
        "--version",
        "0.4.7",
        "--build-number",
        "1047",
        "--dmg-path",
        str(dmg),
        "--download-url",
        "https://downloads.getyouros.com/mac/yourOS-0.4.7.dmg",
        "--eddsa-signature",
        "dGFtcGVyLXhtbC10ZXN0LXNpZ25hdHVyZQ==",
        "--out",
        str(out_xml),
    )
    assert gen.returncode == 0

    valid_xml = out_xml.read_text(encoding="utf-8")

    # 1. Strip EdDSA signature attribute in strict verification mode.
    unsigned_xml = valid_xml.replace(
        'sparkle:edSignature="dGFtcGVyLXhtbC10ZXN0LXNpZ25hdHVyZQ=="',
        'sparkle:edSignature=""',
    )
    out_xml.write_text(unsigned_xml, encoding="utf-8")
    verify_unsigned = _run_appcast("--verify", "--out", str(out_xml), "--dmg-path", str(dmg))
    assert verify_unsigned.returncode != 0
    assert "signature" in verify_unsigned.stderr.lower() or "edsignature" in verify_unsigned.stderr.lower()

    # 2. Inject DTD / ENTITY declaration and confirm strict parser rejection.
    xxe_xml = valid_xml.replace(
        '<?xml version="1.0" encoding="utf-8"?>',
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE rss [<!ENTITY xxe "bad">]>',
    )
    out_xml.write_text(xxe_xml, encoding="utf-8")
    verify_xxe = _run_appcast("--verify", "--out", str(out_xml), "--dmg-path", str(dmg))
    assert verify_xxe.returncode != 0
    assert "doctype" in verify_xxe.stderr.lower() or "entity" in verify_xxe.stderr.lower()
