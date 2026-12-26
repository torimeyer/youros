#!/usr/bin/env python3
"""Generate and verify Sparkle 2 appcast.xml feeds for yourOS macOS releases."""

from __future__ import annotations

import argparse
import email.utils
import hashlib
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

SPARKLE_NS = "http://www.andymatuschak.org/xml-namespaces/sparkle"
DC_NS = "http://purl.org/dc/elements/1.1/"

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_MACOS_VER_RE = re.compile(r"^\d+(?:\.\d+){1,2}$")
_CHANNEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_INVALID_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class AppcastError(ValueError):
    """Raised when appcast generation or verification fails a safety gate."""


def _xml_escape(value: str) -> str:
    cleaned = _INVALID_XML_CHARS_RE.sub("", value)
    return escape(cleaned, {'"': "&quot;", "'": "&apos;"})


def compute_file_digest(path: Path) -> tuple[int, str]:
    """Return (byte_length, lowercase_sha256_hex) for an existing file."""
    if not path.is_file():
        raise AppcastError(f"DMG file does not exist: {path}")
    hasher = hashlib.sha256()
    total_bytes = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            total_bytes += len(chunk)
            hasher.update(chunk)
    if total_bytes <= 0:
        raise AppcastError(f"DMG file is empty: {path}")
    return total_bytes, hasher.hexdigest()


def _validate_download_url(url: str, *, strict: bool) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise AppcastError("Missing required --download-url.")
    if strict:
        if not cleaned.startswith("https://"):
            raise AppcastError(
                f"In strict mode --download-url must start with https:// (got: {cleaned!r})."
            )
    else:
        if not (cleaned.startswith("https://") or cleaned.startswith("http://127.0.0.1") or cleaned.startswith("http://localhost")):
            raise AppcastError(
                f"--download-url must use https:// (or loopback http:// with --allow-unsigned), got: {cleaned!r}."
            )
    return cleaned


def build_appcast_xml(
    *,
    version: str,
    build_number: str,
    dmg_path: Path,
    download_url: str,
    eddsa_signature: str,
    release_notes: str = "",
    min_macos: str = "14.0",
    channel: str = "stable",
    pub_date: str | None = None,
    strict: bool = True,
) -> str:
    """Build a Sparkle 2 appcast.xml document string."""
    clean_version = (version or "").strip()
    if not _SEMVER_RE.match(clean_version):
        raise AppcastError(f"Invalid semantic version for --version: {version!r}")

    clean_build = (build_number or clean_version).strip()
    if not clean_build:
        raise AppcastError("Invalid empty --build-number.")

    clean_min_macos = (min_macos or "").strip()
    if not _MACOS_VER_RE.match(clean_min_macos):
        raise AppcastError(f"Invalid --min-macos version: {min_macos!r}")

    clean_channel = (channel or "stable").strip()
    if not _CHANNEL_RE.match(clean_channel):
        raise AppcastError(f"Invalid --channel identifier: {channel!r}")

    clean_url = _validate_download_url(download_url, strict=strict)

    clean_sig = (eddsa_signature or "").strip()
    if strict and not clean_sig:
        raise AppcastError(
            "Missing required --eddsa-signature in strict mode (pass --allow-unsigned only for local dev checks)."
        )

    byte_length, sha256_hex = compute_file_digest(dmg_path)
    formatted_date = (pub_date or "").strip() or email.utils.format_datetime(
        datetime.now(timezone.utc), usegmt=True
    )

    channel_line = ""
    if clean_channel != "stable":
        channel_line = f"      <sparkle:channel>{_xml_escape(clean_channel)}</sparkle:channel>\n"

    sig_attr = ""
    if clean_sig:
        sig_attr = f'\n        sparkle:edSignature="{_xml_escape(clean_sig)}"'

    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<rss version="2.0" xmlns:sparkle="{SPARKLE_NS}" xmlns:dc="{DC_NS}">',
        "  <channel>",
        "    <title>yourOS Changelog</title>",
        "    <link>https://getyouros.com</link>",
        "    <description>Most recent updates to yourOS for macOS.</description>",
        "    <language>en</language>",
        "    <item>",
        f"      <title>Version {_xml_escape(clean_version)}</title>",
        f"      <pubDate>{_xml_escape(formatted_date)}</pubDate>",
        f"      <sparkle:version>{_xml_escape(clean_build)}</sparkle:version>",
        f"      <sparkle:shortVersionString>{_xml_escape(clean_version)}</sparkle:shortVersionString>",
        f"      <sparkle:minimumSystemVersion>{_xml_escape(clean_min_macos)}</sparkle:minimumSystemVersion>",
    ]
    if channel_line:
        lines.append(channel_line.rstrip("\n"))
    lines.extend(
        [
            f"      <description>{_xml_escape(release_notes or '')}</description>",
            (
                "      <enclosure\n"
                f'        url="{_xml_escape(clean_url)}"\n'
                f'        sparkle:version="{_xml_escape(clean_build)}"\n'
                f'        sparkle:shortVersionString="{_xml_escape(clean_version)}"'
                f"{sig_attr}\n"
                f'        sparkle:sha256="{sha256_hex}"\n'
                f'        length="{byte_length}"\n'
                '        type="application/octet-stream" />'
            ),
            "    </item>",
            "  </channel>",
            "</rss>",
            "",
        ]
    )
    return "\n".join(lines)


def write_atomic(out_path: Path, content: str) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{out_path.name}.",
        suffix=".tmp",
        dir=str(out_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, out_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def verify_appcast_file(
    appcast_path: Path,
    *,
    dmg_path: Path | None = None,
    strict: bool = True,
    expected_version: str | None = None,
    expected_download_url: str | None = None,
) -> None:
    """Validate Sparkle 2 XML structure, strict signature presence, and DMG byte/SHA-256 parity."""
    if not appcast_path.is_file():
        raise AppcastError(f"Appcast XML file does not exist: {appcast_path}")

    raw_xml = appcast_path.read_text(encoding="utf-8")
    upper_xml = raw_xml.upper()
    if "<!DOCTYPE" in upper_xml or "<!ENTITY" in upper_xml:
        raise AppcastError("Appcast XML must not contain DOCTYPE or ENTITY declarations.")

    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise AppcastError(f"Malformed appcast XML: {exc}") from exc

    if root.tag != "rss" or root.attrib.get("version") != "2.0":
        raise AppcastError("Root XML element must be <rss version=\"2.0\">.")

    ns = {"sparkle": SPARKLE_NS}
    items = root.findall("./channel/item")
    if not items:
        raise AppcastError("Appcast XML contains zero <item> entries.")

    item = items[0]
    short_ver = (item.findtext("sparkle:shortVersionString", namespaces=ns) or "").strip()
    build_ver = (item.findtext("sparkle:version", namespaces=ns) or "").strip()
    min_macos = (item.findtext("sparkle:minimumSystemVersion", namespaces=ns) or "").strip()
    if not short_ver or not _SEMVER_RE.match(short_ver):
        raise AppcastError(f"Invalid or missing sparkle:shortVersionString: {short_ver!r}")
    if not build_ver:
        raise AppcastError("Missing sparkle:version on <item>.")
    if not min_macos or not _MACOS_VER_RE.match(min_macos):
        raise AppcastError(f"Invalid or missing sparkle:minimumSystemVersion: {min_macos!r}")

    if expected_version and short_ver != expected_version.strip():
        raise AppcastError(
            f"Version mismatch in appcast: expected {expected_version!r}, found {short_ver!r}."
        )

    enclosure = item.find("enclosure")
    if enclosure is None:
        raise AppcastError("Missing <enclosure> element on <item>.")

    url = (enclosure.attrib.get("url") or "").strip()
    _validate_download_url(url, strict=strict)
    if expected_download_url and url != expected_download_url.strip():
        raise AppcastError(
            f"Download URL mismatch: expected {expected_download_url!r}, found {url!r}."
        )

    mime_type = (enclosure.attrib.get("type") or "").strip()
    if mime_type != "application/octet-stream":
        raise AppcastError(
            f"Unexpected enclosure type: expected 'application/octet-stream', got {mime_type!r}."
        )

    raw_len = (enclosure.attrib.get("length") or "").strip()
    if not raw_len.isdigit() or int(raw_len) <= 0:
        raise AppcastError(f"Invalid enclosure byte length: {raw_len!r}")
    recorded_len = int(raw_len)

    ed_sig = (enclosure.attrib.get(f"{{{SPARKLE_NS}}}edSignature") or "").strip()
    if strict and not ed_sig:
        raise AppcastError("Missing non-empty sparkle:edSignature on <enclosure> in strict mode.")

    recorded_sha256 = (enclosure.attrib.get(f"{{{SPARKLE_NS}}}sha256") or "").strip().lower()
    if not _SHA256_RE.match(recorded_sha256):
        raise AppcastError(f"Invalid or missing 64-hex sparkle:sha256: {recorded_sha256!r}")

    if dmg_path is not None:
        actual_len, actual_sha256 = compute_file_digest(dmg_path)
        if actual_len != recorded_len:
            raise AppcastError(
                f"DMG byte length mismatch: appcast records {recorded_len} bytes, actual file is {actual_len} bytes."
            )
        if actual_sha256 != recorded_sha256:
            raise AppcastError(
                f"DMG SHA-256 mismatch: appcast records {recorded_sha256}, actual file is {actual_sha256}."
            )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate and verify Sparkle 2 appcast.xml feeds for yourOS macOS builds."
    )
    parser.add_argument("--version", help="Semantic marketing version (sparkle:shortVersionString).")
    parser.add_argument("--build-number", help="Build version string (sparkle:version).")
    parser.add_argument("--dmg-path", type=Path, help="Path to the built .dmg artifact.")
    parser.add_argument("--download-url", help="Public HTTPS download URL for the .dmg enclosure.")
    parser.add_argument("--eddsa-signature", default="", help="Sparkle 2 EdDSA base64 signature.")
    parser.add_argument("--release-notes", default="", help="Plain-text release notes summary.")
    parser.add_argument(
        "--release-notes-file",
        type=Path,
        help="Optional file containing release notes text (overrides --release-notes).",
    )
    parser.add_argument("--min-macos", default="14.0", help="Minimum macOS version (default: 14.0).")
    parser.add_argument("--channel", default="stable", help="Update channel name (default: stable).")
    parser.add_argument("--pub-date", default="", help="Optional RFC 2822 publication date.")
    parser.add_argument("--out", type=Path, required=True, help="Target appcast.xml path.")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify the generated or existing appcast.xml file against --dmg-path.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        default=True,
        help="Enforce HTTPS URL and non-empty EdDSA signature (enabled by default).",
    )
    parser.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="Allow missing EdDSA signature and loopback HTTP URLs for local dev checks.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    strict = not bool(args.allow_unsigned)

    should_generate = bool(args.version or args.download_url)

    try:
        if not should_generate and not args.verify:
            raise AppcastError("Specify generation arguments (--version, --dmg-path, --download-url) or --verify.")

        if should_generate:
            if not args.version:
                raise AppcastError("Missing required --version.")
            if args.dmg_path is None:
                raise AppcastError("Missing required --dmg-path.")
            if not args.download_url:
                raise AppcastError("Missing required --download-url.")

            notes = args.release_notes
            if args.release_notes_file is not None:
                if not args.release_notes_file.is_file():
                    raise AppcastError(f"Release notes file not found: {args.release_notes_file}")
                notes = args.release_notes_file.read_text(encoding="utf-8")

            xml_text = build_appcast_xml(
                version=args.version,
                build_number=args.build_number or args.version,
                dmg_path=args.dmg_path,
                download_url=args.download_url,
                eddsa_signature=args.eddsa_signature,
                release_notes=notes,
                min_macos=args.min_macos,
                channel=args.channel,
                pub_date=args.pub_date or None,
                strict=strict,
            )
            write_atomic(args.out, xml_text)

        if args.verify:
            verify_appcast_file(
                args.out,
                dmg_path=args.dmg_path,
                strict=strict,
                expected_version=args.version if should_generate else None,
                expected_download_url=args.download_url if should_generate else None,
            )
    except AppcastError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
