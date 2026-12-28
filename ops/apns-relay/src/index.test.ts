import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it, before } from "node:test";
import { createWorker, type Env } from "./index.ts";
import { getApnsJwt, ApnsJwtCache } from "./apns.ts";
import { RateLimiter } from "./rateLimit.ts";
import { base64UrlDecode, mintRelayToken, verifyRelayToken } from "./auth.ts";

const SAMPLE_TOKEN_A = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90";
const SAMPLE_TOKEN_B = "f0e1d2c3b4a5968778695a4b3c2d1e0ff0e1d2c3b4a5968778695a4b3c2d1e0f";
const TEST_SECRET = "test-relay-signing-secret-with-high-entropy-0123456789abcdef";
const TEST_KEY_ID = "TESTKEY123";
const TEST_TEAM_ID = "TESTTEAM99";
const BUNDLE_ID = "com.getyouros.companion";

interface GeneratedKeyPair {
  pkcs8Pem: string;
  publicKey: CryptoKey;
}

async function generateTestP256KeyPair(): Promise<GeneratedKeyPair> {
  const pair = await crypto.subtle.generateKey(
    { name: "ECDSA", namedCurve: "P-256" },
    true,
    ["sign", "verify"],
  );
  const pkcs8 = new Uint8Array(await crypto.subtle.exportKey("pkcs8", pair.privateKey));
  const b64 = Buffer.from(pkcs8).toString("base64");
  const lines = b64.match(/.{1,64}/g) ?? [b64];
  const pkcs8Pem = [
    ["-----BEGIN", "PRIVATE KEY-----"].join(" "),
    ...lines,
    ["-----END", "PRIVATE KEY-----"].join(" "),
  ].join("\n");
  return { pkcs8Pem, publicKey: pair.publicKey };
}

function makeEnv(pkcs8Pem: string, overrides: Partial<Env> = {}): Env {
  return {
    APNS_BUNDLE_ID: BUNDLE_ID,
    APP_ATTEST_MODE: "dev",
    APNS_KEY_P8: pkcs8Pem,
    APNS_KEY_ID: TEST_KEY_ID,
    APNS_TEAM_ID: TEST_TEAM_ID,
    RELAY_SIGNING_SECRET: TEST_SECRET,
    ...overrides,
  };
}

function makeJsonRequest(
  path: string,
  body: unknown,
  headers: Record<string, string> = {},
): Request {
  return new Request(`https://relay.getyouros.test${path}`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "cf-connecting-ip": "203.0.113.10",
      ...headers,
    },
    body: JSON.stringify(body),
  });
}

describe("yourOS APNs Push Relay Worker", () => {
  let testKeyPair: GeneratedKeyPair;

  before(async () => {
    testKeyPair = await generateTestP256KeyPair();
  });

  it("responds to GET /health with service identity", async () => {
    const worker = createWorker();
    const res = await worker.fetch(
      new Request("https://relay.getyouros.test/health", { method: "GET" }),
      makeEnv(testKeyPair.pkcs8Pem),
    );
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("cache-control"), "no-store");
    const json = await res.json();
    assert.deepEqual(json, { ok: true, service: "youros-apns-relay" });
  });

  it("returns 404 for unknown routes and 405 for wrong methods", async () => {
    const worker = createWorker();
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const notFound = await worker.fetch(
      new Request("https://relay.getyouros.test/v1/unknown", { method: "GET" }),
      env,
    );
    assert.equal(notFound.status, 404);

    const wrongMethod = await worker.fetch(
      new Request("https://relay.getyouros.test/v1/push", { method: "GET" }),
      env,
    );
    assert.equal(wrongMethod.status, 405);
    assert.equal(wrongMethod.headers.get("allow"), "POST");
  });

  it("completes register + push flow for every allowlisted event_type with fixed copy", async () => {
    const captured: Array<{ url: string; headers: Headers; body: Record<string, unknown> }> = [];
    const mockFetch: typeof fetch = async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const headers = new Headers(init?.headers);
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      captured.push({ url, headers, body });
      return new Response(null, { status: 200, headers: { "apns-id": "apns-msg-123" } });
    };

    const worker = createWorker({
      fetchFn: mockFetch,
      rateLimiter: new RateLimiter({ pushPerDevicePerMinute: 20, pushPerDevicePerHour: 100 }),
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    assert.equal(regRes.status, 200);
    const regJson = (await regRes.json()) as { ok: boolean; relay_token: string; token_id: string };
    assert.equal(regJson.ok, true);
    assert.ok(regJson.relay_token.startsWith("v1."));
    assert.equal(regJson.relay_token.split(".").length, 3);
    assert.ok(regJson.token_id.length >= 32);

    const expectedEvents: Array<{
      event_type: string;
      body: string;
      interruptionLevel: string;
      priority: string;
    }> = [
      {
        event_type: "approval_needed",
        body: "An agent needs your approval",
        interruptionLevel: "active",
        priority: "10",
      },
      {
        event_type: "agent_done",
        body: "An agent finished its work",
        interruptionLevel: "active",
        priority: "5",
      },
      {
        event_type: "agent_error",
        body: "An agent ran into an issue",
        interruptionLevel: "active",
        priority: "10",
      },
      {
        event_type: "agent_attention",
        body: "yourOS has an update for you",
        interruptionLevel: "active",
        priority: "5",
      },
      {
        event_type: "test",
        body: "Notifications are connected!",
        interruptionLevel: "active",
        priority: "10",
      },
    ];

    for (const expected of expectedEvents) {
      const pushRes = await worker.fetch(
        makeJsonRequest(
          "/v1/push",
          {
            apns_token: SAMPLE_TOKEN_A,
            environment: "production",
            event_type: expected.event_type,
          },
          { authorization: `Bearer ${regJson.relay_token}` },
        ),
        env,
      );
      assert.equal(pushRes.status, 200);
      const pushJson = (await pushRes.json()) as { ok: boolean; apns_id?: string };
      assert.equal(pushJson.ok, true);
      assert.equal(pushJson.apns_id, "apns-msg-123");
    }

    assert.equal(captured.length, expectedEvents.length);
    for (let i = 0; i < expectedEvents.length; i++) {
      const call = captured[i]!;
      const expected = expectedEvents[i]!;
      assert.equal(call.url, `https://api.push.apple.com/3/device/${SAMPLE_TOKEN_A}`);
      assert.equal(call.headers.get("apns-topic"), BUNDLE_ID);
      assert.equal(call.headers.get("apns-push-type"), "alert");
      assert.equal(call.headers.get("apns-priority"), expected.priority);
      assert.ok(call.headers.get("authorization")?.startsWith("bearer "));
      assert.deepEqual(call.body, {
        aps: {
          alert: {
            title: "yourOS",
            body: expected.body,
          },
          sound: "default",
          "interruption-level": expected.interruptionLevel,
        },
        event_type: expected.event_type,
      });
    }
  });

  it("routes sandbox vs production pushes to the matching Apple APNs host", async () => {
    const urls: string[] = [];
    const mockFetch: typeof fetch = async (input) => {
      urls.push(typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url);
      return new Response(null, { status: 200 });
    };
    const worker = createWorker({ fetchFn: mockFetch });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    for (const environment of ["sandbox", "production"] as const) {
      const regRes = await worker.fetch(
        makeJsonRequest("/v1/register", {
          apns_token: SAMPLE_TOKEN_A,
          bundle_id: BUNDLE_ID,
          environment,
        }),
        env,
      );
      const { relay_token } = (await regRes.json()) as { relay_token: string };

      const pushRes = await worker.fetch(
        makeJsonRequest(
          "/v1/push",
          {
            apns_token: SAMPLE_TOKEN_A,
            environment,
            event_type: "test",
          },
          { authorization: `Bearer ${relay_token}` },
        ),
        env,
      );
      assert.equal(pushRes.status, 200);
    }

    assert.deepEqual(urls, [
      `https://api.sandbox.push.apple.com/3/device/${SAMPLE_TOKEN_A}`,
      `https://api.push.apple.com/3/device/${SAMPLE_TOKEN_A}`,
    ]);
  });

  it("normalizes uppercase and lowercase hex APNs tokens consistently", async () => {
    const urls: string[] = [];
    const mockFetch: typeof fetch = async (input) => {
      urls.push(typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url);
      return new Response(null, { status: 200 });
    };
    const worker = createWorker({ fetchFn: mockFetch });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A.toUpperCase(),
        bundle_id: BUNDLE_ID,
        environment: "sandbox",
      }),
      env,
    );
    assert.equal(regRes.status, 200);
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    const pushRes = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A.toLowerCase(),
          environment: "sandbox",
          event_type: "agent_done",
        },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(pushRes.status, 200);
    assert.deepEqual(urls, [`https://api.sandbox.push.apple.com/3/device/${SAMPLE_TOKEN_A}`]);
  });

  it("rejects raw title, body, message, url, and unknown event_type with HTTP 400", async () => {
    let fetchCalled = false;
    const mockFetch: typeof fetch = async () => {
      fetchCalled = true;
      return new Response(null, { status: 200 });
    };
    const worker = createWorker({ fetchFn: mockFetch });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    const badPayloads = [
      { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test", title: "Custom title" },
      { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test", body: "Secret prompt text" },
      { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test", message: "Leaked message" },
      { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test", url: "https://evil.example" },
      { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "custom_event" },
      { apns_token: SAMPLE_TOKEN_A, environment: "production" },
      { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test", extra_field: 123 },
    ];

    for (const payload of badPayloads) {
      const res = await worker.fetch(
        makeJsonRequest("/v1/push", payload, { authorization: `Bearer ${relay_token}` }),
        env,
      );
      assert.equal(res.status, 400, `Expected 400 for payload ${JSON.stringify(payload)}`);
    }

    assert.equal(fetchCalled, false, "Apple APNs must never be called for rejected payloads");
  });

  it("rejects wrong bundle_id on register with 403 and defaults to Apple DeviceCheck verification", async () => {
    const sampleDeviceCheckToken = Buffer.from("apple-devicecheck-token-bytes-0123456789").toString(
      "base64",
    );
    const devCalls: Array<{ url: string; headers: Headers; body: Record<string, unknown> }> = [];
    const mockFetch: typeof fetch = async (input, init) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
      const headers = new Headers(init?.headers);
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      devCalls.push({ url, headers, body });
      return new Response(null, { status: 200 });
    };

    const worker = createWorker({ fetchFn: mockFetch });
    const envDev = makeEnv(testKeyPair.pkcs8Pem, { APP_ATTEST_MODE: "dev" });

    // Wrong bundle_id is always rejected with 403 even in dev mode
    const wrongBundle = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: "com.evil.otherapp",
        environment: "production",
      }),
      envDev,
    );
    assert.equal(wrongBundle.status, 403);
    assert.equal(devCalls.length, 0);

    // Explicit dev mode allows local simulator registration without device_token or Apple call
    const devOk = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "sandbox",
      }),
      envDev,
    );
    assert.equal(devOk.status, 200);
    assert.equal(devCalls.length, 0);

    // Production default (APP_ATTEST_MODE unset) MUST require device_token and reject missing with 403
    const envProdDefault = makeEnv(testKeyPair.pkcs8Pem, { APP_ATTEST_MODE: undefined });
    const missingDeviceToken = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      envProdDefault,
    );
    assert.equal(missingDeviceToken.status, 403);
    assert.equal(devCalls.length, 0);

    // Unknown APP_ATTEST_MODE value must fail closed to devicecheck
    const envUnknownMode = makeEnv(testKeyPair.pkcs8Pem, { APP_ATTEST_MODE: "permissive" });
    const failClosed = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      envUnknownMode,
    );
    assert.equal(failClosed.status, 403);
    assert.equal(devCalls.length, 0);

    // Production default calls Apple DeviceCheck (sandbox -> development host, production -> prod host)
    for (const environment of ["sandbox", "production"] as const) {
      const regOk = await worker.fetch(
        makeJsonRequest("/v1/register", {
          apns_token: SAMPLE_TOKEN_A,
          bundle_id: BUNDLE_ID,
          environment,
          device_token: sampleDeviceCheckToken,
        }),
        envProdDefault,
      );
      assert.equal(regOk.status, 200);
      const regJson = (await regOk.json()) as { ok: boolean; relay_token: string; token_id: string };
      assert.equal(regJson.ok, true);
      assert.ok(regJson.relay_token.startsWith("v1."));
    }

    assert.equal(devCalls.length, 2);
    assert.equal(
      devCalls[0]!.url,
      "https://api.development.devicecheck.apple.com/v1/validate_device_token",
    );
    assert.equal(
      devCalls[1]!.url,
      "https://api.devicecheck.apple.com/v1/validate_device_token",
    );

    // Verify ES256 Bearer JWT and payload format sent to Apple DeviceCheck
    for (const call of devCalls) {
      const auth = call.headers.get("authorization") ?? "";
      assert.ok(auth.startsWith("Bearer "));
      const jwt = auth.slice("Bearer ".length);
      const jwtParts = jwt.split(".");
      assert.equal(jwtParts.length, 3);
      const sigBytes = base64UrlDecode(jwtParts[2]!);
      assert.ok(sigBytes !== null);
      const valid = await crypto.subtle.verify(
        { name: "ECDSA", hash: "SHA-256" },
        testKeyPair.publicKey,
        sigBytes,
        new TextEncoder().encode(`${jwtParts[0]}.${jwtParts[1]}`),
      );
      assert.equal(valid, true);
      assert.equal(call.body.device_token, sampleDeviceCheckToken);
      assert.equal(typeof call.body.transaction_id, "string");
      assert.ok(String(call.body.transaction_id).length >= 32);
      assert.equal(typeof call.body.timestamp, "number");
    }

    // Rejects with 403 when Apple DeviceCheck responds with 400 or 401
    for (const appleStatus of [400, 401]) {
      const rejectingWorker = createWorker({
        fetchFn: async () => new Response("Bad Device Token", { status: appleStatus }),
      });
      const rejected = await rejectingWorker.fetch(
        makeJsonRequest("/v1/register", {
          apns_token: SAMPLE_TOKEN_A,
          bundle_id: BUNDLE_ID,
          environment: "production",
          device_token: sampleDeviceCheckToken,
        }),
        makeEnv(testKeyPair.pkcs8Pem, { APP_ATTEST_MODE: "devicecheck" }),
      );
      assert.equal(rejected.status, 403);
      const errJson = (await rejected.json()) as { ok: boolean; error: string };
      assert.equal(errJson.ok, false);
      assert.equal(errJson.error, "device_check_failed");
    }
  });

  it("rejects device ownership mismatch (wrong apns_token for valid relay_token) with 403", async () => {
    let fetchCalled = false;
    const worker = createWorker({
      fetchFn: async () => {
        fetchCalled = true;
        return new Response(null, { status: 200 });
      },
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    const pushRes = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_B,
          environment: "production",
          event_type: "approval_needed",
        },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(pushRes.status, 403);
    assert.equal(fetchCalled, false);
  });

  it("rejects tampered signature, missing auth, and wrong environment mismatch", async () => {
    const worker = createWorker({
      fetchFn: async () => new Response(null, { status: 200 }),
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "sandbox",
      }),
      env,
    );
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    // Missing Authorization header -> 401
    const missingAuth = await worker.fetch(
      makeJsonRequest("/v1/push", {
        apns_token: SAMPLE_TOKEN_A,
        environment: "sandbox",
        event_type: "test",
      }),
      env,
    );
    assert.equal(missingAuth.status, 401);

    // Tampered signature (middle byte flip) -> 401
    const parts = relay_token.split(".");
    const sig = parts[2]!;
    const midChar = sig[10] === "A" ? "B" : "A";
    const tamperedToken = `${parts[0]}.${parts[1]}.${sig.slice(0, 10)}${midChar}${sig.slice(11)}`;
    const tamperedRes = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A,
          environment: "sandbox",
          event_type: "test",
        },
        { authorization: `Bearer ${tamperedToken}` },
      ),
      env,
    );
    assert.equal(tamperedRes.status, 401);

    // Non-canonical trailing-bit mutation in base64url signature -> 401
    const b64Alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    const lastIdx = b64Alphabet.indexOf(sig.slice(-1));
    const malleableChar = b64Alphabet[lastIdx ^ 1]!;
    const malleableToken = `${parts[0]}.${parts[1]}.${sig.slice(0, -1)}${malleableChar}`;
    const malleableRes = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A,
          environment: "sandbox",
          event_type: "test",
        },
        { authorization: `Bearer ${malleableToken}` },
      ),
      env,
    );
    assert.equal(malleableRes.status, 401);

    // Tampered payload with original signature -> 401
    const tamperedPayloadB64 = Buffer.from(
      JSON.stringify({
        tid: "00000000-0000-4000-8000-000000000000",
        apns_hash: "0".repeat(64),
        env: "production",
        bid: BUNDLE_ID,
        iat: 1700000000,
      }),
    ).toString("base64url");
    const forgedToken = `v1.${tamperedPayloadB64}.${parts[2]}`;
    const forgedRes = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A,
          environment: "production",
          event_type: "test",
        },
        { authorization: `Bearer ${forgedToken}` },
      ),
      env,
    );
    assert.equal(forgedRes.status, 401);

    // Environment mismatch (token is sandbox, push requests production) -> 403
    const envMismatch = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A,
          environment: "production",
          event_type: "test",
        },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(envMismatch.status, 403);

    // Bundle ID mismatch when worker config changes -> 403
    const bundleMismatch = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A,
          environment: "sandbox",
          event_type: "test",
        },
        { authorization: `Bearer ${relay_token}` },
      ),
      makeEnv(testKeyPair.pkcs8Pem, { APNS_BUNDLE_ID: "com.getyouros.other" }),
    );
    assert.equal(bundleMismatch.status, 403);
  });

  it("enforces burst (5/min), sustained (30/hr) keyed by apns_hash across re-registrations, global ceiling, and register IP (10/hr) rate limits", async () => {
    let fakeNow = 1_750_000_000_000;
    const limiter = new RateLimiter({
      nowMs: () => fakeNow,
      registerPerIpPerHour: 10,
      pushPerDevicePerMinute: 5,
      pushPerDevicePerHour: 30,
      pushGlobalPerMinute: 500,
    });
    const worker = createWorker({
      fetchFn: async () => new Response(null, { status: 200 }),
      rateLimiter: limiter,
      nowMs: () => fakeNow,
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    // Register 10 times from one IP -> all 200; 11th -> 429 with Retry-After
    let relayToken = "";
    let earlierRelayToken = "";
    for (let i = 0; i < 10; i++) {
      const r = await worker.fetch(
        makeJsonRequest(
          "/v1/register",
          { apns_token: SAMPLE_TOKEN_A, bundle_id: BUNDLE_ID, environment: "production" },
          { "cf-connecting-ip": "198.51.100.42" },
        ),
        env,
      );
      assert.equal(r.status, 200);
      const j = (await r.json()) as { relay_token: string };
      if (i === 0) {
        earlierRelayToken = j.relay_token;
      }
      relayToken = j.relay_token;
    }
    assert.notEqual(relayToken, earlierRelayToken);

    const eleventh = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_A, bundle_id: BUNDLE_ID, environment: "production" },
        { "cf-connecting-ip": "198.51.100.42" },
      ),
      env,
    );
    assert.equal(eleventh.status, 429);
    assert.ok(Number(eleventh.headers.get("retry-after")) >= 1);

    // Different IP is still allowed to register
    const otherIp = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_B, bundle_id: BUNDLE_ID, environment: "production" },
        { "cf-connecting-ip": "198.51.100.99" },
      ),
      env,
    );
    assert.equal(otherIp.status, 200);

    // Push burst: 5/min allowed, 6th returns 429 with Retry-After
    for (let i = 0; i < 5; i++) {
      const p = await worker.fetch(
        makeJsonRequest(
          "/v1/push",
          { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_done" },
          { authorization: `Bearer ${relayToken}` },
        ),
        env,
      );
      assert.equal(p.status, 200);
    }
    const sixthBurst = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_done" },
        { authorization: `Bearer ${relayToken}` },
      ),
      env,
    );
    assert.equal(sixthBurst.status, 429);
    assert.ok(Number(sixthBurst.headers.get("retry-after")) >= 1);

    // Re-registering the same phone (different tid, same apns_hash) MUST NOT reset its rate limit
    const reregisterRes = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_A, bundle_id: BUNDLE_ID, environment: "production" },
        { "cf-connecting-ip": "198.51.100.77" },
      ),
      env,
    );
    assert.equal(reregisterRes.status, 200);
    const { relay_token: freshTokenSameDevice } = (await reregisterRes.json()) as {
      relay_token: string;
    };
    const bypassAttempt = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_done" },
        { authorization: `Bearer ${freshTokenSameDevice}` },
      ),
      env,
    );
    assert.equal(bypassAttempt.status, 429);

    // Push sustained hourly limit: send 25 more across 5 separate minutes (total 30 in the hour)
    for (let minute = 1; minute <= 5; minute++) {
      fakeNow += 61_000;
      for (let i = 0; i < 5; i++) {
        const p = await worker.fetch(
          makeJsonRequest(
            "/v1/push",
            { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_attention" },
            { authorization: `Bearer ${relayToken}` },
          ),
          env,
        );
        assert.equal(p.status, 200);
      }
    }
    // Next minute, burst window is fresh, but 31st push in the hour hits sustained limit -> 429
    fakeNow += 61_000;
    const thirtyFirst = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_attention" },
        { authorization: `Bearer ${freshTokenSameDevice}` },
      ),
      env,
    );
    assert.equal(thirtyFirst.status, 429);
    assert.ok(Number(thirtyFirst.headers.get("retry-after")) >= 1);

    // Global ceiling test with small global limit
    const globalLimiter = new RateLimiter({
      nowMs: () => fakeNow,
      pushPerDevicePerMinute: 10,
      pushPerDevicePerHour: 100,
      pushGlobalPerMinute: 2,
    });
    const globalWorker = createWorker({
      fetchFn: async () => new Response(null, { status: 200 }),
      rateLimiter: globalLimiter,
      nowMs: () => fakeNow,
    });
    const reg2 = await globalWorker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    const { relay_token: token2 } = (await reg2.json()) as { relay_token: string };
    for (let i = 0; i < 2; i++) {
      const okRes = await globalWorker.fetch(
        makeJsonRequest(
          "/v1/push",
          { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test" },
          { authorization: `Bearer ${token2}` },
        ),
        env,
      );
      assert.equal(okRes.status, 200);
    }
    const overGlobal = await globalWorker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test" },
        { authorization: `Bearer ${token2}` },
      ),
      env,
    );
    assert.equal(overGlobal.status, 429);
    assert.ok(Number(overGlobal.headers.get("retry-after")) >= 1);
  });

  it("signs valid ES256 APNs JWTs verifiable with P-256 public key and caches up to 50 minutes", async () => {
    let fakeNow = 1_750_000_000_000;
    const cache = new ApnsJwtCache();

    // Test with escaped \n PEM string as commonly pasted into secrets
    const escapedPem = testKeyPair.pkcs8Pem.replaceAll("\n", "\\n");
    const jwt1 = await getApnsJwt(
      { keyP8: escapedPem, keyId: TEST_KEY_ID, teamId: TEST_TEAM_ID },
      { cache, nowMs: () => fakeNow },
    );

    const parts = jwt1.split(".");
    assert.equal(parts.length, 3);
    const header = JSON.parse(Buffer.from(parts[0]!, "base64url").toString("utf8")) as {
      alg: string;
      kid: string;
    };
    const claims = JSON.parse(Buffer.from(parts[1]!, "base64url").toString("utf8")) as {
      iss: string;
      iat: number;
    };
    assert.deepEqual(header, { alg: "ES256", kid: TEST_KEY_ID });
    assert.deepEqual(claims, { iss: TEST_TEAM_ID, iat: Math.floor(fakeNow / 1000) });

    // Cryptographically verify the P-256 IEEE P1363 raw signature
    const sigBytes = base64UrlDecode(parts[2]!);
    assert.ok(sigBytes !== null);
    assert.equal(sigBytes.byteLength, 64);
    const signingInput = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
    const valid = await crypto.subtle.verify(
      { name: "ECDSA", hash: "SHA-256" },
      testKeyPair.publicKey,
      sigBytes,
      signingInput,
    );
    assert.equal(valid, true, "ES256 signature must verify against generated P-256 public key");

    // Cache hit at +49 minutes
    fakeNow += 49 * 60 * 1000;
    const jwtCached = await getApnsJwt(
      { keyP8: escapedPem, keyId: TEST_KEY_ID, teamId: TEST_TEAM_ID },
      { cache, nowMs: () => fakeNow },
    );
    assert.equal(jwtCached, jwt1);

    // Cache refresh at +51 minutes total
    fakeNow += 2 * 60 * 1000;
    const jwtRefreshed = await getApnsJwt(
      { keyP8: escapedPem, keyId: TEST_KEY_ID, teamId: TEST_TEAM_ID },
      { cache, nowMs: () => fakeNow },
    );
    assert.notEqual(jwtRefreshed, jwt1);
  });

  it("returns 410 only on Apple 410 Unregistered and 400 on Apple 400 BadDeviceToken", async () => {
    const scenarios = [
      {
        appleStatus: 410,
        appleBody: JSON.stringify({ reason: "Unregistered", timestamp: 1750000000 }),
        expectedStatus: 410,
        expectedBody: { ok: false, reason: "Unregistered" },
      },
      {
        appleStatus: 400,
        appleBody: JSON.stringify({ reason: "BadDeviceToken" }),
        expectedStatus: 400,
        expectedBody: { ok: false, reason: "BadDeviceToken" },
      },
      {
        appleStatus: 400,
        appleBody: JSON.stringify({ reason: "PayloadTooLarge" }),
        expectedStatus: 502,
        expectedBody: { ok: false, error: "apns_delivery_failed" },
      },
    ];

    for (const scenario of scenarios) {
      const worker = createWorker({
        fetchFn: async () =>
          new Response(scenario.appleBody, {
            status: scenario.appleStatus,
            headers: { "content-type": "application/json" },
          }),
      });
      const env = makeEnv(testKeyPair.pkcs8Pem);

      const regRes = await worker.fetch(
        makeJsonRequest("/v1/register", {
          apns_token: SAMPLE_TOKEN_A,
          bundle_id: BUNDLE_ID,
          environment: "production",
        }),
        env,
      );
      const { relay_token } = (await regRes.json()) as { relay_token: string };

      const pushRes = await worker.fetch(
        makeJsonRequest(
          "/v1/push",
          {
            apns_token: SAMPLE_TOKEN_A,
            environment: "production",
            event_type: "agent_error",
          },
          { authorization: `Bearer ${relay_token}` },
        ),
        env,
      );
      assert.equal(pushRes.status, scenario.expectedStatus);
      const json = await pushRes.json();
      assert.deepEqual(json, scenario.expectedBody);
    }
  });

  it("keeps Cloudflare observability disabled, workers_dev disabled, and DeviceCheck enabled in wrangler.toml", () => {
    const wranglerToml = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
    assert.match(wranglerToml, /^workers_dev = false$/m);
    assert.match(wranglerToml, /\[observability\]\s*\nenabled = false/);
    assert.match(wranglerToml, /\[observability\.traces\]\s*\nenabled = false/);
    assert.match(wranglerToml, /APP_ATTEST_MODE = "devicecheck"/);
    assert.match(wranglerToml, /push\.getyouros\.com/);
  });

  it("rejects malformed APNs tokens and oversized request bodies", async () => {
    const worker = createWorker();
    const env = makeEnv(testKeyPair.pkcs8Pem);

    for (const badToken of ["", "short", "z".repeat(64), "a".repeat(257), `${SAMPLE_TOKEN_A} `]) {
      const res = await worker.fetch(
        makeJsonRequest("/v1/register", {
          apns_token: badToken,
          bundle_id: BUNDLE_ID,
          environment: "production",
        }),
        env,
      );
      assert.equal(res.status, 400, `Expected 400 for bad token ${JSON.stringify(badToken)}`);
    }

    const hugeReq = new Request("https://relay.getyouros.test/v1/register", {
      method: "POST",
      headers: { "content-type": "application/json", "cf-connecting-ip": "203.0.113.55" },
      body: JSON.stringify({
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
        app_attest: { key_id: "k".repeat(20), attestation: "a".repeat(40_000) },
      }),
    });
    const hugeRes = await worker.fetch(hugeReq, env);
    assert.equal(hugeRes.status, 413);
  });

  it("returns 502 without leaking APNs device token when upstream APNs fetch fails", async () => {
    const worker = createWorker({
      fetchFn: async () => {
        throw new Error(`network failure contacting ${SAMPLE_TOKEN_A}`);
      },
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    const pushRes = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        {
          apns_token: SAMPLE_TOKEN_A,
          environment: "production",
          event_type: "approval_needed",
        },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(pushRes.status, 502);
    const rawBody = await pushRes.text();
    assert.equal(rawBody.includes(SAMPLE_TOKEN_A), false);
    assert.deepEqual(JSON.parse(rawBody), { ok: false, error: "apns_unreachable" });
  });

  it("handles strict CORS preflight on /v1/register and /health for capacitor://localhost only", async () => {
    const worker = createWorker();
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const okPreflight = await worker.fetch(
      new Request("https://relay.getyouros.test/v1/register", {
        method: "OPTIONS",
        headers: { origin: "capacitor://localhost" },
      }),
      env,
    );
    assert.equal(okPreflight.status, 204);
    assert.equal(okPreflight.headers.get("access-control-allow-origin"), "capacitor://localhost");
    assert.equal(okPreflight.headers.get("access-control-allow-methods"), "POST, OPTIONS");
    assert.equal(okPreflight.headers.get("access-control-allow-headers"), "Content-Type");
    assert.equal(okPreflight.headers.get("access-control-max-age"), "86400");
    assert.equal(okPreflight.headers.get("vary"), "Origin");

    const evilPreflight = await worker.fetch(
      new Request("https://relay.getyouros.test/v1/register", {
        method: "OPTIONS",
        headers: { origin: "https://evil.example" },
      }),
      env,
    );
    assert.equal(evilPreflight.status, 403);
    assert.equal(evilPreflight.headers.get("access-control-allow-origin"), null);
    assert.equal(evilPreflight.headers.get("vary"), "Origin");

    const healthOkPreflight = await worker.fetch(
      new Request("https://relay.getyouros.test/health", {
        method: "OPTIONS",
        headers: { origin: "capacitor://localhost" },
      }),
      env,
    );
    assert.equal(healthOkPreflight.status, 204);
    assert.equal(healthOkPreflight.headers.get("access-control-allow-origin"), "capacitor://localhost");
    assert.equal(healthOkPreflight.headers.get("vary"), "Origin");

    const healthEvilPreflight = await worker.fetch(
      new Request("https://relay.getyouros.test/health", {
        method: "OPTIONS",
        headers: { origin: "https://evil.example" },
      }),
      env,
    );
    assert.equal(healthEvilPreflight.status, 403);
    assert.equal(healthEvilPreflight.headers.get("access-control-allow-origin"), null);
    assert.equal(healthEvilPreflight.headers.get("vary"), "Origin");
  });

  it("includes CORS headers on all /v1/register responses for capacitor://localhost and never for untrusted origins", async () => {
    const trustedHeaders = { origin: "capacitor://localhost" };
    const untrustedHeaders = { origin: "https://evil.example" };
    const env = makeEnv(testKeyPair.pkcs8Pem);

    // 200 OK with trusted origin
    const worker = createWorker({
      rateLimiter: new RateLimiter({ registerPerIpPerHour: 1 }),
    });
    const okRes = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_A, bundle_id: BUNDLE_ID, environment: "production" },
        { ...trustedHeaders, "cf-connecting-ip": "198.51.100.1" },
      ),
      env,
    );
    assert.equal(okRes.status, 200);
    assert.equal(okRes.headers.get("access-control-allow-origin"), "capacitor://localhost");
    assert.equal(okRes.headers.get("vary"), "Origin");

    // 429 rate limited with trusted origin
    const rateLimitedRes = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_A, bundle_id: BUNDLE_ID, environment: "production" },
        { ...trustedHeaders, "cf-connecting-ip": "198.51.100.1" },
      ),
      env,
    );
    assert.equal(rateLimitedRes.status, 429);
    assert.equal(rateLimitedRes.headers.get("access-control-allow-origin"), "capacitor://localhost");

    // 400 bad request with trusted origin
    const badRes = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: "bad", bundle_id: BUNDLE_ID, environment: "production" },
        { ...trustedHeaders, "cf-connecting-ip": "198.51.100.2" },
      ),
      env,
    );
    assert.equal(badRes.status, 400);
    assert.equal(badRes.headers.get("access-control-allow-origin"), "capacitor://localhost");

    // 403 wrong bundle_id with trusted origin
    const forbiddenRes = await worker.fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_A, bundle_id: "com.evil.app", environment: "production" },
        { ...trustedHeaders, "cf-connecting-ip": "198.51.100.3" },
      ),
      env,
    );
    assert.equal(forbiddenRes.status, 403);
    assert.equal(forbiddenRes.headers.get("access-control-allow-origin"), "capacitor://localhost");

    // 413 payload too large with trusted origin
    const hugeRes = await worker.fetch(
      new Request("https://relay.getyouros.test/v1/register", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "cf-connecting-ip": "198.51.100.4",
          ...trustedHeaders,
        },
        body: JSON.stringify({
          apns_token: SAMPLE_TOKEN_A,
          bundle_id: BUNDLE_ID,
          environment: "production",
          app_attest: { key_id: "k".repeat(20), attestation: "a".repeat(40_000) },
        }),
      }),
      env,
    );
    assert.equal(hugeRes.status, 413);
    assert.equal(hugeRes.headers.get("access-control-allow-origin"), "capacitor://localhost");

    // 502 upstream DeviceCheck unreachable with trusted origin
    const upstreamFailWorker = createWorker({
      fetchFn: async () => {
        throw new Error("upstream unreachable");
      },
    });
    const dcFailRes = await upstreamFailWorker.fetch(
      makeJsonRequest(
        "/v1/register",
        {
          apns_token: SAMPLE_TOKEN_A,
          bundle_id: BUNDLE_ID,
          environment: "production",
          device_token: Buffer.from("apple-devicecheck-token-bytes-0123456789").toString("base64"),
        },
        { ...trustedHeaders, "cf-connecting-ip": "198.51.100.5" },
      ),
      makeEnv(testKeyPair.pkcs8Pem, { APP_ATTEST_MODE: "devicecheck" }),
    );
    assert.equal(dcFailRes.status, 502);
    assert.equal(dcFailRes.headers.get("access-control-allow-origin"), "capacitor://localhost");

    // Untrusted origin on POST /v1/register must NEVER receive Access-Control-Allow-Origin
    const untrustedRes = await createWorker().fetch(
      makeJsonRequest(
        "/v1/register",
        { apns_token: SAMPLE_TOKEN_A, bundle_id: BUNDLE_ID, environment: "production" },
        { ...untrustedHeaders, "cf-connecting-ip": "198.51.100.6" },
      ),
      env,
    );
    assert.equal(untrustedRes.status, 200);
    assert.equal(untrustedRes.headers.get("access-control-allow-origin"), null);
    assert.equal(untrustedRes.headers.get("vary"), "Origin");
  });

  it("embeds 30-day exp claim in minted relay tokens and rejects expired tokens with 401", async () => {
    const startSec = 1_750_000_000;
    const thirtyDaysSec = 30 * 24 * 60 * 60;
    let fakeNowMs = startSec * 1000;

    // Direct verifyRelayToken unit check with deterministic nowSec
    const minted = await mintRelayToken({
      apnsToken: SAMPLE_TOKEN_A,
      bundleId: BUNDLE_ID,
      environment: "production",
      secret: TEST_SECRET,
      nowMs: fakeNowMs,
    });
    assert.equal(minted.payload.iat, startSec);
    assert.equal(minted.payload.exp, startSec + thirtyDaysSec);

    const beforeExpiry = await verifyRelayToken({
      token: minted.relay_token,
      secret: TEST_SECRET,
      nowSec: startSec + thirtyDaysSec - 1,
    });
    assert.equal(beforeExpiry.ok, true);

    const atExpiry = await verifyRelayToken({
      token: minted.relay_token,
      secret: TEST_SECRET,
      nowSec: startSec + thirtyDaysSec,
    });
    assert.equal(atExpiry.ok, false);
    if (!atExpiry.ok) {
      assert.equal(atExpiry.status, 401);
    }

    // End-to-end Worker push check: valid before 30d, rejected with 401 after 30d
    const worker = createWorker({
      fetchFn: async () => new Response(null, { status: 200 }),
      nowMs: () => fakeNowMs,
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    assert.equal(regRes.status, 200);
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    // 29 days later -> still accepted
    fakeNowMs = (startSec + 29 * 24 * 60 * 60) * 1000;
    const validPush = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test" },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(validPush.status, 200);

    // 30 days + 1 second later -> rejected with 401
    fakeNowMs = (startSec + thirtyDaysSec + 1) * 1000;
    const expiredPush = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "test" },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(expiredPush.status, 401);
  });

  it("gives approval_needed its own burst bucket so routine updates cannot crowd out urgent approvals", async () => {
    const fakeNow = 1_750_000_000_000;
    const limiter = new RateLimiter({
      nowMs: () => fakeNow,
      pushPerDevicePerMinute: 5,
      pushApprovalPerDevicePerMinute: 10,
      pushPerDevicePerHour: 30,
      pushGlobalPerMinute: 500,
    });
    const worker = createWorker({
      fetchFn: async () => new Response(null, { status: 200 }),
      rateLimiter: limiter,
      nowMs: () => fakeNow,
    });
    const env = makeEnv(testKeyPair.pkcs8Pem);

    const regRes = await worker.fetch(
      makeJsonRequest("/v1/register", {
        apns_token: SAMPLE_TOKEN_A,
        bundle_id: BUNDLE_ID,
        environment: "production",
      }),
      env,
    );
    const { relay_token } = (await regRes.json()) as { relay_token: string };

    // Exhaust the routine 5/min burst bucket with agent_done pushes
    for (let i = 0; i < 5; i++) {
      const res = await worker.fetch(
        makeJsonRequest(
          "/v1/push",
          { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_done" },
          { authorization: `Bearer ${relay_token}` },
        ),
        env,
      );
      assert.equal(res.status, 200);
    }

    // 6th routine push is rate limited
    const sixthRoutine = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "agent_done" },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(sixthRoutine.status, 429);

    // Urgent approval_needed pushes still succeed in their own 10/min priority bucket
    for (let i = 0; i < 10; i++) {
      const approvalRes = await worker.fetch(
        makeJsonRequest(
          "/v1/push",
          { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "approval_needed" },
          { authorization: `Bearer ${relay_token}` },
        ),
        env,
      );
      assert.equal(approvalRes.status, 200, `Expected approval_needed #${i + 1} to succeed`);
    }

    // 11th approval_needed in the same minute hits the priority burst cap
    const eleventhApproval = await worker.fetch(
      makeJsonRequest(
        "/v1/push",
        { apns_token: SAMPLE_TOKEN_A, environment: "production", event_type: "approval_needed" },
        { authorization: `Bearer ${relay_token}` },
      ),
      env,
    );
    assert.equal(eleventhApproval.status, 429);
  });
});
