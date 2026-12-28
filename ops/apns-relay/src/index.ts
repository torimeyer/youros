import {
  extractBearerToken,
  mintRelayToken,
  sha256Hex,
  timingSafeEqualAscii,
  validateApnsToken,
  validateEnvironment,
  verifyRelayToken,
} from "./auth.ts";
import {
  ALLOWED_PUSH_FIELDS,
  FORBIDDEN_PUSH_FIELDS,
  isAllowedEventType,
} from "./events.ts";
import { ApnsJwtCache, sendApnsPush, validateDeviceCheckToken } from "./apns.ts";
import { RateLimiter } from "./rateLimit.ts";

export interface Env {
  APNS_BUNDLE_ID?: string;
  APP_ATTEST_MODE?: string;
  APNS_KEY_P8?: string;
  APNS_KEY_ID?: string;
  APNS_TEAM_ID?: string;
  RELAY_SIGNING_SECRET?: string;
}

export interface WorkerDependencies {
  fetchFn?: typeof fetch;
  rateLimiter?: RateLimiter;
  jwtCache?: ApnsJwtCache;
  nowMs?: () => number;
}

const DEFAULT_BUNDLE_ID = "com.getyouros.companion";
const ALLOWED_CORS_ORIGIN = "capacitor://localhost";
const MAX_REGISTER_BODY_BYTES = 16 * 1024;
const MAX_PUSH_BODY_BYTES = 4 * 1024;
const ALLOWED_REGISTER_FIELDS: ReadonlySet<string> = new Set([
  "apns_token",
  "bundle_id",
  "environment",
  "device_token",
  "app_attest",
]);
const DEVICE_CHECK_BASE64_RE = /^[A-Za-z0-9+/=_-]{16,16384}$/;

export function corsHeaders(
  request: Request,
  allowedMethods = "POST, OPTIONS",
): Record<string, string> {
  if (request.headers.get("origin") === ALLOWED_CORS_ORIGIN) {
    return {
      "access-control-allow-origin": ALLOWED_CORS_ORIGIN,
      "access-control-allow-methods": allowedMethods,
      "access-control-allow-headers": "Content-Type",
      "access-control-max-age": "86400",
      vary: "Origin",
    };
  }
  return { vary: "Origin" };
}

function handleCorsPreflight(
  request: Request,
  allowedMethods = "POST, OPTIONS",
): Response {
  const headers = corsHeaders(request, allowedMethods);
  if (request.headers.get("origin") === ALLOWED_CORS_ORIGIN) {
    return new Response(null, {
      status: 204,
      headers: {
        "cache-control": "no-store",
        "x-content-type-options": "nosniff",
        ...headers,
      },
    });
  }
  return jsonResponse(403, { ok: false, error: "origin_not_allowed" }, headers);
}

function jsonResponse(
  status: number,
  body: Record<string, unknown>,
  extraHeaders: Record<string, string> = {},
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      ...extraHeaders,
    },
  });
}

type ReadJsonResult =
  | { ok: true; data: Record<string, unknown> }
  | { ok: false; status: 400 | 413 | 415; error: string };

async function readBoundedJsonObject(
  request: Request,
  maxBytes: number,
): Promise<ReadJsonResult> {
  const contentType = request.headers.get("content-type");
  if (contentType && !contentType.toLowerCase().includes("application/json")) {
    return { ok: false, status: 415, error: "unsupported_media_type" };
  }

  const contentLengthHeader = request.headers.get("content-length");
  if (contentLengthHeader) {
    const declared = Number(contentLengthHeader);
    if (Number.isFinite(declared) && declared > maxBytes) {
      return { ok: false, status: 413, error: "payload_too_large" };
    }
  }

  if (!request.body) {
    return { ok: false, status: 400, error: "empty_body" };
  }

  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      if (!value) {
        continue;
      }
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel().catch(() => {});
        return { ok: false, status: 413, error: "payload_too_large" };
      }
      chunks.push(value);
    }
  } catch {
    return { ok: false, status: 400, error: "invalid_body" };
  }

  const combined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder().decode(combined));
  } catch {
    return { ok: false, status: 400, error: "invalid_json" };
  }

  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ok: false, status: 400, error: "invalid_json_object" };
  }

  return { ok: true, data: parsed as Record<string, unknown> };
}

function getExpectedBundleId(env: Env): string {
  const configured = env.APNS_BUNDLE_ID?.trim();
  return configured && configured.length > 0 ? configured : DEFAULT_BUNDLE_ID;
}

type AttestMode = "devicecheck" | "dev";

function resolveAttestMode(rawMode: string | undefined): AttestMode {
  // Fail closed: only explicit "dev" skips Apple DeviceCheck (local simulator testing only).
  if (rawMode?.trim().toLowerCase() === "dev") {
    return "dev";
  }
  return "devicecheck";
}

function validateDeviceCheckField(rawDeviceToken: unknown): string | null {
  if (typeof rawDeviceToken !== "string") {
    return null;
  }
  const trimmed = rawDeviceToken.trim();
  if (!DEVICE_CHECK_BASE64_RE.test(trimmed)) {
    return null;
  }
  return trimmed;
}

function validateOptionalAppAttestShape(
  rawAttest: unknown,
): { ok: true } | { ok: false; status: 400; error: string } {
  if (rawAttest === undefined || rawAttest === null) {
    return { ok: true };
  }
  if (typeof rawAttest !== "object" || Array.isArray(rawAttest)) {
    return { ok: false, status: 400, error: "invalid_app_attest" };
  }
  const attestObj = rawAttest as Record<string, unknown>;
  if (attestObj.key_id !== undefined && typeof attestObj.key_id !== "string") {
    return { ok: false, status: 400, error: "invalid_app_attest" };
  }
  if (attestObj.attestation !== undefined && typeof attestObj.attestation !== "string") {
    return { ok: false, status: 400, error: "invalid_app_attest" };
  }
  return { ok: true };
}

export function createWorker(deps: WorkerDependencies = {}) {
  const rateLimiter = deps.rateLimiter ?? new RateLimiter({ nowMs: deps.nowMs });
  const jwtCache = deps.jwtCache ?? new ApnsJwtCache();
  const nowMs = deps.nowMs ?? (() => Date.now());

  async function handleRegister(request: Request, env: Env): Promise<Response> {
    const registerCors = corsHeaders(request);
    const registerJson = (
      status: number,
      body: Record<string, unknown>,
      extraHeaders: Record<string, string> = {},
    ): Response => jsonResponse(status, body, { ...registerCors, ...extraHeaders });

    const secret = env.RELAY_SIGNING_SECRET?.trim() ?? "";
    if (secret.length < 16) {
      return registerJson(500, { ok: false, error: "relay_not_configured" });
    }

    const clientIp =
      request.headers.get("cf-connecting-ip") ??
      request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() ??
      "unknown";
    const rateDecision = await rateLimiter.checkRegister(clientIp, secret);
    if (!rateDecision.allowed) {
      return registerJson(
        429,
        {
          ok: false,
          error: "rate_limited",
          retry_after: rateDecision.retryAfterSeconds,
        },
        { "retry-after": String(rateDecision.retryAfterSeconds) },
      );
    }

    const bodyResult = await readBoundedJsonObject(request, MAX_REGISTER_BODY_BYTES);
    if (!bodyResult.ok) {
      return registerJson(bodyResult.status, { ok: false, error: bodyResult.error });
    }

    const body = bodyResult.data;
    for (const key of Object.keys(body)) {
      if (!ALLOWED_REGISTER_FIELDS.has(key)) {
        return registerJson(400, { ok: false, error: "unexpected_field" });
      }
    }

    const expectedBundleId = getExpectedBundleId(env);
    if (typeof body.bundle_id !== "string" || body.bundle_id !== expectedBundleId) {
      return registerJson(403, { ok: false, error: "invalid_bundle_id" });
    }

    const normalizedToken = validateApnsToken(body.apns_token);
    if (!normalizedToken) {
      return registerJson(400, { ok: false, error: "invalid_apns_token" });
    }

    const environment = validateEnvironment(body.environment);
    if (!environment) {
      return registerJson(400, { ok: false, error: "invalid_environment" });
    }

    const attestShape = validateOptionalAppAttestShape(body.app_attest);
    if (!attestShape.ok) {
      return registerJson(attestShape.status, { ok: false, error: attestShape.error });
    }

    const attestMode = resolveAttestMode(env.APP_ATTEST_MODE);
    if (attestMode === "devicecheck") {
      const deviceToken = validateDeviceCheckField(body.device_token);
      if (!deviceToken) {
        return registerJson(403, { ok: false, error: "device_check_required" });
      }

      const keyP8 = env.APNS_KEY_P8?.trim() ?? "";
      const keyId = env.APNS_KEY_ID?.trim() ?? "";
      const teamId = env.APNS_TEAM_ID?.trim() ?? "";
      if (!keyP8 || !keyId || !teamId) {
        return registerJson(500, { ok: false, error: "apns_not_configured" });
      }

      const dcResult = await validateDeviceCheckToken({
        deviceToken,
        environment,
        credentials: { keyP8, keyId, teamId },
        fetchFn: deps.fetchFn,
        jwtCache,
        nowMs,
      });
      if (!dcResult.ok) {
        return registerJson(dcResult.status, { ok: false, error: dcResult.error });
      }
    }

    const minted = await mintRelayToken({
      apnsToken: normalizedToken,
      bundleId: expectedBundleId,
      environment,
      secret,
      nowMs: nowMs(),
    });

    return registerJson(200, {
      ok: true,
      relay_token: minted.relay_token,
      token_id: minted.token_id,
    });
  }

  async function handlePush(request: Request, env: Env): Promise<Response> {
    const secret = env.RELAY_SIGNING_SECRET?.trim() ?? "";
    if (secret.length < 16) {
      return jsonResponse(500, { ok: false, error: "relay_not_configured" });
    }

    const bearerToken = extractBearerToken(request.headers.get("authorization"));
    if (!bearerToken) {
      return jsonResponse(401, { ok: false, error: "missing_authorization" });
    }

    const verified = await verifyRelayToken({
      token: bearerToken,
      secret,
      nowSec: Math.floor(nowMs() / 1000),
    });
    if (!verified.ok) {
      return jsonResponse(verified.status, { ok: false, error: verified.error });
    }

    const expectedBundleId = getExpectedBundleId(env);
    if (verified.payload.bid !== expectedBundleId) {
      return jsonResponse(403, { ok: false, error: "bundle_id_mismatch" });
    }

    const bodyResult = await readBoundedJsonObject(request, MAX_PUSH_BODY_BYTES);
    if (!bodyResult.ok) {
      return jsonResponse(bodyResult.status, { ok: false, error: bodyResult.error });
    }

    const body = bodyResult.data;
    for (const key of Object.keys(body)) {
      if (FORBIDDEN_PUSH_FIELDS.has(key)) {
        return jsonResponse(400, {
          ok: false,
          error: "arbitrary_payload_rejected",
          detail: "Relay only accepts fixed event_type values and never forwards custom text or URLs.",
        });
      }
      if (!ALLOWED_PUSH_FIELDS.has(key)) {
        return jsonResponse(400, { ok: false, error: "unexpected_field" });
      }
    }

    if (!isAllowedEventType(body.event_type)) {
      return jsonResponse(400, { ok: false, error: "invalid_event_type" });
    }

    const normalizedToken = validateApnsToken(body.apns_token);
    if (!normalizedToken) {
      return jsonResponse(400, { ok: false, error: "invalid_apns_token" });
    }

    const environment = validateEnvironment(body.environment);
    if (!environment) {
      return jsonResponse(400, { ok: false, error: "invalid_environment" });
    }

    if (body.bundle_id !== undefined) {
      if (typeof body.bundle_id !== "string" || body.bundle_id !== expectedBundleId) {
        return jsonResponse(403, { ok: false, error: "bundle_id_mismatch" });
      }
    }

    if (environment !== verified.payload.env) {
      return jsonResponse(403, { ok: false, error: "environment_mismatch" });
    }

    const computedHash = await sha256Hex(normalizedToken);
    if (!timingSafeEqualAscii(computedHash, verified.payload.apns_hash)) {
      return jsonResponse(403, { ok: false, error: "device_token_mismatch" });
    }

    const rateDecision = rateLimiter.checkPush(verified.payload.apns_hash, body.event_type);
    if (!rateDecision.allowed) {
      return jsonResponse(
        429,
        {
          ok: false,
          error: "rate_limited",
          retry_after: rateDecision.retryAfterSeconds,
        },
        { "retry-after": String(rateDecision.retryAfterSeconds) },
      );
    }

    const keyP8 = env.APNS_KEY_P8?.trim() ?? "";
    const keyId = env.APNS_KEY_ID?.trim() ?? "";
    const teamId = env.APNS_TEAM_ID?.trim() ?? "";
    if (!keyP8 || !keyId || !teamId) {
      return jsonResponse(500, { ok: false, error: "apns_not_configured" });
    }

    const apnsResult = await sendApnsPush({
      apnsToken: normalizedToken,
      bundleId: expectedBundleId,
      environment,
      eventType: body.event_type,
      credentials: { keyP8, keyId, teamId },
      fetchFn: deps.fetchFn,
      jwtCache,
      nowMs,
    });

    if (apnsResult.ok) {
      return jsonResponse(200, {
        ok: true,
        ...(apnsResult.apnsId ? { apns_id: apnsResult.apnsId } : {}),
      });
    }

    if (apnsResult.status === 410) {
      return jsonResponse(410, { ok: false, reason: "Unregistered" });
    }

    if (apnsResult.status === 400) {
      return jsonResponse(400, { ok: false, reason: apnsResult.reason });
    }

    return jsonResponse(apnsResult.status, {
      ok: false,
      error: apnsResult.error,
    });
  }

  return {
    async fetch(request: Request, env: Env): Promise<Response> {
      const url = new URL(request.url);
      const { pathname } = url;

      if (pathname === "/health") {
        if (request.method === "OPTIONS") {
          return handleCorsPreflight(request, "GET, OPTIONS");
        }
        if (request.method !== "GET") {
          return jsonResponse(
            405,
            { ok: false, error: "method_not_allowed" },
            { allow: "GET, OPTIONS", ...corsHeaders(request, "GET, OPTIONS") },
          );
        }
        return jsonResponse(
          200,
          { ok: true, service: "youros-apns-relay" },
          corsHeaders(request, "GET, OPTIONS"),
        );
      }

      if (pathname === "/v1/register") {
        if (request.method === "OPTIONS") {
          return handleCorsPreflight(request, "POST, OPTIONS");
        }
        if (request.method !== "POST") {
          return jsonResponse(
            405,
            { ok: false, error: "method_not_allowed" },
            { allow: "POST, OPTIONS", ...corsHeaders(request) },
          );
        }
        return handleRegister(request, env);
      }

      if (pathname === "/v1/push") {
        if (request.method !== "POST") {
          return jsonResponse(405, { ok: false, error: "method_not_allowed" }, { allow: "POST" });
        }
        return handlePush(request, env);
      }

      return jsonResponse(404, { ok: false, error: "not_found" });
    },
  };
}

export default createWorker();
