import { useState, type FormEvent } from 'react';

export const REMOTE_CSRF_STORAGE_KEY = 'youros_remote_csrf';

export interface PairedSessionInfo {
  authenticated: boolean;
  device_id: string;
  label: string;
  permission: 'view' | 'interact' | 'control' | string;
  csrf_token: string;
}

export interface RemotePairingScreenProps {
  onPaired?: (session: PairedSessionInfo) => void;
  initialError?: string | null;
}

function storeCsrfToken(token: string): void {
  if (!token) return;
  try {
    sessionStorage.setItem(REMOTE_CSRF_STORAGE_KEY, token);
  } catch {
    // Private browsing or storage restrictions should not break pairing.
  }
}

export function RemotePairingScreen({
  onPaired,
  initialError = null,
}: RemotePairingScreenProps) {
  const [code, setCode] = useState('');
  const [deviceName, setDeviceName] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(initialError);

  const cleanCode = code.replace(/\D/g, '').slice(0, 6);
  const canSubmit = cleanCode.length === 6 && !submitting;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;

    setSubmitting(true);
    setError(null);

    try {
      const payload: { code: string; label?: string } = { code: cleanCode };
      const trimmedName = deviceName.trim();
      if (trimmedName) {
        payload.label = trimmedName;
      }

      const res = await fetch('/api/remote-access/pair', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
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
              'That pairing code is invalid or expired. Generate a new 6-digit code in yourOS Settings on your Mac.',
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
        'Could not reach your Mac. Make sure your Mac is awake and Tailscale is connected.',
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      data-testid="remote-pairing-screen"
      className="min-h-screen bg-slate-50 dark:bg-slate-950 text-slate-900 dark:text-slate-100 flex items-center justify-center p-4"
    >
      <div className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-sm p-6 sm:p-8 space-y-6">
        <div className="space-y-2 text-center">
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900 dark:text-white">
            Connect to yourOS
          </h1>
          <p className="text-sm text-slate-600 dark:text-slate-400">
            Enter the 6-digit single-use pairing code shown in yourOS Settings on your Mac.
          </p>
        </div>

        <div className="rounded-xl border border-blue-200 dark:border-blue-900/60 bg-blue-50/70 dark:bg-blue-950/40 px-4 py-3 text-xs text-blue-900 dark:text-blue-200 leading-relaxed">
          Tip: Add yourOS to your Home Screen first, then enter the code here so your sign-in stays saved.
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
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
              className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-4 py-3 text-center text-2xl font-mono tracking-[0.35em] text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20 disabled:opacity-60"
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="remote-device-name"
              className="block text-sm font-medium text-slate-700 dark:text-slate-300"
            >
              Device name <span className="text-slate-400 font-normal">(optional)</span>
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
              className="w-full rounded-xl border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-950 px-3.5 py-2.5 text-sm text-slate-900 dark:text-white placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20 disabled:opacity-60"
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
            className="w-full rounded-xl bg-blue-600 hover:bg-blue-700 active:bg-blue-800 disabled:bg-slate-300 dark:disabled:bg-slate-700 disabled:text-slate-500 dark:disabled:text-slate-400 text-white font-medium text-sm py-3 px-4 transition-colors cursor-pointer disabled:cursor-not-allowed"
          >
            {submitting ? 'Connecting...' : 'Pair device'}
          </button>
        </form>
      </div>
    </div>
  );
}

export default RemotePairingScreen;
