import { useEffect, useRef, useState } from 'react';

export type MacAvailabilityStatus =
  | 'online'
  | 'mac_asleep'
  | 'reconnecting'
  | 'backend_stopped'
  | 'tailscale_disconnected'
  | 'revoked';

export const WAKEUP_RECONNECT_GRACE_MS = 1500;

export interface MacAvailabilityBannerProps {
  status: MacAvailabilityStatus;
  reconnectGraceMs?: number;
  lastSeenAt?: string | number | Date | null;
  onRetry?: () => void;
  onReturnToPairing?: () => void;
  canWakeMac?: boolean;
  onWakeMac?: () => Promise<boolean | void> | boolean | void;
}

const WAKE_FIRST_POLL_MS = 2500;
const WAKE_SECOND_POLL_MS = 5500;

function formatLastSeen(value?: string | number | Date | null): string | null {
  if (value === null || value === undefined || value === '') return null;
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  try {
    return date.toLocaleString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
    });
  } catch {
    return date.toISOString();
  }
}

export function MacAvailabilityBanner({
  status,
  reconnectGraceMs = 0,
  lastSeenAt = null,
  onRetry,
  onReturnToPairing,
  canWakeMac = false,
  onWakeMac,
}: MacAvailabilityBannerProps) {
  const [waking, setWaking] = useState(false);
  const wakeTimersRef = useRef<Array<ReturnType<typeof setTimeout>>>([]);
  const onRetryRef = useRef(onRetry);
  onRetryRef.current = onRetry;

  const prevStatusRef = useRef<MacAvailabilityStatus | null>(null);
  const reconnectTokenRef = useRef(0);
  if (status === 'reconnecting' && prevStatusRef.current !== 'reconnecting') {
    reconnectTokenRef.current += 1;
  }
  prevStatusRef.current = status;
  const currentReconnectToken = reconnectTokenRef.current;

  const [revealedReconnectToken, setRevealedReconnectToken] = useState<number>(0);

  useEffect(() => {
    if (status !== 'reconnecting' || reconnectGraceMs <= 0) {
      return;
    }
    const token = currentReconnectToken;
    const timer = setTimeout(() => {
      setRevealedReconnectToken(token);
    }, reconnectGraceMs);
    return () => {
      clearTimeout(timer);
    };
  }, [status, reconnectGraceMs, currentReconnectToken]);

  const clearWakeTimers = () => {
    for (const timer of wakeTimersRef.current) {
      clearTimeout(timer);
    }
    wakeTimersRef.current = [];
  };

  useEffect(() => {
    if (status !== 'mac_asleep') {
      clearWakeTimers();
      setWaking(false);
    }
  }, [status]);

  useEffect(() => {
    return () => {
      clearWakeTimers();
    };
  }, []);

  const suppressedByGrace =
    status === 'reconnecting' &&
    reconnectGraceMs > 0 &&
    revealedReconnectToken !== currentReconnectToken;

  if (status === 'online' || suppressedByGrace) {
    return null;
  }

  const handleWakeClick = () => {
    if (waking) return;
    clearWakeTimers();
    setWaking(true);
    try {
      void Promise.resolve(onWakeMac?.()).catch(() => {});
    } catch {
      // Ignore synchronous bridge errors and still retry availability.
    }
    const firstTimer = setTimeout(() => {
      onRetryRef.current?.();
    }, WAKE_FIRST_POLL_MS);
    const secondTimer = setTimeout(() => {
      onRetryRef.current?.();
      setWaking(false);
    }, WAKE_SECOND_POLL_MS);
    wakeTimersRef.current = [firstTimer, secondTimer];
  };

  const formattedLastSeen = formatLastSeen(lastSeenAt);
  const showWakeAction = status === 'mac_asleep' && canWakeMac && Boolean(onWakeMac);

  let title = '';
  let description = '';
  let toneClasses =
    'border-amber-200 dark:border-amber-900/60 bg-amber-50 dark:bg-amber-950/30 text-amber-950 dark:text-amber-100';

  switch (status) {
    case 'mac_asleep':
      title = 'Your computer appears to be asleep or offline';
      description = formattedLastSeen
        ? `Last seen ${formattedLastSeen}. Wake your computer to reconnect.`
        : 'Wake your computer to reconnect and resume live updates.';
      break;
    case 'reconnecting':
      title = 'Reconnecting to your computer...';
      description =
        'yourOS may be restarting on your computer. This usually takes a few seconds.';
      toneClasses =
        'border-blue-200 dark:border-blue-900/60 bg-blue-50 dark:bg-blue-950/30 text-blue-950 dark:text-blue-100';
      break;
    case 'backend_stopped':
      title = 'yourOS is not running on your computer';
      description =
        'Open your computer and start yourOS, then check again once the app is running.';
      break;
    case 'tailscale_disconnected':
      title = 'Tailscale is not connected';
      description =
        'Open the Tailscale app on this device and on your computer, confirm both are connected, and try again.';
      break;
    case 'revoked':
      title = 'This device was disconnected';
      description =
        'Access for this device was revoked from yourOS Settings on your computer. Pair again to reconnect.';
      toneClasses =
        'border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 text-red-950 dark:text-red-100';
      break;
  }

  return (
    <div
      role={status === 'revoked' ? 'alert' : 'status'}
      data-testid="mac-availability-banner"
      data-status={status}
      className={`rounded-xl border px-4 py-3 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 ${toneClasses}`}
    >
      <div className="space-y-0.5">
        <p className="text-sm font-semibold">{title}</p>
        <p className="text-xs opacity-90">{description}</p>
        {showWakeAction && (
          <p className="text-[11px] opacity-75">Works on home Wi-Fi</p>
        )}
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {status === 'revoked' && onReturnToPairing && (
          <button
            type="button"
            onClick={onReturnToPairing}
            className="rounded-lg bg-red-600 hover:bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors cursor-pointer"
          >
            Return to pairing
          </button>
        )}

        {showWakeAction && (
          <button
            type="button"
            disabled={waking}
            onClick={handleWakeClick}
            className="rounded-lg bg-amber-600 hover:bg-amber-700 disabled:opacity-70 px-3 py-1.5 text-xs font-semibold text-white transition-colors cursor-pointer disabled:cursor-default"
          >
            {waking ? 'Waking Mac...' : 'Wake Mac'}
          </button>
        )}

        {status !== 'revoked' && status !== 'reconnecting' && onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="rounded-lg border border-current/25 bg-white/70 dark:bg-slate-900/60 hover:bg-white dark:hover:bg-slate-900 px-3 py-1.5 text-xs font-semibold transition-colors cursor-pointer"
          >
            Check again
          </button>
        )}
      </div>
    </div>
  );
}

export default MacAvailabilityBanner;
