#!/usr/bin/env bash
# Shared ostk version, download, and archive validation helpers.
# Sourced by install.sh, start.sh, and update.sh.

# Return 0 if semver $1 is strictly less than semver $2, 1 otherwise.
# Non-numeric or "unknown" versions return 1 so local dev builds are not clobbered.
ostk_version_lt() {
    local v1="${1#v}"
    local v2="${2#v}"
    v1="${v1%%-*}"
    v2="${v2%%-*}"
    if [[ ! "$v1" =~ ^[0-9]+(\.[0-9]+){0,2}$ ]] || [[ ! "$v2" =~ ^[0-9]+(\.[0-9]+){0,2}$ ]]; then
        return 1
    fi
    local IFS=.
    local -a a1=($v1) a2=($v2)
    local i n1 n2
    for i in 0 1 2; do
        n1="${a1[$i]:-0}"
        n2="${a2[$i]:-0}"
        if [ "$n1" -lt "$n2" ]; then
            return 0
        fi
        if [ "$n1" -gt "$n2" ]; then
            return 1
        fi
    done
    return 1
}

# Return 0 if $1 is a non-empty file starting with gzip magic bytes (1f 8b).
ostk_verify_gzip_tarball() {
    local archive="${1:-}"
    [ -s "$archive" ] || return 1
    local magic=""
    if command -v od >/dev/null 2>&1; then
        magic=$(od -An -tx1 -N2 "$archive" 2>/dev/null | tr -d ' \t\r\n')
    elif command -v python3 >/dev/null 2>&1; then
        magic=$(python3 -c 'import sys; print(open(sys.argv[1], "rb").read(2).hex())' "$archive" 2>/dev/null || true)
    elif command -v file >/dev/null 2>&1; then
        file "$archive" 2>/dev/null | grep -qi "gzip" && return 0 || return 1
    fi
    [ "$magic" = "1f8b" ]
}

# Resolve target platform triple (<arch>-<os>) for ostk release tarballs.
ostk_detect_platform() {
    local arch os_tag
    arch=$(uname -m)
    case "$arch" in
        arm64) arch="aarch64" ;;
    esac
    os_tag=$(uname -s)
    case "$os_tag" in
        Linux)  os_tag="unknown-linux-musl" ;;
        Darwin) os_tag="apple-darwin" ;;
        *)      return 1 ;;
    esac
    printf '%s-%s\n' "$arch" "$os_tag"
}

# Query the latest ostk GitHub release tag (e.g. "v7.7.7").
ostk_fetch_latest_tag() {
    local repo="${1:-os-tack/ostk.ai}"
    local tag=""
    tag=$(curl --connect-timeout 5 -m 30 -fsSL "https://api.github.com/repos/${repo}/releases/latest" 2>/dev/null \
        | grep '"tag_name"' | head -1 | cut -d'"' -f4 || true)
    printf '%s' "$tag"
}

# Download, verify gzip magic bytes, extract, and install ostk binary.
# Usage: ostk_download_tarball <url> <dest_file>
ostk_download_tarball() {
    local url="$1"
    local dest="$2"
    curl --connect-timeout 5 -m 30 -fsSL "$url" -o "$dest" 2>/dev/null || return 1
    ostk_verify_gzip_tarball "$dest"
}
