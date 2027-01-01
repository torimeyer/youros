import { useCallback, useEffect, useRef, useState } from 'react';
import QRCode from 'qrcode';
import { apiFetch } from '../lib/remoteCsrf';

export type RemoteDevicePermission = 'view' | 'interact' | 'control';

export type TailscaleConnectionStatus =
  | 'running'
  | 'stopped'
  | 'signed_out'
  | 'unavailable'
  | 'unknown';

export interface RemoteAccessStatus {
  enabled: boolean;
  port: number;
  tailscale_host: string;
  device_count: number;
  detected_tailscale_host?: string | null;
  funnel_enabled?: boolean;
  listening?: boolean;
  listener_error?: string | null;
  tailscale_status?: string | null;
  tailscale_state?: string | null;
}

export interface PairedDevice {
  device_id: string;
  label: string;
  permission: RemoteDevicePermission;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  revoked: boolean;
}

interface PairingCodeResponse {
  code: string;
  label: string;
  permission: RemoteDevicePermission;
  created_at: string;
  expires_at: string;
  ttl_seconds: number;
  qr_payload?: string | null;
  funnel_public?: boolean;
  tailscale_status?: string | null;
  tailscale_state?: string | null;
}

const TAILSCALE_GUIDANCE: Record<
  Exclude<TailscaleConnectionStatus, 'running'>,
  { heading: string; body: string; qrBlockedNote: string }
> = {
  stopped: {
    heading: 'Tailscale is stopped',
    body: 'Tailscale is installed on this computer, but its connection is stopped. Open Tailscale and connect this computer before showing a pairing QR code. yourOS never changes your network settings automatically.',
    qrBlockedNote:
      'Pairing QR code is hidden while Tailscale is stopped. Connect Tailscale on this computer, then press Check Tailscale status.',
  },
  signed_out: {
    heading: 'Tailscale needs sign-in',
    body: 'Tailscale is installed on this computer, but you need to sign in to your account before showing a pairing QR code. yourOS never changes your network settings automatically.',
    qrBlockedNote:
      'Pairing QR code is hidden until you sign in to Tailscale on this computer, then press Check Tailscale status.',
  },
  unavailable: {
    heading: 'Tailscale is not installed',
    body: 'Install Tailscale on this computer and on your iPhone or iPad, then sign in on both devices before showing a pairing QR code. yourOS never changes your network settings automatically.',
    qrBlockedNote:
      'Pairing QR code is hidden because Tailscale is not installed on this computer. Install and sign in to Tailscale, then press Check Tailscale status.',
  },
  unknown: {
    heading: 'Tailscale status could not be confirmed',
    body: 'yourOS could not check Tailscale right now. Make sure Tailscale is open and signed in on this computer before showing a pairing QR code. yourOS never changes your network settings automatically.',
    qrBlockedNote:
      'Pairing QR code is hidden until Tailscale status can be confirmed. Confirm Tailscale is connected, then press Check Tailscale status.',
  },
};

export function resolveTailscaleStatus(
  rawStatus?: string | null,
  rawState?: string | null,
): TailscaleConnectionStatus | null {
  const candidate = (rawStatus ?? rawState ?? '').trim().toLowerCase();
  if (!candidate) return null;
  if (
    candidate === 'running' ||
    candidate === 'connected' ||
    candidate === 'ready' ||
    candidate === 'ok' ||
    candidate === 'online' ||
    candidate === 'active'
  ) {
    return 'running';
  }
  if (candidate === 'stopped') {
    return 'stopped';
  }
  if (
    candidate === 'signed_out' ||
    candidate === 'signed-out' ||
    candidate === 'needs_login' ||
    candidate === 'needslogin' ||
    candidate === 'no_state' ||
    candidate === 'nostate' ||
    candidate === 'logged_out'
  ) {
    return 'signed_out';
  }
  if (
    candidate === 'unavailable' ||
    candidate === 'not_installed' ||
    candidate === 'missing'
  ) {
    return 'unavailable';
  }
  return 'unknown';
}

const PERMISSION_OPTIONS: { value: RemoteDevicePermission; label: string }[] = [
  { value: 'control', label: 'Full control' },
  { value: 'interact', label: 'Interact (chat & tasks, no Mac tools)' },
  { value: 'view', label: 'View only' },
];

function formatCountdown(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

function formatLastSeen(iso: string): string {
  if (!iso) return 'Never';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return 'Unknown';
  try {
    return date.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function PhoneAccessSettings() {
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState<RemoteAccessStatus>({
    enabled: false,
    port: 8010,
    tailscale_host: '',
    device_count: 0,
  });
  const [hostnameInput, setHostnameInput] = useState('');
  const [devices, setDevices] = useState<PairedDevice[]>([]);

  const [savingConfig, setSavingConfig] = useState(false);
  const [statusMessage, setStatusMessage] = useState<{
    kind: 'success' | 'error';
    text: string;
  } | null>(null);

  const [pairingLabel, setPairingLabel] = useState('');
  const [pairingPermission, setPairingPermission] =
    useState<RemoteDevicePermission>('interact');
  const [generatingCode, setGeneratingCode] = useState(false);
  const [activeCode, setActiveCode] = useState<PairingCodeResponse | null>(null);
  const [qrDataUrl, setQrDataUrl] = useState<string | null>(null);
  const [secondsLeft, setSecondsLeft] = useState(0);
  const knownDeviceIdsRef = useRef<Set<string>>(new Set());

  const [busyDevices, setBusyDevices] = useState<Record<string, boolean>>({});

  const loadData = useCallback(async () => {
    setLoading(true);
    setStatusMessage(null);
    try {
      const [statusRes, devicesRes] = await Promise.all([
        apiFetch('/api/remote-access/status'),
        apiFetch('/api/remote-access/devices'),
      ]);

      if (!statusRes.ok || !devicesRes.ok) {
        throw new Error('Could not load phone access settings.');
      }

      const statusData = (await statusRes.json()) as RemoteAccessStatus;
      const devicesData = (await devicesRes.json()) as { devices?: PairedDevice[] };

      setStatus(statusData);
      setHostnameInput(
        statusData.tailscale_host || statusData.detected_tailscale_host || '',
      );
      setDevices(Array.isArray(devicesData.devices) ? devicesData.devices : []);
    } catch {
      setStatusMessage({
        kind: 'error',
        text: 'Could not load phone and iPad access settings. Make sure yourOS is running.',
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (!activeCode || secondsLeft <= 0) return;
    const timer = setInterval(() => {
      setSecondsLeft((prev) => (prev <= 1 ? 0 : prev - 1));
    }, 1000);
    return () => clearInterval(timer);
  }, [activeCode, secondsLeft]);

  // Poll for the newly paired device while a single-use pairing code is active
  // so the QR card clears automatically and the device list updates right away.
  const isCodeActive = Boolean(activeCode) && secondsLeft > 0;
  useEffect(() => {
    if (!isCodeActive) return;
    let cancelled = false;
    const pollForPairing = async () => {
      try {
        const res = await apiFetch('/api/remote-access/devices');
        if (!res.ok || cancelled) return;
        const data = (await res.json()) as { devices?: PairedDevice[] };
        const nextDevices = Array.isArray(data.devices) ? data.devices : [];
        const newlyPaired = nextDevices.find(
          (d) => !knownDeviceIdsRef.current.has(d.device_id),
        );
        if (newlyPaired && !cancelled) {
          knownDeviceIdsRef.current = new Set(nextDevices.map((d) => d.device_id));
          setDevices(nextDevices);
          setStatus((prev) => ({ ...prev, device_count: nextDevices.length }));
          setActiveCode(null);
          setSecondsLeft(0);
          setQrDataUrl(null);
          setStatusMessage({
            kind: 'success',
            text: `Paired ${newlyPaired.label || 'device'}!`,
          });
        }
      } catch {
        // Ignore transient polling errors while waiting for the phone to pair.
      }
    };
    const interval = setInterval(() => {
      void pollForPairing();
    }, 1500);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [activeCode, isCodeActive]);

  const tailscaleStatus = resolveTailscaleStatus(
    status.tailscale_status,
    status.tailscale_state,
  );
  const blockedTailscaleGuidance =
    tailscaleStatus && tailscaleStatus !== 'running'
      ? TAILSCALE_GUIDANCE[tailscaleStatus]
      : null;

  useEffect(() => {
    const payload = activeCode?.qr_payload?.trim();
    if (!payload || blockedTailscaleGuidance) {
      setQrDataUrl(null);
      return;
    }
    let cancelled = false;
    QRCode.toDataURL(payload, {
      width: 220,
      margin: 2,
      errorCorrectionLevel: 'M',
    })
      .then((url) => {
        if (!cancelled) setQrDataUrl(url);
      })
      .catch(() => {
        if (!cancelled) setQrDataUrl(null);
      });
    return () => {
      cancelled = true;
    };
  }, [activeCode?.qr_payload, blockedTailscaleGuidance]);

  const handleToggleEnabled = async () => {
    if (savingConfig) return;
    const nextEnabled = !status.enabled;
    const resolvedHost = (
      hostnameInput ||
      status.detected_tailscale_host ||
      ''
    ).trim();
    setSavingConfig(true);
    setStatusMessage(null);

    try {
      const payload: { enabled: boolean; tailscale_host?: string } = nextEnabled
        ? { enabled: true, tailscale_host: resolvedHost }
        : { enabled: false };
      const res = await apiFetch('/api/remote-access/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const body = (await res.json().catch(() => ({}))) as Partial<RemoteAccessStatus> & {
        detail?: unknown;
      };
      if (!res.ok) {
        throw new Error(
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not update remote access setting.',
        );
      }
      const savedHost =
        body.tailscale_host !== undefined
          ? body.tailscale_host
          : nextEnabled
            ? resolvedHost
            : status.tailscale_host;
      setStatus((prev) => ({
        ...prev,
        enabled: body.enabled ?? nextEnabled,
        port: body.port ?? prev.port,
        tailscale_host: savedHost,
        device_count: body.device_count ?? prev.device_count,
        detected_tailscale_host:
          body.detected_tailscale_host ?? prev.detected_tailscale_host,
        funnel_enabled: body.funnel_enabled ?? prev.funnel_enabled,
        listening: body.listening ?? prev.listening,
        listener_error:
          body.listener_error !== undefined
            ? body.listener_error
            : prev.listener_error,
        tailscale_status:
          body.tailscale_status !== undefined
            ? body.tailscale_status
            : prev.tailscale_status,
        tailscale_state:
          body.tailscale_state !== undefined
            ? body.tailscale_state
            : prev.tailscale_state,
      }));
      if (nextEnabled && savedHost) {
        setHostnameInput(savedHost);
      }
      if (nextEnabled && body.listening === false) {
        setStatusMessage(null);
      } else {
        setStatusMessage({
          kind: 'success',
          text: nextEnabled ? 'Phone access turned on.' : 'Phone access turned off.',
        });
      }
    } catch (err) {
      setStatusMessage({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not save setting.',
      });
    } finally {
      setSavingConfig(false);
    }
  };

  const handleSaveHostname = async () => {
    if (savingConfig) return;
    setSavingConfig(true);
    setStatusMessage(null);

    try {
      const res = await apiFetch('/api/remote-access/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ tailscale_host: hostnameInput.trim() }),
      });
      const body = (await res.json().catch(() => ({}))) as Partial<RemoteAccessStatus> & {
        detail?: unknown;
      };
      if (!res.ok) {
        throw new Error(
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not save Tailscale hostname.',
        );
      }
      const savedHost = body.tailscale_host ?? hostnameInput.trim();
      setStatus((prev) => ({
        ...prev,
        enabled: body.enabled ?? prev.enabled,
        port: body.port ?? prev.port,
        tailscale_host: savedHost,
        device_count: body.device_count ?? prev.device_count,
        detected_tailscale_host:
          body.detected_tailscale_host ?? prev.detected_tailscale_host,
        funnel_enabled: body.funnel_enabled ?? prev.funnel_enabled,
        listening: body.listening ?? prev.listening,
        listener_error:
          body.listener_error !== undefined
            ? body.listener_error
            : prev.listener_error,
        tailscale_status:
          body.tailscale_status !== undefined
            ? body.tailscale_status
            : prev.tailscale_status,
        tailscale_state:
          body.tailscale_state !== undefined
            ? body.tailscale_state
            : prev.tailscale_state,
      }));
      setHostnameInput(savedHost);
      setStatusMessage({ kind: 'success', text: 'Tailscale hostname saved.' });
    } catch (err) {
      setStatusMessage({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not save Tailscale hostname.',
      });
    } finally {
      setSavingConfig(false);
    }
  };

  const handleGenerateCode = async () => {
    if (generatingCode) return;
    setGeneratingCode(true);
    setStatusMessage(null);

    try {
      const res = await apiFetch('/api/remote-access/pairing-code', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          label: pairingLabel.trim() || 'Phone',
          permission: pairingPermission,
        }),
      });
      const body = (await res.json().catch(() => ({}))) as Partial<PairingCodeResponse> & {
        detail?: unknown;
      };
      if (!res.ok || !body.code) {
        throw new Error(
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not generate a pairing code.',
        );
      }
      if (
        body.tailscale_status !== undefined ||
        body.tailscale_state !== undefined
      ) {
        setStatus((prev) => ({
          ...prev,
          tailscale_status:
            body.tailscale_status !== undefined
              ? body.tailscale_status
              : prev.tailscale_status,
          tailscale_state:
            body.tailscale_state !== undefined
              ? body.tailscale_state
              : prev.tailscale_state,
        }));
      }
      const nextCode: PairingCodeResponse = {
        code: body.code,
        label: body.label ?? (pairingLabel.trim() || 'Phone'),
        permission: body.permission ?? pairingPermission,
        created_at: body.created_at ?? '',
        expires_at: body.expires_at ?? '',
        ttl_seconds: body.ttl_seconds ?? 300,
        qr_payload: typeof body.qr_payload === 'string' ? body.qr_payload : null,
        funnel_public: Boolean(body.funnel_public),
        tailscale_status: body.tailscale_status ?? null,
        tailscale_state: body.tailscale_state ?? null,
      };
      knownDeviceIdsRef.current = new Set(devices.map((d) => d.device_id));
      setActiveCode(nextCode);
      setSecondsLeft(nextCode.ttl_seconds);
    } catch (err) {
      setStatusMessage({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not generate a pairing code.',
      });
    } finally {
      setGeneratingCode(false);
    }
  };

  const handlePermissionChange = async (
    deviceId: string,
    permission: RemoteDevicePermission,
  ) => {
    setBusyDevices((prev) => ({ ...prev, [deviceId]: true }));
    setStatusMessage(null);

    try {
      const res = await apiFetch(
        `/api/remote-access/devices/${encodeURIComponent(deviceId)}/permission`,
        {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ permission }),
        },
      );
      const body = (await res.json().catch(() => ({}))) as Partial<PairedDevice> & {
        detail?: unknown;
      };
      if (!res.ok) {
        throw new Error(
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not update device permission.',
        );
      }
      setDevices((prev) =>
        prev.map((device) =>
          device.device_id === deviceId
            ? { ...device, permission: body.permission ?? permission }
            : device,
        ),
      );
      setStatusMessage({ kind: 'success', text: 'Device permission updated.' });
    } catch (err) {
      setStatusMessage({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not update device permission.',
      });
    } finally {
      setBusyDevices((prev) => {
        const next = { ...prev };
        delete next[deviceId];
        return next;
      });
    }
  };

  const handleRevokeDevice = async (deviceId: string) => {
    setBusyDevices((prev) => ({ ...prev, [deviceId]: true }));
    setStatusMessage(null);

    try {
      const res = await apiFetch(
        `/api/remote-access/devices/${encodeURIComponent(deviceId)}/revoke`,
        {
          method: 'POST',
        },
      );
      const body = (await res.json().catch(() => ({}))) as { detail?: unknown };
      if (!res.ok) {
        throw new Error(
          typeof body.detail === 'string' ? body.detail : 'Could not revoke device.',
        );
      }
      setDevices((prev) => prev.filter((device) => device.device_id !== deviceId));
      setStatus((prev) => ({
        ...prev,
        device_count: Math.max(0, prev.device_count - 1),
      }));
      setStatusMessage({ kind: 'success', text: 'Device access revoked.' });
    } catch (err) {
      setStatusMessage({
        kind: 'error',
        text: err instanceof Error ? err.message : 'Could not revoke device.',
      });
    } finally {
      setBusyDevices((prev) => {
        const next = { ...prev };
        delete next[deviceId];
        return next;
      });
    }
  };

  const activeDevices = devices.filter((d) => !d.revoked);
  const remotePort = status.port || 8010;

  return (
    <section
      data-testid="phone-access-settings"
      className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-5 space-y-6"
    >
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="text-base font-semibold text-slate-900 dark:text-white">
            Phone &amp; iPad Access
          </h3>
          <p className="text-xs text-slate-600 dark:text-slate-400 mt-1">
            Your computer hosts yourOS. Connect privately from your iPhone or iPad through Tailscale, without running a separate yourOS cloud server. Turning on Tailscale HTTPS lists your computer&apos;s tailnet name in a public certificate log.
          </p>
        </div>

        <button
          type="button"
          role="switch"
          aria-checked={status.enabled}
          aria-label="Enable Phone & iPad Access"
          disabled={loading || savingConfig}
          onClick={() => void handleToggleEnabled()}
          className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] inline-flex items-center justify-center shrink-0 cursor-pointer disabled:opacity-50"
        >
          <span
            className={`relative inline-block w-11 h-6 rounded-full transition-colors ${
              status.enabled ? 'bg-blue-500' : 'bg-slate-200 dark:bg-slate-700'
            }`}
          >
            <span
              className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform ${
                status.enabled ? 'translate-x-5' : ''
              }`}
            />
          </span>
        </button>
      </div>

      {status.enabled && status.listening === false && (
        <div
          role="alert"
          data-testid="remote-listener-error"
          className="rounded-xl border border-red-300 dark:border-red-800/70 bg-red-50 dark:bg-red-950/40 px-3.5 py-2.5 text-xs font-medium text-red-800 dark:text-red-200"
        >
          {status.listener_error
            ? `Phone access could not start on port ${remotePort}: ${status.listener_error}`
            : `Phone access is enabled, but the listener on port ${remotePort} could not start. Check whether another app is using port ${remotePort}.`}
        </div>
      )}

      {status.funnel_enabled && (
        <div
          role="alert"
          data-testid="tailscale-funnel-warning"
          className="rounded-xl border border-amber-300 dark:border-amber-700/70 bg-amber-50 dark:bg-amber-950/40 px-3.5 py-2.5 text-xs font-medium text-amber-900 dark:text-amber-200"
        >
          Tailscale Funnel is turned on. Turn it off so yourOS stays private to your devices.
        </div>
      )}

      {blockedTailscaleGuidance && tailscaleStatus && (
        <div
          role="status"
          data-testid="tailscale-status-banner"
          data-tailscale-status={tailscaleStatus}
          className="rounded-xl border border-amber-300 dark:border-amber-700/70 bg-amber-50 dark:bg-amber-950/40 p-3.5 space-y-2.5"
        >
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div className="space-y-1">
              <p className="text-xs font-semibold text-amber-950 dark:text-amber-100">
                {blockedTailscaleGuidance.heading}
              </p>
              <p className="text-xs text-amber-900 dark:text-amber-200 leading-relaxed">
                {blockedTailscaleGuidance.body}
              </p>
            </div>
            <button
              type="button"
              data-testid="check-tailscale-status"
              disabled={loading}
              onClick={() => void loadData()}
              className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-xl border border-amber-300 dark:border-amber-700 bg-white dark:bg-slate-900 hover:bg-amber-100/60 dark:hover:bg-slate-800 px-3.5 py-2 text-xs font-semibold text-amber-950 dark:text-amber-100 transition-colors cursor-pointer disabled:opacity-50 shrink-0"
            >
              Check Tailscale status
            </button>
          </div>
        </div>
      )}

      {statusMessage && (
        <div
          role={statusMessage.kind === 'error' ? 'alert' : 'status'}
          data-testid="phone-access-status-message"
          className={`rounded-xl px-3.5 py-2.5 text-xs font-medium ${
            statusMessage.kind === 'error'
              ? 'bg-red-50 dark:bg-red-950/40 text-red-700 dark:text-red-300 border border-red-200 dark:border-red-900/60'
              : 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-900/60'
          }`}
        >
          {statusMessage.text}
        </div>
      )}

      {/* Tailscale hostname */}
      <div className="space-y-2">
        <label
          htmlFor="tailscale-hostname-input"
          className="block text-sm font-medium text-slate-800 dark:text-slate-200"
        >
          Tailscale hostname
        </label>
        <div className="flex flex-col sm:flex-row gap-2">
          <input
            id="tailscale-hostname-input"
            type="text"
            placeholder="my-mac.tail1234.ts.net"
            value={hostnameInput}
            onChange={(e) => setHostnameInput(e.target.value)}
            disabled={loading || savingConfig}
            className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] flex-1 rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20 disabled:opacity-60"
          />
          <button
            type="button"
            disabled={loading || savingConfig}
            onClick={() => void handleSaveHostname()}
            className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-xl bg-slate-900 dark:bg-slate-100 text-white dark:text-slate-900 hover:bg-slate-800 dark:hover:bg-white px-4 py-2 text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50"
          >
            Save hostname
          </button>
        </div>
      </div>

      {/* Tailscale setup steps */}
      <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950/60 p-4 space-y-2.5">
        <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-700 dark:text-slate-300">
          Tailscale setup steps
        </h4>
        <ol className="list-decimal list-inside space-y-2 text-xs text-slate-700 dark:text-slate-300 leading-relaxed">
          <li>
            Install Tailscale on your computer and iPhone or iPad, and enable MagicDNS and HTTPS certificates in Tailscale settings.
          </li>
          <li>
            On your computer, run{' '}
            <code className="rounded bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 font-mono text-[11px]">
              tailscale serve --bg http://127.0.0.1:{remotePort}
            </code>{' '}
            and verify with{' '}
            <code className="rounded bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 font-mono text-[11px]">
              tailscale serve status
            </code>{' '}
            (confirming Funnel is off).
          </li>
          <li>
            Turn off anytime with{' '}
            <code className="rounded bg-slate-200/80 dark:bg-slate-800 px-1.5 py-0.5 font-mono text-[11px]">
              tailscale serve reset
            </code>
            .
          </li>
        </ol>
      </div>

      {/* Pair a device */}
      <div className="space-y-3 border-t border-slate-200 dark:border-slate-800 pt-5">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div>
            <h4 className="text-sm font-semibold text-slate-900 dark:text-white">
              Pair a new device
            </h4>
            <p className="text-xs text-slate-600 dark:text-slate-400">
              Generate a single-use 6-digit code valid for 5 minutes.
            </p>
          </div>
          <button
            type="button"
            disabled={loading || generatingCode}
            onClick={() => void handleGenerateCode()}
            className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-xl bg-blue-600 hover:bg-blue-700 text-white px-4 py-2 text-xs font-semibold transition-colors cursor-pointer disabled:opacity-50 shrink-0"
          >
            {generatingCode ? 'Generating...' : 'Pair a device'}
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          <input
            type="text"
            maxLength={64}
            placeholder="Device label (e.g. My iPhone)"
            aria-label="New device label"
            value={pairingLabel}
            onChange={(e) => setPairingLabel(e.target.value)}
            className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-xs text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-blue-500 focus:outline-none"
          />
          <select
            aria-label="New device permission"
            value={pairingPermission}
            onChange={(e) =>
              setPairingPermission(e.target.value as RemoteDevicePermission)
            }
            className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3 py-2 text-xs text-slate-900 dark:text-white focus:border-blue-500 focus:outline-none"
          >
            {PERMISSION_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        {activeCode && (
          <div
            data-testid="pairing-code-display"
            className="rounded-xl border border-blue-200 dark:border-blue-900/60 bg-blue-50/70 dark:bg-blue-950/30 p-4 space-y-3"
          >
            {activeCode.funnel_public && (
              <div
                role="alert"
                data-testid="pairing-funnel-warning"
                className="rounded-lg border border-amber-300 dark:border-amber-700/70 bg-amber-50 dark:bg-amber-950/50 px-3 py-2 text-xs font-medium text-amber-900 dark:text-amber-200"
              >
                Tailscale Funnel is public. Private Tailscale Serve is recommended for Phone Access so yourOS stays private to your own devices.
              </div>
            )}

            {blockedTailscaleGuidance && (
              <div
                role="status"
                data-testid="pairing-qr-blocked-note"
                className="rounded-lg border border-amber-300 dark:border-amber-700/70 bg-amber-50 dark:bg-amber-950/50 px-3 py-2 text-xs font-medium text-amber-900 dark:text-amber-200"
              >
                {blockedTailscaleGuidance.qrBlockedNote}
              </div>
            )}

            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
              <div className="space-y-1">
                <p className="text-xs text-blue-900 dark:text-blue-200 font-medium">
                  {qrDataUrl && !blockedTailscaleGuidance
                    ? 'Scan this QR code with the yourOS iOS app, or enter the code below:'
                    : 'Enter this code on your phone or iPad:'}
                </p>
                <p
                  data-testid="pairing-code-value"
                  className="text-3xl font-mono font-bold tracking-[0.25em] text-slate-900 dark:text-white mt-1"
                >
                  {activeCode.code}
                </p>
                <div className="text-xs font-medium text-blue-900 dark:text-blue-200 pt-1">
                  {secondsLeft > 0 ? (
                    <span data-testid="pairing-code-countdown">
                      Expires in {formatCountdown(secondsLeft)}
                    </span>
                  ) : (
                    <span className="text-red-600 dark:text-red-400">
                      Code expired. Generate a new code.
                    </span>
                  )}
                </div>
              </div>

              {qrDataUrl && !blockedTailscaleGuidance && (
                <div className="shrink-0 flex justify-center sm:justify-end">
                  <img
                    src={qrDataUrl}
                    alt="Pairing QR code for yourOS iOS app"
                    data-testid="pairing-qr-code"
                    className="w-40 h-40 rounded-xl bg-white p-2 border border-blue-200 dark:border-blue-800 shadow-xs"
                  />
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Paired devices */}
      <div className="space-y-3 border-t border-slate-200 dark:border-slate-800 pt-5">
        <div className="flex items-center justify-between">
          <h4 className="text-sm font-semibold text-slate-900 dark:text-white">
            Paired devices ({activeDevices.length})
          </h4>
        </div>

        {loading ? (
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Loading paired devices...
          </p>
        ) : activeDevices.length === 0 ? (
          <p className="text-xs text-slate-500 dark:text-slate-400">
            No paired devices yet.
          </p>
        ) : (
          <ul className="space-y-2.5">
            {activeDevices.map((device) => {
              const isBusy = Boolean(busyDevices[device.device_id]);
              return (
                <li
                  key={device.device_id}
                  data-testid={`paired-device-${device.device_id}`}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 p-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3"
                >
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-slate-900 dark:text-white truncate">
                      {device.label || 'Unnamed device'}
                    </p>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Last seen: {formatLastSeen(device.last_seen_at)}
                    </p>
                  </div>

                  <div className="flex items-center gap-2 shrink-0">
                    <select
                      aria-label={`Permission for ${device.label || device.device_id}`}
                      value={device.permission}
                      disabled={isBusy}
                      onChange={(e) =>
                        void handlePermissionChange(
                          device.device_id,
                          e.target.value as RemoteDevicePermission,
                        )
                      }
                      className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-2.5 py-1.5 text-xs text-slate-900 dark:text-white focus:border-blue-500 focus:outline-none disabled:opacity-50"
                    >
                      {PERMISSION_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>

                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void handleRevokeDevice(device.device_id)}
                      className="min-h-[44px] sm:min-h-0 pointer-coarse:min-h-[44px] rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 hover:bg-red-100 dark:hover:bg-red-950/70 px-3 py-1.5 text-xs font-semibold text-red-700 dark:text-red-300 transition-colors cursor-pointer disabled:opacity-50"
                    >
                      Revoke
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        <p className="text-xs text-slate-500 dark:text-slate-400">
          Revoking a device blocks future access right away, but it cannot erase data already cached on an offline device.
        </p>
      </div>
    </section>
  );
}

export default PhoneAccessSettings;
