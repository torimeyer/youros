export type EventType =
  | "approval_needed"
  | "agent_done"
  | "agent_error"
  | "agent_attention"
  | "test";

export type InterruptionLevel = "active";

export interface EventTemplate {
  readonly title: string;
  readonly body: string;
  readonly interruptionLevel: InterruptionLevel;
  readonly priority: "5" | "10";
}

export const EVENT_TEMPLATES: Readonly<Record<EventType, EventTemplate>> = Object.freeze({
  approval_needed: Object.freeze({
    title: "yourOS",
    body: "An agent needs your approval",
    interruptionLevel: "active",
    priority: "10",
  }),
  agent_done: Object.freeze({
    title: "yourOS",
    body: "An agent finished its work",
    interruptionLevel: "active",
    priority: "5",
  }),
  agent_error: Object.freeze({
    title: "yourOS",
    body: "An agent ran into an issue",
    interruptionLevel: "active",
    priority: "10",
  }),
  agent_attention: Object.freeze({
    title: "yourOS",
    body: "yourOS has an update for you",
    interruptionLevel: "active",
    priority: "5",
  }),
  test: Object.freeze({
    title: "yourOS",
    body: "Notifications are connected!",
    interruptionLevel: "active",
    priority: "10",
  }),
});

export const FORBIDDEN_PUSH_FIELDS: ReadonlySet<string> = new Set([
  "title",
  "body",
  "message",
  "url",
  "alert",
  "aps",
  "text",
  "subtitle",
  "payload",
  "data",
  "custom",
]);

export const ALLOWED_PUSH_FIELDS: ReadonlySet<string> = new Set([
  "apns_token",
  "environment",
  "event_type",
  "bundle_id",
]);

export function isAllowedEventType(value: unknown): value is EventType {
  return (
    typeof value === "string" &&
    Object.prototype.hasOwnProperty.call(EVENT_TEMPLATES, value)
  );
}

export function getEventTemplate(eventType: EventType): EventTemplate {
  return EVENT_TEMPLATES[eventType];
}

export interface ApnsAlertPayload {
  aps: {
    alert: {
      title: string;
      body: string;
    };
    sound: "default";
    "interruption-level": InterruptionLevel;
  };
  event_type: EventType;
}

export function buildApnsPayload(eventType: EventType): ApnsAlertPayload {
  const template = EVENT_TEMPLATES[eventType];
  return {
    aps: {
      alert: {
        title: template.title,
        body: template.body,
      },
      sound: "default",
      "interruption-level": template.interruptionLevel,
    },
    event_type: eventType,
  };
}
