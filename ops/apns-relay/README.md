# yourOS APNs Push Relay

Stateless, zero-storage Cloudflare Worker that delivers fixed-template Apple Push Notification service (APNs) alerts for the yourOS Companion iOS app (`com.getyouros.companion`).

## Security Properties

- **Zero user data storage and tracing disabled**: No KV, D1, R2, or external database bindings. Cloudflare `[observability]` and `[observability.traces]` are explicitly disabled in `wrangler.toml` so outbound APNs request URLs (which contain the device push token in `/3/device/<token>`) are never recorded.
- **No arbitrary text forwarding**: `POST /v1/push` accepts only allowlisted `event_type` values (`approval_needed`, `agent_done`, `agent_error`, `agent_attention`, `test`). Requests containing `title`, `body`, `message`, `url`, or any unexpected field are rejected with HTTP `400`. All 5 events use `"interruption-level": "active"` in v1 (full banner, sound, and lock-screen alert without requiring extra Time-Sensitive Notifications entitlements).
- **Apple DeviceCheck verification on registration**: `APP_ATTEST_MODE` defaults to `"devicecheck"` (fail-closed when unset or unrecognized). Every `POST /v1/register` must present a base64 `device_token` from `DCDevice.current.generateToken`, which the Worker verifies with Apple's DeviceCheck API (`validate_device_token`) using the ES256 `.p8` JWT before minting a relay token. Explicit `"dev"` mode is reserved strictly for local simulator testing.
- **Stateless device-bound authentication (30-day token lifetime)**: `POST /v1/register` mints an HMAC-SHA256 signed `relay_token` (`v1.<base64url(payload)>.<base64url(sig)>`) binding a random `tid`, the SHA-256 hash of `apns_token`, `environment`, `bundle_id`, `iat`, and a 30-day `exp` timestamp (`iat + 30 days`). Every `POST /v1/push` verifies the signature with constant-time Web Crypto verification, rejects expired tokens with HTTP `401`, and checks that the presented `apns_token`, `environment`, and `bundle_id` match the signed token.
- **Strict CORS for Capacitor iOS**: `OPTIONS` preflight and responses on `/v1/register` (and `/health`) return `Access-Control-Allow-Origin: capacitor://localhost` only when the request `Origin` is exactly `capacitor://localhost` (with `Vary: Origin`). Wildcards are never used and untrusted origins never receive `Access-Control-Allow-Origin` (`OPTIONS` returns `403`).
- **Abuse protection**: In-memory sliding-window rate limits apply per Worker isolate and enforce 10 registrations/hour/IP on `/v1/register` (keyed by salted SHA-256 IP hash), plus 5 routine pushes/minute burst, a separate 10 pushes/minute priority burst bucket for `approval_needed` alerts (so routine updates cannot crowd out urgent approvals), 30 pushes/hour sustained per device (`apns_hash`, so re-registering the same phone cannot reset its allowance), and a 500 pushes/minute global ceiling on `/v1/push`. Because Worker in-memory state is isolate-scoped rather than shared globally, add a Cloudflare WAF Rate Limiting rule at the zone level (for example, on `push.getyouros.com`) for cross-POP enforcement.
- **Sandbox and production isolation**:
  - DeviceCheck routes `"sandbox"` to `api.development.devicecheck.apple.com` and `"production"` to `api.devicecheck.apple.com`.
  - APNs routes `"sandbox"` to `api.sandbox.push.apple.com` and `"production"` to `api.push.apple.com`.
  - Apple `410` maps to HTTP `410` `{ "ok": false, "reason": "Unregistered" }` so the Mac backend prunes genuinely unregistered tokens.
  - Apple `400` (`BadDeviceToken`) maps to HTTP `400` `{ "ok": false, "reason": "BadDeviceToken" }` so environment mismatches do not delete valid registrations.

## Endpoints

### `GET /health`

Returns `200 OK`:

```json
{ "ok": true, "service": "youros-apns-relay" }
```

### `POST /v1/register`

Called by the iOS app after APNs registration.

Request body:

```json
{
  "apns_token": "<64-char-hex-device-token>",
  "bundle_id": "com.getyouros.companion",
  "environment": "production",
  "device_token": "<base64-apple-devicecheck-token>"
}
```

Response (`200 OK`):

```json
{
  "ok": true,
  "relay_token": "v1.<payload>.<signature>",
  "token_id": "<uuid>"
}
```

### `POST /v1/push`

Called by the user's Mac backend (`api/services/push.py`) with `Authorization: Bearer <relay_token>`.

Request body:

```json
{
  "apns_token": "<64-char-hex-device-token>",
  "environment": "production",
  "event_type": "approval_needed"
}
```

Allowed `event_type` templates:

| `event_type` | Title | Body | Interruption Level | Priority |
| --- | --- | --- | --- | --- |
| `approval_needed` | `yourOS` | `An agent needs your approval` | `active` | `10` |
| `agent_done` | `yourOS` | `An agent finished its work` | `active` | `5` |
| `agent_error` | `yourOS` | `An agent ran into an issue` | `active` | `10` |
| `agent_attention` | `yourOS` | `yourOS has an update for you` | `active` | `5` |
| `test` | `yourOS` | `Notifications are connected!` | `active` | `10` |

## Setup and Deployment

1. Install dependencies (for Wrangler deploy and typechecking):

```bash
cd ops/apns-relay
npm install
```

2. Provision the four required Wrangler secrets (never commit these values to git):

```bash
wrangler secret put APNS_KEY_P8
wrangler secret put APNS_KEY_ID
wrangler secret put APNS_TEAM_ID
wrangler secret put RELAY_SIGNING_SECRET
```

Make sure the `.p8` key created in Apple Developer Portal has both **Apple Push Notifications service (APNs)** and **DeviceCheck** enabled.

Generate a strong `RELAY_SIGNING_SECRET` with:

```bash
openssl rand -hex 32
```

3. Deploy the Worker:

```bash
npm run deploy
```

4. Modes:
   - Production default (`APP_ATTEST_MODE = "devicecheck"`, or unset): requires and verifies Apple DeviceCheck `device_token` via Apple's `validate_device_token` API on every registration.
   - Local simulator development only (`APP_ATTEST_MODE = "dev"`): skips the upstream Apple DeviceCheck HTTP call while keeping IP rate limiting, `bundle_id`, and hex `apns_token` validation active.

## Running Tests

Tests run natively on Node 24+ using `node:test` and Web Crypto with zero external test dependencies:

```bash
cd ops/apns-relay
npm test
```
