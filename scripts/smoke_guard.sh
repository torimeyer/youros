# Sourced before installing cleanup traps or changing any data.
refuse_smoke() { echo "Refusing smoke run outside its verified sandbox" >&2; exit 1; }
smoke_root="${YOUROS_SMOKE_SANDBOX:?}"
for pair in "${REPO_DIR:?}:repo" "${HOME:?}:home" "${YOUROS_HOME:?}:home/.youros"; do
    [[ "$(cd "${pair%:*}" && pwd -P)" == "$smoke_root/${pair##*:}" ]] || refuse_smoke
done
[[ "${API_PORT:-}" =~ ^[1-9][0-9]{4}$ && "$API_PORT" -le 65535 && "$API_PORT" == "${FRONTEND_PORT:-}" ]] || refuse_smoke
for url in "${API_BASE:-}" "${FRONTEND_URL:-}"; do
    case "$url" in ""|"http://localhost:$API_PORT"|"http://127.0.0.1:$API_PORT") ;; *) refuse_smoke ;; esac
done
API_BASE="http://127.0.0.1:$API_PORT"
FRONTEND_URL="$API_BASE"
identity="$(curl -q --noproxy '*' -fsS --connect-timeout 2 -m 4 "$API_BASE/smoke-identity.txt")" || refuse_smoke
[[ "$identity" == "${YOUROS_SMOKE_TOKEN:?}" ]] || refuse_smoke
CURL_OPTS=""
SCHEME=http
