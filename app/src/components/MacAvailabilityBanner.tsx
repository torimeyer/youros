export type MacAvailabilityStatus =
  | 'online'
  | 'mac_asleep'
  | 'reconnecting'
  | 'backend_stopped'
  | 'tailscale_disconnected'
  | 'revoked';

export interface MacAvailabilityBannerProps {
  status: MacAvailabilityStatus;
  lastSeenAt?: string | number | Date | null;
  onRetry?: () => void;
  onReturnToPairing?: () => void;
}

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
  lastSeenAt = null,
  onRetry,
  onReturnToPairing,
}: MacAvailabilityBannerProps) {
  if (status === 'online') {
    return null;
  }

  const formattedLastSeen = formatLastSeen(lastSeenAt);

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
