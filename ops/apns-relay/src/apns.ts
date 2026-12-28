import { base64UrlEncode, sha256Hex, type ApnsEnvironment } from "./auth.ts";
import { buildApnsPayload, getEventTemplate, type EventType } from "./events.ts";

export interface ApnsCredentials {
  keyP8: string;
  keyId: string;
  teamId: string;
}

interface CachedJwt {
  cacheKey: string;
  token: string;
  issuedAtSec: number;
}

const APNS_JWT_TTL_SECONDS = 50 * 60;
const MAX_APNS_ERROR_BYTES = 4096;
const encoder = new TextEncoder();

export class ApnsJwtCache {
  private entry: CachedJwt | null = null;
  private cachedKeyMaterial: { fingerprint: string; key: CryptoKey } | null = null;

  getToken(cacheKey: string, nowSec: number): string | null {
    if (!this.entry || this.entry.cacheKey !== cacheKey) {
      return null;
    }
    if (nowSec - this.entry.issuedAtSec >= APNS_JWT_TTL_SECONDS) {
      return null;
    }
    return this.entry.token;
  }

  setToken(cacheKey: string, token: string, issuedAtSec: number): void {
    this.entry = { cacheKey, token, issuedAtSec };
  }

  getCryptoKey(fingerprint: string): CryptoKey | null {
    if (!this.cachedKeyMaterial || this.cachedKeyMaterial.fingerprint !== fingerprint) {
      return null;
    }
    return this.cachedKeyMaterial.key;
  }

  setCryptoKey(fingerprint: string, key: CryptoKey): void {
    this.cachedKeyMaterial = { fingerprint, key };
  }
}

function pemToPkcs8Bytes(pem: string): Uint8Array {
  const normalized = pem.replace(/\\n/g, "\n").trim();
  const body = normalized
    .replace(/-----BEGIN [A-Z0-9 ]+-----/g, "")
    .replace(/-----END [A-Z0-9 ]+-----/g, "")
    .replace(/\s+/g, "");
  if (!body) {
    throw new Error("APNS_KEY_P8 is empty or invalid PEM.");
  }
  const binary = atob(body);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

async function importApnsSigningKey(
  keyP8: string,
  fingerprint: string,
  cache?: ApnsJwtCache,
): Promise<CryptoKey> {
  const existing = cache?.getCryptoKey(fingerprint);
  if (existing) {
    return existing;
  }
  const der = pemToPkcs8Bytes(keyP8);
  const key = await crypto.subtle.importKey(
    "pkcs8",
    der,
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["sign"],
  );
  cache?.setCryptoKey(fingerprint, key);
  return key;
}

export async function getApnsJwt(
  credentials: ApnsCredentials,
  options: { cache?: ApnsJwtCache; nowMs?: () => number } = {},
): Promise<string> {
  const nowSec = Math.floor((options.nowMs ?? (() => Date.now()))() / 1000);
  const keyFingerprint = await sha256Hex(credentials.keyP8);
  const cacheKey = `${credentials.teamId}:${credentials.keyId}:${keyFingerprint}`;

  const cached = options.cache?.getToken(cacheKey, nowSec);
  if (cached) {
    return cached;
  }

  const signingKey = await importApnsSigningKey(
    credentials.keyP8,
    keyFingerprint,
    options.cache,
  );

  const headerB64 = base64UrlEncode(
    encoder.encode(JSON.stringify({ alg: "ES256", kid: credentials.keyId })),
  );
  const claimsB64 = base64UrlEncode(
    encoder.encode(JSON.stringify({ iss: credentials.teamId, iat: nowSec })),
  );
  const signingInput = `${headerB64}.${claimsB64}`;

  // Web Crypto ECDSA returns IEEE P1363 raw (r || s, 64 bytes for P-256), matching JWS ES256.
  const sigBytes = new Uint8Array(
    await crypto.subtle.sign(
      { name: "ECDSA", hash: "SHA-256" },
      signingKey,
      encoder.encode(signingInput),
    ),
  );
  const jwt = `${signingInput}.${base64UrlEncode(sigBytes)}`;
  options.cache?.setToken(cacheKey, jwt, nowSec);
  return jwt;
}

export function getApnsHost(environment: ApnsEnvironment): string {
  return environment === "sandbox"
    ? "https://api.sandbox.push.apple.com"
    : "https://api.push.apple.com";
}

export function getDeviceCheckHost(environment: ApnsEnvironment): string {
  return environment === "sandbox"
    ? "https://api.development.devicecheck.apple.com"
    : "https://api.devicecheck.apple.com";
}

export type DeviceCheckResult =
  | { ok: true }
  | { ok: false; status: 403 | 502; error: string };

export async function validateDeviceCheckToken(params: {
  deviceToken: string;
  environment: ApnsEnvironment;
  credentials: ApnsCredentials;
  fetchFn?: typeof fetch;
  jwtCache?: ApnsJwtCache;
  nowMs?: () => number;
}): Promise<DeviceCheckResult> {
  const nowFn = params.nowMs ?? (() => Date.now());
  let jwt: string;
  try {
    jwt = await getApnsJwt(params.credentials, {
      cache: params.jwtCache,
      nowMs: nowFn,
    });
  } catch {
    return { ok: false, status: 502, error: "apns_signing_failed" };
  }

  const url = `${getDeviceCheckHost(params.environment)}/v1/validate_device_token`;
  const fetchImpl = params.fetchFn ?? fetch;

  let response: Response;
  try {
    response = await fetchImpl(url, {
      method: "POST",
      headers: {
        authorization: `Bearer ${jwt}`,
        "content-type": "application/json",
      },
      body: JSON.stringify({
        device_token: params.deviceToken,
        transaction_id: crypto.randomUUID(),
        timestamp: nowFn(),
      }),
    });
  } catch {
    return { ok: false, status: 502, error: "device_check_unreachable" };
  }

  if (response.status === 200) {
    // Drain/cancel body without buffering to keep connections clean.
    await response.body?.cancel().catch(() => {});
    return { ok: true };
  }

  await response.body?.cancel().catch(() => {});
  return { ok: false, status: 403, error: "device_check_failed" };
}

async function readBoundedText(response: Response, maxBytes: number): Promise<string> {
  if (!response.body) {
    return "";
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (total < maxBytes) {
      const { done, value } = await reader.read();
      if (done || !value) {
        break;
      }
      const remaining = maxBytes - total;
      const slice = value.byteLength > remaining ? value.subarray(0, remaining) : value;
      chunks.push(slice);
      total += slice.byteLength;
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
  const combined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(combined);
}

export type ApnsSendResult =
  | { ok: true; status: 200; apnsId?: string }
  | { ok: false; status: 410; reason: "Unregistered" }
  | { ok: false; status: 400; reason: "BadDeviceToken" }
  | { ok: false; status: 429 | 502; error: string; apnsReason?: string };

export async function sendApnsPush(params: {
  apnsToken: string;
  bundleId: string;
  environment: ApnsEnvironment;
  eventType: EventType;
  credentials: ApnsCredentials;
  fetchFn?: typeof fetch;
  jwtCache?: ApnsJwtCache;
  nowMs?: () => number;
}): Promise<ApnsSendResult> {
  let jwt: string;
  try {
    jwt = await getApnsJwt(params.credentials, {
      cache: params.jwtCache,
      nowMs: params.nowMs,
    });
  } catch {
    return { ok: false, status: 502, error: "apns_signing_failed" };
  }
  const template = getEventTemplate(params.eventType);
  const payload = buildApnsPayload(params.eventType);
  const url = `${getApnsHost(params.environment)}/3/device/${params.apnsToken}`;
  const fetchImpl = params.fetchFn ?? fetch;

  let response: Response;
  try {
    response = await fetchImpl(url, {
      method: "POST",
      headers: {
        authorization: `bearer ${jwt}`,
        "apns-topic": params.bundleId,
        "apns-push-type": "alert",
        "apns-priority": template.priority,
        "content-type": "application/json",
      },
      body: JSON.stringify(payload),
    });
  } catch {
    return { ok: false, status: 502, error: "apns_unreachable" };
  }

  if (response.status === 200) {
    const apnsId = response.headers.get("apns-id") ?? undefined;
    return apnsId ? { ok: true, status: 200, apnsId } : { ok: true, status: 200 };
  }

  let appleReason: string | undefined;
  try {
    const raw = await readBoundedText(response, MAX_APNS_ERROR_BYTES);
    if (raw) {
      const parsed = JSON.parse(raw) as { reason?: unknown };
      if (typeof parsed.reason === "string") {
        appleReason = parsed.reason;
      }
    }
  } catch {
    // Ignore unparseable Apple error body.
  }

  if (response.status === 410) {
    return { ok: false, status: 410, reason: "Unregistered" };
  }

  if (response.status === 400 && appleReason === "BadDeviceToken") {
    return { ok: false, status: 400, reason: "BadDeviceToken" };
  }

  if (response.status === 429) {
    return { ok: false, status: 429, error: "apns_rate_limited", apnsReason: appleReason };
  }

  return { ok: false, status: 502, error: "apns_delivery_failed", apnsReason: appleReason };
}
