import { sha256Hex } from "./auth.ts";

export interface RateLimitConfig {
  nowMs?: () => number;
  registerPerIpPerHour?: number;
  pushPerDevicePerMinute?: number;
  pushApprovalPerDevicePerMinute?: number;
  pushPerDevicePerHour?: number;
  pushGlobalPerMinute?: number;
  maxBuckets?: number;
}

export type RateLimitScope =
  | "register_ip"
  | "push_device_burst"
  | "push_approval_burst"
  | "push_device_hourly"
  | "push_global";

export type RateLimitDecision =
  | { allowed: true }
  | { allowed: false; retryAfterSeconds: number; scope: RateLimitScope };

const ONE_MINUTE_MS = 60_000;
const ONE_HOUR_MS = 3_600_000;
const DEFAULT_REGISTER_PER_IP_PER_HOUR = 10;
const DEFAULT_PUSH_PER_DEVICE_PER_MINUTE = 5;
const DEFAULT_PUSH_APPROVAL_PER_DEVICE_PER_MINUTE = 10;
const DEFAULT_PUSH_PER_DEVICE_PER_HOUR = 30;
const DEFAULT_PUSH_GLOBAL_PER_MINUTE = 500;
const DEFAULT_MAX_BUCKETS = 10_000;

interface SlidingBucket {
  timestamps: number[];
}

export class RateLimiter {
  private readonly nowMs: () => number;
  private readonly registerPerIpPerHour: number;
  private readonly pushPerDevicePerMinute: number;
  private readonly pushApprovalPerDevicePerMinute: number;
  private readonly pushPerDevicePerHour: number;
  private readonly pushGlobalPerMinute: number;
  private readonly maxBuckets: number;

  private readonly registerBuckets = new Map<string, SlidingBucket>();
  private readonly pushDeviceMinuteBuckets = new Map<string, SlidingBucket>();
  private readonly pushApprovalMinuteBuckets = new Map<string, SlidingBucket>();
  private readonly pushDeviceHourBuckets = new Map<string, SlidingBucket>();
  private globalPushTimestamps: number[] = [];

  constructor(config: RateLimitConfig = {}) {
    this.nowMs = config.nowMs ?? (() => Date.now());
    this.registerPerIpPerHour = config.registerPerIpPerHour ?? DEFAULT_REGISTER_PER_IP_PER_HOUR;
    this.pushPerDevicePerMinute =
      config.pushPerDevicePerMinute ?? DEFAULT_PUSH_PER_DEVICE_PER_MINUTE;
    this.pushApprovalPerDevicePerMinute =
      config.pushApprovalPerDevicePerMinute ?? DEFAULT_PUSH_APPROVAL_PER_DEVICE_PER_MINUTE;
    this.pushPerDevicePerHour =
      config.pushPerDevicePerHour ?? DEFAULT_PUSH_PER_DEVICE_PER_HOUR;
    this.pushGlobalPerMinute = config.pushGlobalPerMinute ?? DEFAULT_PUSH_GLOBAL_PER_MINUTE;
    this.maxBuckets = config.maxBuckets ?? DEFAULT_MAX_BUCKETS;
  }

  async checkRegister(clientIp: string, salt: string): Promise<RateLimitDecision> {
    const now = this.nowMs();
    const key = await sha256Hex(`reg:${salt}:${clientIp || "unknown"}`);
    const retryAfter = this.peekBucketRetryAfter(
      this.registerBuckets,
      key,
      now,
      ONE_HOUR_MS,
      this.registerPerIpPerHour,
    );
    if (retryAfter !== null) {
      return { allowed: false, retryAfterSeconds: retryAfter, scope: "register_ip" };
    }
    this.recordBucket(this.registerBuckets, key, now, ONE_HOUR_MS);
    return { allowed: true };
  }

  checkPush(apnsHash: string, eventType?: string): RateLimitDecision {
    const now = this.nowMs();
    const isPriorityApproval = eventType === "approval_needed";
    const burstBuckets = isPriorityApproval
      ? this.pushApprovalMinuteBuckets
      : this.pushDeviceMinuteBuckets;
    const burstLimit = isPriorityApproval
      ? this.pushApprovalPerDevicePerMinute
      : this.pushPerDevicePerMinute;
    const burstScope: RateLimitScope = isPriorityApproval
      ? "push_approval_burst"
      : "push_device_burst";

    // Check all windows before recording so a rejected request does not consume tokens.
    const burstRetry = this.peekBucketRetryAfter(
      burstBuckets,
      apnsHash,
      now,
      ONE_MINUTE_MS,
      burstLimit,
    );
    if (burstRetry !== null) {
      return { allowed: false, retryAfterSeconds: burstRetry, scope: burstScope };
    }

    const hourRetry = this.peekBucketRetryAfter(
      this.pushDeviceHourBuckets,
      apnsHash,
      now,
      ONE_HOUR_MS,
      this.pushPerDevicePerHour,
    );
    if (hourRetry !== null) {
      return { allowed: false, retryAfterSeconds: hourRetry, scope: "push_device_hourly" };
    }

    this.pruneTimestamps(this.globalPushTimestamps, now - ONE_MINUTE_MS);
    if (this.globalPushTimestamps.length >= this.pushGlobalPerMinute) {
      const oldest = this.globalPushTimestamps[0] ?? now;
      const retryAfterSeconds = Math.max(1, Math.ceil((oldest + ONE_MINUTE_MS - now) / 1000));
      return { allowed: false, retryAfterSeconds, scope: "push_global" };
    }

    this.recordBucket(burstBuckets, apnsHash, now, ONE_MINUTE_MS);
    this.recordBucket(this.pushDeviceHourBuckets, apnsHash, now, ONE_HOUR_MS);
    this.globalPushTimestamps.push(now);
    return { allowed: true };
  }

  private peekBucketRetryAfter(
    map: Map<string, SlidingBucket>,
    key: string,
    now: number,
    windowMs: number,
    limit: number,
  ): number | null {
    const bucket = map.get(key);
    if (!bucket) {
      return null;
    }
    this.pruneTimestamps(bucket.timestamps, now - windowMs);
    if (bucket.timestamps.length === 0) {
      map.delete(key);
      return null;
    }
    if (bucket.timestamps.length >= limit) {
      const oldest = bucket.timestamps[0] ?? now;
      return Math.max(1, Math.ceil((oldest + windowMs - now) / 1000));
    }
    return null;
  }

  private recordBucket(
    map: Map<string, SlidingBucket>,
    key: string,
    now: number,
    windowMs: number,
  ): void {
    let bucket = map.get(key);
    if (!bucket) {
      if (map.size >= this.maxBuckets) {
        this.evictExpiredOrOldest(map, now - windowMs);
      }
      bucket = { timestamps: [] };
      map.set(key, bucket);
    }
    bucket.timestamps.push(now);
  }

  private pruneTimestamps(timestamps: number[], cutoff: number): void {
    let dropCount = 0;
    while (dropCount < timestamps.length && timestamps[dropCount]! <= cutoff) {
      dropCount++;
    }
    if (dropCount > 0) {
      timestamps.splice(0, dropCount);
    }
  }

  private evictExpiredOrOldest(map: Map<string, SlidingBucket>, cutoff: number): void {
    for (const [k, bucket] of map) {
      this.pruneTimestamps(bucket.timestamps, cutoff);
      if (bucket.timestamps.length === 0) {
        map.delete(k);
      }
    }
    if (map.size >= this.maxBuckets) {
      const firstKey = map.keys().next().value;
      if (firstKey !== undefined) {
        map.delete(firstKey);
      }
    }
  }
}
