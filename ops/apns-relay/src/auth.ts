export type ApnsEnvironment = "sandbox" | "production";

export const RELAY_TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60;

export interface RelayTokenPayload {
  tid: string;
  apns_hash: string;
  env: ApnsEnvironment;
  bid: string;
  iat: number;
  exp: number;
}

export interface MintedRelayToken {
  relay_token: string;
  token_id: string;
  payload: RelayTokenPayload;
}

export type VerifyTokenResult =
  | { ok: true; payload: RelayTokenPayload }
  | { ok: false; status: 401; error: string };

const TOKEN_VERSION = "v1";
const APNS_TOKEN_HEX_RE = /^[0-9a-fA-F]{32,256}$/;
const BASE64URL_RE = /^[A-Za-z0-9_-]+$/;
const SHA256_HEX_RE = /^[0-9a-f]{64}$/;
const encoder = new TextEncoder();
const decoder = new TextDecoder();

export function validateApnsToken(value: unknown): string | null {
  if (typeof value !== "string" || !APNS_TOKEN_HEX_RE.test(value)) {
    return null;
  }
  return value.toLowerCase();
}

export function validateEnvironment(value: unknown): ApnsEnvironment | null {
  if (value === "sandbox" || value === "production") {
    return value;
  }
  return null;
}

export function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i++) {
    binary += String.fromCharCode(bytes[i]!);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

export function base64UrlDecode(input: string): Uint8Array | null {
  if (!input || !BASE64URL_RE.test(input)) {
    return null;
  }
  const padLength = (4 - (input.length % 4)) % 4;
  if (padLength === 3) {
    return null;
  }
  const base64 = input.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat(padLength);
  try {
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    if (base64UrlEncode(bytes) !== input) {
      return null;
    }
    return bytes;
  } catch {
    return null;
  }
}

export async function sha256Hex(input: string): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(input)));
  let hex = "";
  for (let i = 0; i < digest.length; i++) {
    hex += digest[i]!.toString(16).padStart(2, "0");
  }
  return hex;
}

export function timingSafeEqualAscii(a: string, b: string): boolean {
  const len = Math.max(a.length, b.length);
  let diff = a.length ^ b.length;
  for (let i = 0; i < len; i++) {
    const ca = i < a.length ? a.charCodeAt(i) : 0;
    const cb = i < b.length ? b.charCodeAt(i) : 0;
    diff |= ca ^ cb;
  }
  return diff === 0;
}

async function importHmacKey(secret: string): Promise<CryptoKey> {
  if (!secret || secret.length < 16) {
    throw new Error("RELAY_SIGNING_SECRET must be at least 16 characters.");
  }
  return crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

export async function mintRelayToken(params: {
  apnsToken: string;
  bundleId: string;
  environment: ApnsEnvironment;
  secret: string;
  nowMs?: number;
}): Promise<MintedRelayToken> {
  const normalized = validateApnsToken(params.apnsToken);
  if (!normalized) {
    throw new Error("Invalid APNs token format.");
  }
  const tid = crypto.randomUUID();
  const apns_hash = await sha256Hex(normalized);
  const iat = Math.floor((params.nowMs ?? Date.now()) / 1000);
  const exp = iat + RELAY_TOKEN_TTL_SECONDS;
  const payload: RelayTokenPayload = {
    tid,
    apns_hash,
    env: params.environment,
    bid: params.bundleId,
    iat,
    exp,
  };
  const payloadB64 = base64UrlEncode(encoder.encode(JSON.stringify(payload)));
  const signingInput = `${TOKEN_VERSION}.${payloadB64}`;
  const key = await importHmacKey(params.secret);
  const sigBytes = new Uint8Array(
    await crypto.subtle.sign("HMAC", key, encoder.encode(signingInput)),
  );
  const sigB64 = base64UrlEncode(sigBytes);
  return {
    relay_token: `${signingInput}.${sigB64}`,
    token_id: tid,
    payload,
  };
}

export function extractBearerToken(authorizationHeader: string | null): string | null {
  if (!authorizationHeader) {
    return null;
  }
  const trimmed = authorizationHeader.trim();
  const spaceIndex = trimmed.indexOf(" ");
  if (spaceIndex <= 0) {
    return null;
  }
  const scheme = trimmed.slice(0, spaceIndex);
  if (scheme.toLowerCase() !== "bearer") {
    return null;
  }
  const token = trimmed.slice(spaceIndex + 1).trim();
  return token.length > 0 ? token : null;
}

export async function verifyRelayToken(params: {
  token: string;
  secret: string;
  nowSec?: number;
}): Promise<VerifyTokenResult> {
  const parts = params.token.split(".");
  if (parts.length !== 3 || parts[0] !== TOKEN_VERSION) {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }
  const payloadB64 = parts[1]!;
  const sigB64 = parts[2]!;
  const sigBytes = base64UrlDecode(sigB64);
  if (!sigBytes || sigBytes.byteLength !== 32) {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }

  const key = await importHmacKey(params.secret);
  const signingInput = encoder.encode(`${TOKEN_VERSION}.${payloadB64}`);
  const isValid = await crypto.subtle.verify("HMAC", key, sigBytes, signingInput);
  if (!isValid) {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }

  const payloadBytes = base64UrlDecode(payloadB64);
  if (!payloadBytes) {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(decoder.decode(payloadBytes));
  } catch {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }

  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }

  const obj = parsed as Record<string, unknown>;
  const tid = obj.tid;
  const apns_hash = obj.apns_hash;
  const env = validateEnvironment(obj.env);
  const bid = obj.bid;
  const iat = obj.iat;
  const exp = obj.exp;

  if (
    typeof tid !== "string" ||
    tid.length < 16 ||
    tid.length > 128 ||
    typeof apns_hash !== "string" ||
    !SHA256_HEX_RE.test(apns_hash) ||
    env === null ||
    typeof bid !== "string" ||
    bid.length === 0 ||
    typeof iat !== "number" ||
    !Number.isFinite(iat) ||
    iat <= 0 ||
    typeof exp !== "number" ||
    !Number.isFinite(exp) ||
    exp <= iat
  ) {
    return { ok: false, status: 401, error: "invalid_relay_token" };
  }

  const nowSec = params.nowSec ?? Math.floor(Date.now() / 1000);
  if (nowSec >= exp) {
    return { ok: false, status: 401, error: "relay_token_expired" };
  }

  return {
    ok: true,
    payload: { tid, apns_hash, env, bid, iat, exp },
  };
}
