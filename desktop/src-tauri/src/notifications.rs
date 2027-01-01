use serde::{Deserialize, Serialize};
use std::collections::{HashSet, VecDeque};

pub const DEFAULT_RING_BUFFER_CAPACITY: usize = 256;
pub const DEFAULT_APPROVAL_TTL_SECONDS: i64 = 15 * 60;

pub const URGENT_NOTIFICATION_TYPES: &[&str] = &[
    "approval_needed",
    "approval_required",
    "agent_failed",
];

pub const APPROVAL_NOTIFICATION_TYPES: &[&str] = &[
    "approval_needed",
    "approval_required",
];

pub const SAFE_ROUTES: &[&str] = &[
    "/",
    "/agents",
    "/plans",
    "/tasks",
    "/settings",
    "/activity",
];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EngineNotificationItem {
    pub id: String,
    #[serde(rename = "type", default = "default_notification_type")]
    pub notification_type: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub body: String,
    #[serde(default)]
    pub action_label: Option<String>,
    #[serde(default)]
    pub action_url: Option<String>,
    #[serde(default)]
    pub read: bool,
    #[serde(default)]
    pub created_at: String,
    #[serde(default)]
    pub expires_at: Option<String>,
    #[serde(default)]
    pub expired: Option<bool>,
    #[serde(default)]
    pub approved: Option<bool>,
    #[serde(default)]
    pub metadata: Option<serde_json::Value>,
    #[serde(default)]
    pub is_explicitly_expired_or_handled: bool,
}

fn default_notification_type() -> String {
    "info".to_string()
}

#[derive(Debug, Clone)]
pub struct NotificationDeduplicator {
    pub ring_buffer_capacity: usize,
    pub approval_ttl_seconds: i64,
    pub has_seeded_snapshot: bool,
    high_water_created_at_raw: Option<String>,
    high_water_created_at_ms: Option<i64>,
    ring_buffer_order: VecDeque<String>,
    ring_buffer_set: HashSet<String>,
}

impl Default for NotificationDeduplicator {
    fn default() -> Self {
        Self::new(DEFAULT_RING_BUFFER_CAPACITY, DEFAULT_APPROVAL_TTL_SECONDS)
    }
}

impl NotificationDeduplicator {
    pub fn new(ring_buffer_capacity: usize, approval_ttl_seconds: i64) -> Self {
        Self {
            ring_buffer_capacity: ring_buffer_capacity.max(16),
            approval_ttl_seconds: approval_ttl_seconds.max(1),
            has_seeded_snapshot: false,
            high_water_created_at_raw: None,
            high_water_created_at_ms: None,
            ring_buffer_order: VecDeque::new(),
            ring_buffer_set: HashSet::new(),
        }
    }

    pub fn high_water_created_at(&self) -> Option<&str> {
        self.high_water_created_at_raw.as_deref()
    }

    pub fn high_water_created_at_ms(&self) -> Option<i64> {
        self.high_water_created_at_ms
    }

    pub fn tracked_notification_count(&self) -> usize {
        self.ring_buffer_set.len()
    }

    pub fn contains_seen_id(&self, id: &str) -> bool {
        self.ring_buffer_set.contains(id)
    }

    /// Seeds initial snapshot items into the deduplication buffer and advances the
    /// high-water timestamp without delivering any native notifications.
    pub fn ingest_snapshot(&mut self, items: &[EngineNotificationItem]) {
        self.has_seeded_snapshot = true;
        for item in items {
            let trimmed = item.id.trim();
            if !trimmed.is_empty() {
                self.record_seen_id(trimmed);
            }
            if let Some(item_ms) = parse_iso8601_utc_ms(&item.created_at) {
                self.advance_high_water(item_ms, &item.created_at);
            }
        }
    }

    /// Evaluates a live notification event against the ring buffer, read flag,
    /// high-water mark, approval TTL, and window focus rules.
    pub fn evaluate_live_event(
        &mut self,
        item: &EngineNotificationItem,
        is_main_window_focused: bool,
        active_frontend_path: &str,
        reference_now_iso: Option<&str>,
    ) -> Option<EngineNotificationItem> {
        let trimmed_id = item.id.trim();
        if trimmed_id.is_empty() {
            return None;
        }

        if self.ring_buffer_set.contains(trimmed_id) {
            return None;
        }

        if item.read {
            self.record_seen_id(trimmed_id);
            return None;
        }

        let item_ms = parse_iso8601_utc_ms(&item.created_at);
        if let (Some(ms), Some(hw_ms)) = (item_ms, self.high_water_created_at_ms) {
            if ms < hw_ms {
                self.record_seen_id(trimmed_id);
                return None;
            }
        }

        let normalized_type = item.notification_type.trim().to_ascii_lowercase();
        if APPROVAL_NOTIFICATION_TYPES.contains(&normalized_type.as_str()) {
            let ref_now_ms = reference_now_iso.and_then(parse_iso8601_utc_ms);
            if self.is_approval_expired(item, item_ms, ref_now_ms) {
                self.record_seen_id(trimmed_id);
                return None;
            }
        }

        // Record as seen and advance high-water mark before focus filtering so
        // focused routine items do not replay later.
        self.record_seen_id(trimmed_id);
        if let Some(ms) = item_ms {
            self.advance_high_water(ms, &item.created_at);
        }

        if is_main_window_focused {
            let is_urgent = URGENT_NOTIFICATION_TYPES.contains(&normalized_type.as_str());
            if !is_urgent {
                return None;
            }
            if normalized_base_path(active_frontend_path) == "/agents" {
                return None;
            }
        }

        Some(item.clone())
    }

    fn is_approval_expired(
        &self,
        item: &EngineNotificationItem,
        created_at_ms: Option<i64>,
        reference_now_ms: Option<i64>,
    ) -> bool {
        if item.is_explicitly_expired_or_handled
            || item.expired == Some(true)
            || item.approved == Some(true)
        {
            return true;
        }

        let mut meta_expires_at: Option<&str> = None;
        if let Some(meta) = item.metadata.as_ref().and_then(|value| value.as_object()) {
            if meta.get("expired").and_then(|v| v.as_bool()) == Some(true)
                || meta.get("approved").and_then(|v| v.as_bool()) == Some(true)
            {
                return true;
            }
            if let Some(status) = meta.get("status").and_then(|v| v.as_str()) {
                let normalized = status.trim().to_ascii_lowercase();
                if normalized == "expired"
                    || normalized == "approved"
                    || normalized == "dismissed"
                {
                    return true;
                }
            }
            meta_expires_at = meta.get("expires_at").and_then(|v| v.as_str());
        }

        let clock_now_ms = reference_now_ms.unwrap_or_else(current_epoch_ms);
        if let Some(expires_raw) = item.expires_at.as_deref().or(meta_expires_at) {
            if let Some(expires_ms) = parse_iso8601_utc_ms(expires_raw) {
                if expires_ms <= clock_now_ms {
                    return true;
                }
            }
        }
        if let (Some(explicit_now_ms), Some(created_ms)) = (reference_now_ms, created_at_ms) {
            let ttl_ms = self.approval_ttl_seconds.saturating_mul(1000);
            if explicit_now_ms.saturating_sub(created_ms) > ttl_ms {
                return true;
            }
        }
        false
    }

    fn advance_high_water(&mut self, ms: i64, raw: &str) {
        match self.high_water_created_at_ms {
            Some(existing) if ms <= existing => {}
            _ => {
                self.high_water_created_at_ms = Some(ms);
                self.high_water_created_at_raw = Some(raw.trim().to_string());
            }
        }
    }

    fn record_seen_id(&mut self, id: &str) {
        if self.ring_buffer_set.contains(id) {
            return;
        }
        if self.ring_buffer_order.len() >= self.ring_buffer_capacity {
            if let Some(evicted) = self.ring_buffer_order.pop_front() {
                self.ring_buffer_set.remove(&evicted);
            }
        }
        let owned = id.to_string();
        self.ring_buffer_order.push_back(owned.clone());
        self.ring_buffer_set.insert(owned);
    }
}

pub fn normalized_base_path(raw_path: &str) -> String {
    let trimmed = raw_path.trim();
    if trimmed.is_empty() {
        return "/".to_string();
    }
    let without_query = trimmed.split('?').next().unwrap_or(trimmed);
    let without_fragment = without_query.split('#').next().unwrap_or(without_query);
    if without_fragment == "/" {
        return "/".to_string();
    }
    let mut result = if without_fragment.starts_with('/') {
        without_fragment.to_string()
    } else {
        format!("/{without_fragment}")
    };
    while result.len() > 1 && result.ends_with('/') {
        result.pop();
    }
    result
}

/// Validates a notification click-to-focus route against the strict relative route allowlist.
pub fn resolve_safe_route(raw_route: Option<&str>) -> Option<String> {
    let trimmed = raw_route?.trim();
    if trimmed.is_empty() || !trimmed.starts_with('/') || trimmed.starts_with("//") {
        return None;
    }
    if trimmed.contains('\\') || trimmed.contains("..") {
        return None;
    }
    if trimmed.chars().any(|ch| ch.is_control()) {
        return None;
    }

    let base = normalized_base_path(trimmed);
    if SAFE_ROUTES.contains(&base.as_str()) {
        Some(trimmed.to_string())
    } else {
        None
    }
}

/// Parses an ISO-8601 timestamp (with optional fractional seconds and Z or +/-HH:MM offset)
/// into UTC epoch milliseconds without external date crates.
pub fn parse_iso8601_utc_ms(raw: &str) -> Option<i64> {
    let s = raw.trim();
    if s.len() < 20 {
        return None;
    }
    let bytes = s.as_bytes();
    if bytes[4] != b'-'
        || bytes[7] != b'-'
        || (bytes[10] != b'T' && bytes[10] != b't' && bytes[10] != b' ')
        || bytes[13] != b':'
        || bytes[16] != b':'
    {
        return None;
    }

    let year: i64 = s.get(0..4)?.parse().ok()?;
    let month: u32 = s.get(5..7)?.parse().ok()?;
    let day: u32 = s.get(8..10)?.parse().ok()?;
    let hour: u32 = s.get(11..13)?.parse().ok()?;
    let minute: u32 = s.get(14..16)?.parse().ok()?;
    let second: u32 = s.get(17..19)?.parse().ok()?;

    if !(1..=12).contains(&month)
        || !(1..=31).contains(&day)
        || hour > 23
        || minute > 59
        || second > 59
    {
        return None;
    }

    let mut rest = s.get(19..)?;
    let mut millis: i64 = 0;
    if let Some(after_dot) = rest.strip_prefix('.') {
        let frac_len = after_dot
            .bytes()
            .take_while(|b| b.is_ascii_digit())
            .count();
        if frac_len == 0 {
            return None;
        }
        let frac_str = &after_dot[..frac_len];
        let mut padded = String::with_capacity(3);
        for ch in frac_str.chars().take(3) {
            padded.push(ch);
        }
        while padded.len() < 3 {
            padded.push('0');
        }
        millis = padded.parse().ok()?;
        rest = &after_dot[frac_len..];
    }

    let offset_secs: i64 = if rest == "Z" || rest == "z" {
        0
    } else if rest.len() == 6 && (rest.starts_with('+') || rest.starts_with('-')) {
        let sign: i64 = if rest.starts_with('+') { 1 } else { -1 };
        if &rest[3..4] != ":" {
            return None;
        }
        let off_h: i64 = rest[1..3].parse().ok()?;
        let off_m: i64 = rest[4..6].parse().ok()?;
        if off_h > 23 || off_m > 59 {
            return None;
        }
        sign * (off_h * 3600 + off_m * 60)
    } else {
        return None;
    };

    let days = days_from_civil(year, month, day)?;
    let total_secs = days * 86_400
        + i64::from(hour) * 3_600
        + i64::from(minute) * 60
        + i64::from(second)
        - offset_secs;
    Some(total_secs * 1000 + millis)
}

fn days_from_civil(year: i64, month: u32, day: u32) -> Option<i64> {
    let max_day = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if (year % 4 == 0 && year % 100 != 0) || (year % 400 == 0) {
                29
            } else {
                28
            }
        }
        _ => return None,
    };
    if day > max_day {
        return None;
    }
    let y = year - if month <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let m = i64::from(month);
    let d = i64::from(day);
    let doy = (153 * (m + if m > 2 { -3 } else { 9 }) + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    Some(era * 146_097 + doe - 719_468)
}

fn current_epoch_ms() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SHARED_VECTORS_JSON: &str =
        include_str!("../../../tests/desktop_contracts/notification_dedup_vectors.json");

    #[derive(Debug, Deserialize)]
    struct SharedDedupContract {
        schema_version: u32,
        ring_buffer_capacity: usize,
        approval_ttl_seconds: i64,
        urgent_types: Vec<String>,
        safe_routes: Vec<String>,
        blocked_routes: Vec<String>,
        vectors: Vec<SharedDedupVector>,
    }

    #[derive(Debug, Deserialize)]
    struct SharedDedupVector {
        name: String,
        snapshot_items: Vec<EngineNotificationItem>,
        live_events: Vec<SharedLiveEvent>,
        expected_high_water_created_at: Option<String>,
    }

    #[derive(Debug, Deserialize)]
    struct SharedLiveEvent {
        item: EngineNotificationItem,
        is_main_window_focused: bool,
        active_frontend_path: String,
        reference_now: Option<String>,
        expected_deliver: bool,
    }

    #[test]
    fn shared_contract_vectors_match_rust_deduplicator() {
        let contract: SharedDedupContract =
            serde_json::from_str(SHARED_VECTORS_JSON).expect("shared contract JSON must parse");
        assert_eq!(contract.schema_version, 1);
        assert_eq!(contract.ring_buffer_capacity, DEFAULT_RING_BUFFER_CAPACITY);
        assert_eq!(contract.approval_ttl_seconds, DEFAULT_APPROVAL_TTL_SECONDS);

        for urgent in &contract.urgent_types {
            assert!(
                URGENT_NOTIFICATION_TYPES.contains(&urgent.as_str()),
                "Missing urgent type from Rust constant: {urgent}"
            );
        }

        for safe in &contract.safe_routes {
            assert_eq!(
                resolve_safe_route(Some(safe.as_str())).as_deref(),
                Some(safe.as_str()),
                "Safe route should be accepted: {safe}"
            );
        }
        for blocked in &contract.blocked_routes {
            assert!(
                resolve_safe_route(Some(blocked.as_str())).is_none(),
                "Blocked route must be rejected: {blocked}"
            );
        }

        for vec in &contract.vectors {
            let mut dedup = NotificationDeduplicator::new(
                contract.ring_buffer_capacity,
                contract.approval_ttl_seconds,
            );
            if !vec.snapshot_items.is_empty() {
                dedup.ingest_snapshot(&vec.snapshot_items);
                assert!(dedup.has_seeded_snapshot);
            }

            for ev in &vec.live_events {
                let delivered = dedup.evaluate_live_event(
                    &ev.item,
                    ev.is_main_window_focused,
                    &ev.active_frontend_path,
                    ev.reference_now.as_deref(),
                );
                assert_eq!(
                    delivered.is_some(),
                    ev.expected_deliver,
                    "Vector '{}' item '{}' delivery mismatch",
                    vec.name,
                    ev.item.id
                );
            }

            let expected_hw_ms = vec
                .expected_high_water_created_at
                .as_deref()
                .and_then(parse_iso8601_utc_ms);
            assert_eq!(
                dedup.high_water_created_at_ms(),
                expected_hw_ms,
                "Vector '{}' high-water mismatch",
                vec.name
            );
        }
    }

    #[test]
    fn ring_buffer_evicts_oldest_id_in_fifo_order() {
        let mut dedup = NotificationDeduplicator::new(16, 900);
        for i in 0..16 {
            let item = EngineNotificationItem {
                id: format!("id-{i}"),
                notification_type: "info".to_string(),
                title: String::new(),
                body: String::new(),
                action_label: None,
                action_url: None,
                read: false,
                created_at: "2027-01-01T12:00:00Z".to_string(),
                expires_at: None,
                expired: None,
                approved: None,
                metadata: None,
                is_explicitly_expired_or_handled: false,
            };
            assert!(dedup
                .evaluate_live_event(&item, false, "/", Some("2027-01-01T12:00:01Z"))
                .is_some());
        }
        assert_eq!(dedup.tracked_notification_count(), 16);
        assert!(dedup.contains_seen_id("id-0"));

        let extra = EngineNotificationItem {
            id: "id-16".to_string(),
            notification_type: "info".to_string(),
            title: String::new(),
            body: String::new(),
            action_label: None,
            action_url: None,
            read: false,
            created_at: "2027-01-01T12:00:00Z".to_string(),
            expires_at: None,
            expired: None,
            approved: None,
            metadata: None,
            is_explicitly_expired_or_handled: false,
        };
        assert!(dedup
            .evaluate_live_event(&extra, false, "/", Some("2027-01-01T12:00:02Z"))
            .is_some());
        assert_eq!(dedup.tracked_notification_count(), 16);
        assert!(!dedup.contains_seen_id("id-0"));
        assert!(dedup.contains_seen_id("id-16"));
    }

    #[test]
    fn backend_expired_approved_and_metadata_fields_suppress_stale_approvals() {
        let mut dedup = NotificationDeduplicator::default();
        let now = Some("2027-01-01T12:05:00Z");

        let cases = [
            r#"{"id":"apr-top-expired","type":"approval_needed","created_at":"2027-01-01T12:04:00Z","expired":true}"#,
            r#"{"id":"apr-top-approved","type":"approval_needed","created_at":"2027-01-01T12:04:00Z","approved":true}"#,
            r#"{"id":"apr-meta-expired","type":"approval_required","created_at":"2027-01-01T12:04:00Z","metadata":{"expired":true}}"#,
            r#"{"id":"apr-meta-approved","type":"approval_required","created_at":"2027-01-01T12:04:00Z","metadata":{"approved":true}}"#,
            r#"{"id":"apr-meta-status-dismissed","type":"approval_needed","created_at":"2027-01-01T12:04:00Z","metadata":{"status":"dismissed"}}"#,
            r#"{"id":"apr-meta-status-approved","type":"approval_needed","created_at":"2027-01-01T12:04:00Z","metadata":{"status":"Approved"}}"#,
            r#"{"id":"apr-meta-expires-past","type":"approval_needed","created_at":"2027-01-01T12:04:00Z","metadata":{"expires_at":"2027-01-01T12:04:59Z"}}"#,
        ];

        for raw in cases {
            let item: EngineNotificationItem =
                serde_json::from_str(raw).expect("backend notification JSON must deserialize");
            assert!(
                dedup.evaluate_live_event(&item, false, "/tasks", now).is_none(),
                "Expected handled/expired approval '{}' to be suppressed",
                item.id
            );
        }

        let active_meta: EngineNotificationItem = serde_json::from_str(
            r#"{"id":"apr-meta-active","type":"approval_needed","created_at":"2027-01-01T12:04:00Z","metadata":{"status":"pending","expires_at":"2027-01-01T12:10:00Z"}}"#,
        )
        .expect("active approval JSON must deserialize");
        assert!(
            dedup
                .evaluate_live_event(&active_meta, false, "/tasks", now)
                .is_some(),
            "Active approval with future metadata.expires_at should be delivered"
        );
    }
}
