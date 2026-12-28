import { useState, type FormEvent } from 'react';
import {
  apiFetch,
  fetchMacCapabilities,
  REMOTE_CSRF_STORAGE_KEY,
  setRemoteCsrfToken,
  setRemoteSessionActive,
  type MacCapabilitiesStatus,
} from '../lib/remoteCsrf';
import {
  isNativeIos,
  parsePairingPayload,
  saveNativePairing,
  validateMacOrigin,
} from '../lib/serverOrigin';
import { scanQrCode } from '../lib/nativeBridge';
import { enterDemoMode } from '../lib/demoMode';
import Icon from './Icon';

export { REMOTE_CSRF_STORAGE_KEY };

export interface PairedSessionInfo {
  authenticated: boolean;
  device_id: string;
  label: string;
  permission: 'view' | 'interact' | 'control' | string;
  csrf_token: string;
  expires_at?: string | null;
  session_token?: string;
}

export interface RemotePairingScreenProps {
  onPaired?: (session: PairedSessionInfo) => void;
  initialError?: string | null;
}

interface PendingQrConfirmation {
  origin: string;
  host: string;
  macName: string;
  code: string;
  isTailscaleHost: boolean;
}

function storeCsrfToken(token: string): void {
  if (!token) return;
  setRemoteCsrfToken(token);
  setRemoteSessionActive(true);
}

function capabilityErrorMessage(status: Exclude<MacCapabilitiesStatus, 'ok'>): string {
  switch (status) {
    case 'unreachable':
      return 'Your computer may be asleep, Phone Access may be off, or yourOS on your computer may need an update.';
    case 'mac_outdated':
      return 'Update yourOS on your computer to pair with the iOS app.';
    case 'app_outdated':
      return 'Update the yourOS iOS app from the App Store to match your computer.';
    case 'disabled':
      return 'Turn on Phone Access in Settings on your computer first.';
  }
}

function isCameraDeniedError(err: unknown): boolean {
  if (!err) return false;
  if (typeof err === 'string') return err.includes('CAMERA_DENIED');
  if (err instanceof Error) {
    const code = (err as { code?: unknown }).code;
    return err.message.includes('CAMERA_DENIED') || code === 'CAMERA_DENIED';
  }
  if (typeof err === 'object') {
    const rec = err as { code?: unknown; message?: unknown };
    return (
      rec.code === 'CAMERA_DENIED' ||
      (typeof rec.message === 'string' && rec.message.includes('CAMERA_DENIED'))
    );
  }
  return false;
}

export function RemotePairingScreen({
  onPaired,
  initialError = null,
}: RemotePairingScreenProps) {
  const nativeIos = isNativeIos();
  const [macOriginInput, setMacOriginInput] = useState('');
  const [code, setCode] = useState('');
  const [deviceName, setDeviceName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState<string | null>(initialError);
  const [pendingQr, setPendingQr] = useState<PendingQrConfirmation | null>(null);

  const cleanCode = code.replace(/\D/g, '').slice(0, 6);
  const canSubmit = nativeIos
    ? cleanCode.length === 6 && macOriginInput.trim().length > 0 && !submitting
    : cleanCode.length === 6 && !submitting;

  const pairWithNativeMac = async (canonicalOrigin: string, pairingCode: string) => {
    setSubmitting(true);
    setError(null);

    try {
      const capabilities = await fetchMacCapabilities(canonicalOrigin);
      if (capabilities.status !== 'ok') {
        setError(capabilityErrorMessage(capabilities.status));
        return;
      }

      const trimmedName = deviceName.trim();
      const payload: {
        code: string;
        label?: string;
        device_label?: string;
        client_type: 'native';
      } = {
        code: pairingCode,
        client_type: 'native',
      };
      if (trimmedName) {
        payload.label = trimmedName;
        payload.device_label = trimmedName;
      }

      // Send directly to the chosen Mac origin with credentials omitted,
      // redirects blocked, and zero stale Authorization headers.
      const res = await fetch(`${canonicalOrigin}/api/remote-access/pair`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'omit',
        redirect: 'error',
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        let detail = '';
        try {
          const errBody = (await res.json()) as { detail?: unknown };
          if (typeof errBody.detail === 'string') {
            detail = errBody.detail;
          }
        } catch {
          // Non-JSON error body.
        }

        if (res.status === 429) {
          const retryAfterRaw = res.headers.get('Retry-After');
          const retrySeconds = retryAfterRaw ? Number.parseInt(retryAfterRaw, 10) : NaN;
          if (Number.isFinite(retrySeconds) && retrySeconds > 0) {
            const minutes = Math.ceil(retrySeconds / 60);
            setError(
              minutes > 1
                ? `Too many failed attempts. Please wait about ${minutes} minutes before trying again.`
                : `Too many failed attempts. Please wait ${retrySeconds} seconds before trying again.`,
            );
          } else {
            setError(
              detail || 'Too many failed attempts. Please wait a few minutes and try again.',
            );
          }
          return;
        }

        if (res.status === 401) {
          setError('That pairing code is invalid or expired. Generate a new code on your computer.');
          return;
        }

        setError(detail || 'Could not pair this device. Please try again.');
        return;
      }

      const session = (await res.json()) as PairedSessionInfo;
      const sessionToken =
        typeof session.session_token === 'string' ? session.session_token.trim() : '';
      if (!sessionToken) {
        setError('Update yourOS on your computer to pair with the iOS app.');
        return;
      }

      await saveNativePairing(canonicalOrigin, sessionToken);
      setPendingQr(null);
      storeCsrfToken(session.csrf_token);
      onPaired?.(session);
    } catch {
      setError('Your computer may be asleep, Phone Access may be off, or yourOS on your computer may need an update.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleScanQr = async () => {
    if (scanning || submitting) return;
    setScanning(true);
    setError(null);
    try {
      const raw = await scanQrCode();
      if (!raw) return;

      const parsed = parsePairingPayload(raw);
      if (!parsed) {
        setError(
          'That QR code is not a valid yourOS pairing code. Generate a new code in Settings on your computer.',
        );
        return;
      }

      const validated = validateMacOrigin(parsed.origin);
      if (!validated.ok) {
        setError(validated.error);
        return;
      }

      setPendingQr({
        origin: validated.origin,
        host: validated.host,
        macName: parsed.macName || validated.host,
        code: parsed.code,
        isTailscaleHost: validated.isTailscaleHost,
      });
    } catch (err) {
      if (isCameraDeniedError(err)) {
        setError(
          'Allow camera access for yourOS in iOS Settings to scan QR codes, or enter your code manually below.',
        );
      } else {
        setError('Could not scan the QR code. Check camera permissions in iOS Settings and try again.');
      }
    } finally {
      setScanning(false);
    }
  };

  const handleConfirmQrPair = async () => {
    if (!pendingQr || submitting) return;
    await pairWithNativeMac(pendingQr.origin, pendingQr.code);
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;

    if (nativeIos) {
      const validated = validateMacOrigin(macOriginInput);
      if (!validated.ok) {
        setError(validated.error);
        return;
      }
      await pairWithNativeMac(validated.origin, cleanCode);
      return;
    }

    setSubmitting(true);
    setError(null);

    try {
      const payload: { code: string; label?: string } = { code: cleanCode };
      const trimmedName = deviceName.trim();
      if (trimmedName) {
        payload.label = trimmedName;
      }

      const res = await apiFetch('/api/remote-access/pair', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        skipAuth: true,
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        let detail = '';
        try {
          const errBody = (await res.json()) as { detail?: unknown };
          if (typeof errBody.detail === 'string') {
            detail = errBody.detail;
          }
        } catch {
          // Non-JSON error body.
        }

        if (res.status === 429) {
          const retryAfterRaw = res.headers.get('Retry-After');
          const retrySeconds = retryAfterRaw ? Number.parseInt(retryAfterRaw, 10) : NaN;
          if (Number.isFinite(retrySeconds) && retrySeconds > 0) {
            const minutes = Math.ceil(retrySeconds / 60);
            setError(
              minutes > 1
                ? `Too many failed attempts. Please wait about ${minutes} minutes before trying again.`
                : `Too many failed attempts. Please wait ${retrySeconds} seconds before trying again.`,
            );
          } else {
            setError(
              detail || 'Too many failed attempts. Please wait a few minutes and try again.',
            );
          }
          return;
        }

        if (res.status === 401) {
          setError(
            detail ||
              'That pairing code is invalid or expired. Generate a new code on your computer.',
          );
          return;
        }

        setError(detail || 'Could not pair this device. Please try again.');
        return;
      }

      const session = (await res.json()) as PairedSessionInfo;
      storeCsrfToken(session.csrf_token);
      onPaired?.(session);
    } catch {
      setError(
        'Could not reach your computer. Make sure your computer is awake and Tailscale is connected.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      data-testid="remote-pairing-screen"
      className="min-h-screen bg-gradient-to-br from-sky-50 via-indigo-50/70 to-violet-50 dark:from-slate-950 dark:via-indigo-950/60 dark:to-slate-900 text-slate-900 dark:text-slate-100 flex items-center justify-center p-4"
    >
      <div className="w-full max-w-md rounded-2xl border border-indigo-100/90 dark:border-indigo-500/20 bg-white dark:bg-slate-900 shadow-xl shadow-indigo-950/5 dark:shadow-black/40 p-6 sm:p-8 space-y-6">
        <div className="space-y-3 text-center">
          <div
            aria-hidden="true"
            className="mx-auto flex h-[52px] w-[52px] items-center justify-center rounded-2xl bg-gradient-to-br from-blue-600 via-indigo-600 to-violet-600 text-white shadow-md shadow-indigo-500/25"
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              className="h-6 w-6"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M10 13a5 5 0 0 0 7.54.54l2.92-2.92a5 5 0 0 0-7.07-7.07L11.72 5.2" />
              <path d="M14 11a5 5 0 0 0-7.54-.54l-2.92 2.92a5 5 0 0 0 7.07 7.07l1.66-1.66" />
            </svg>
          </div>
          <div className="space-y-1.5">
            <h1 className="text-2xl font-semibold tracking-tight text-slate-900 dark:text-white">
              Connect to yourOS
            </h1>
            <p className="text-sm text-slate-600 dark:text-slate-400">
              {nativeIos
                ? 'Scan the QR code in yourOS Settings on your computer, or enter your computer address and 6-digit pairing code.'
                : 'Enter the 6-digit single-use pairing code shown in yourOS Settings on your computer.'}
            </p>
          </div>
        </div>

        {!nativeIos && (
          <div className="rounded-xl border border-indigo-200/80 dark:border-indigo-900/60 bg-indigo-50/70 dark:bg-indigo-950/40 px-4 py-3 text-xs text-indigo-900 dark:text-indigo-200 leading-relaxed">
            Tip: Add yourOS to your Home Screen first, then enter the code here so your sign-in stays saved.
          </div>
        )}

        {nativeIos && (
          <div className="space-y-4">
            <button
              type="button"
              data-testid="scan-qr-button"
              disabled={scanning || submitting}
              onClick={() => void handleScanQr()}
              className="w-full min-h-[48px] inline-flex items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 active:from-blue-700 active:to-indigo-700 disabled:opacity-50 text-white font-semibold text-sm py-3 px-4 shadow-md shadow-blue-600/20 transition-all cursor-pointer disabled:cursor-not-allowed"
            >
              <span aria-hidden="true" className="inline-flex items-center">
                <Icon name="qr_code_scanner" size={20} />
              </span>
              <span>{scanning ? 'Opening camera...' : 'Scan QR Code'}</span>
            </button>

            {pendingQr && (
              <div
                data-testid="qr-confirmation-card"
                className="rounded-xl border border-indigo-200 dark:border-indigo-800 bg-indigo-50/70 dark:bg-indigo-950/40 p-4 space-y-3"
              >
                <div className="space-y-1">
                  <p className="text-xs font-semibold uppercase tracking-wide text-indigo-800 dark:text-indigo-300">
                    Confirm your computer
                  </p>
                  <p className="text-sm font-semibold text-slate-900 dark:text-white">
                    {pendingQr.macName}
                  </p>
                  <p className="text-xs font-mono text-slate-700 dark:text-slate-300 break-all">
                    {pendingQr.origin}
                  </p>
                </div>

                {!pendingQr.isTailscaleHost && (
                  <div
                    role="alert"
                    data-testid="non-tailscale-host-warning"
                    className="rounded-lg border border-amber-300 dark:border-amber-700 bg-amber-50 dark:bg-amber-950/50 px-3 py-2 text-xs text-amber-900 dark:text-amber-200"
                  >
                    This host is not a Tailscale (*.ts.net) address. Only pair if you recognize and trust this server.
                  </div>
                )}

                <div className="flex items-center gap-2 pt-1">
                  <button
                    type="button"
                    data-testid="confirm-qr-pair-button"
                    disabled={submitting}
                    onClick={() => void handleConfirmQrPair()}
                    className="flex-1 min-h-[44px] rounded-xl bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 disabled:opacity-50 text-white text-sm font-semibold px-4 py-2 shadow-sm shadow-blue-600/20 transition-all cursor-pointer disabled:cursor-not-allowed"
                  >
                    {submitting ? 'Pairing...' : 'Pair with this computer'}
                  </button>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => setPendingQr(null)}
                    className="min-h-[44px] rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-700 dark:text-slate-200 text-sm font-medium px-3.5 py-2 transition-colors cursor-pointer"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}

            <div className="relative flex items-center" aria-hidden="true">
              <div className="flex-grow border-t border-indigo-100 dark:border-slate-800" />
              <span className="mx-3 flex-shrink text-xs font-medium text-slate-600 dark:text-slate-400">
                or enter manually
              </span>
              <div className="flex-grow border-t border-indigo-100 dark:border-slate-800" />
            </div>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          {nativeIos && (
            <div className="space-y-1.5">
              <label
                htmlFor="remote-mac-origin"
                className="block text-sm font-medium text-slate-700 dark:text-slate-300"
              >
                Tailscale HTTPS address
              </label>
              <input
                id="remote-mac-origin"
                data-testid="mac-origin-input"
                name="origin"
                type="text"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                placeholder="my-mac.tail1234.ts.net"
                value={macOriginInput}
                onChange={(e) => {
                  setMacOriginInput(e.target.value);
                  if (error) setError(null);
                }}
                disabled={submitting}
                aria-label="Tailscale HTTPS address"
                className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3.5 py-2.5 text-base text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 disabled:opacity-60 transition-colors"
              />
            </div>
          )}

          <div className="space-y-1.5">
            <label
              htmlFor="remote-pairing-code"
              className="block text-sm font-medium text-slate-700 dark:text-slate-300"
            >
              6-digit pairing code
            </label>
            <input
              id="remote-pairing-code"
              name="code"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]*"
              maxLength={6}
              placeholder="000000"
              value={cleanCode}
              onChange={(e) => {
                setCode(e.target.value.replace(/\D/g, '').slice(0, 6));
                if (error) setError(null);
              }}
              disabled={submitting}
              aria-label="6-digit pairing code"
              className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-4 py-3 text-center text-2xl font-mono tracking-[0.35em] text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 disabled:opacity-60 transition-colors"
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="remote-device-name"
              className="block text-sm font-medium text-slate-700 dark:text-slate-300"
            >
              Device name <span className="text-slate-500 dark:text-slate-400 font-normal">(optional)</span>
            </label>
            <input
              id="remote-device-name"
              name="label"
              type="text"
              maxLength={64}
              placeholder="My iPhone"
              value={deviceName}
              onChange={(e) => setDeviceName(e.target.value)}
              disabled={submitting}
              aria-label="Device name"
              className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3.5 py-2.5 text-base text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 disabled:opacity-60 transition-colors"
            />
          </div>

          {error && (
            <div
              role="alert"
              data-testid="remote-pairing-error"
              className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 px-3.5 py-2.5 text-sm text-red-700 dark:text-red-300"
            >
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={!canSubmit}
            className="w-full min-h-[44px] rounded-xl bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 active:from-blue-700 active:to-indigo-700 disabled:bg-none disabled:bg-slate-300 dark:disabled:bg-slate-700 disabled:text-slate-600 dark:disabled:text-slate-300 text-white font-semibold text-sm py-3 px-4 shadow-sm shadow-blue-600/15 disabled:shadow-none transition-all cursor-pointer disabled:cursor-not-allowed"
          >
            {submitting ? 'Connecting...' : 'Pair device'}
          </button>
        </form>

        <div className="border-t border-indigo-100/80 dark:border-slate-800 pt-4 space-y-2 text-center">
          <button
            type="button"
            data-testid="try-demo-mode-button"
            disabled={submitting}
            onClick={() => enterDemoMode()}
            className="w-full min-h-[44px] inline-flex items-center justify-center gap-2 rounded-xl border border-indigo-200/80 dark:border-indigo-400/30 bg-indigo-50/80 hover:bg-indigo-100/80 dark:bg-indigo-500/10 dark:hover:bg-indigo-500/20 text-indigo-700 dark:text-indigo-200 font-semibold text-sm py-2.5 px-4 transition-colors cursor-pointer disabled:opacity-50"
          >
            <span aria-hidden="true" className="inline-flex items-center">
              <Icon name="auto_awesome" size={18} />
            </span>
            <span>Try Demo Mode</span>
          </button>
          <p className="text-xs text-slate-600 dark:text-slate-400">
            Explore yourOS with sample tasks, agents, and chat without connecting a computer.
          </p>
        </div>
      </div>
    </div>
  );
}

export default RemotePairingScreen;
