import { useEffect, useRef, useState } from "react";
import Icon from "./Icon";

export type ExportFormat = "markdown" | "csv";
export type ExportButtonVariant = "menu-item" | "button";

interface Props {
  /** Path the export endpoint lives at, e.g. "/api/export/tasks?status=open" */
  buildUrl: (format: ExportFormat) => string;
  /** Formats the user can pick from */
  formats?: ExportFormat[];
  /** Friendly label that appears in the success message, e.g. "tasks" */
  contentLabel?: string;
  /** Visual variant: full-width menu item (default) or standalone toolbar button */
  variant?: ExportButtonVariant;
}

const FORMAT_LABELS: Record<ExportFormat, string> = {
  markdown: "As Markdown",
  csv: "As CSV",
};

const FORMAT_EXT: Record<ExportFormat, string> = {
  markdown: "md",
  csv: "csv",
};

export default function ExportButton({
  buildUrl,
  formats = ["markdown", "csv"],
  contentLabel = "file",
  variant = "menu-item",
}: Props) {
  const [open, setOpen] = useState(false);
  const [confirmation, setConfirmation] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onClick = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, [open]);

  useEffect(() => {
    if (!confirmation) return;
    const t = setTimeout(() => setConfirmation(null), 3000);
    return () => clearTimeout(t);
  }, [confirmation]);

  const triggerDownload = (format: ExportFormat) => {
    const url = buildUrl(format);
    // Create a temporary anchor and click it. The backend's
    // Content-Disposition header tells the browser to save it.
    const a = document.createElement("a");
    a.href = url;
    a.rel = "noopener";
    // Hint a default filename. The server's header will override this
    // when present, but it gives a sensible fallback.
    a.download = `${contentLabel}.${FORMAT_EXT[format]}`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setOpen(false);
    setConfirmation(`Downloaded ${contentLabel}.${FORMAT_EXT[format]}`);
  };

  const isButton = variant === "button";
  const wrapperClass = isButton ? "relative w-auto" : "relative w-full";
  const triggerClass = isButton
    ? "inline-flex items-center justify-center gap-2 px-3.5 py-2 min-h-[44px] rounded-lg text-sm font-medium bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-slate-800 transition-colors"
    : "w-full text-left px-3 py-2 text-sm flex items-center gap-2 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors text-slate-700 dark:text-slate-300";

  return (
    <div className={wrapperClass} ref={ref}>
      <button
        type="button"
        data-testid="export-button"
        onClick={() => setOpen((v) => !v)}
        className={triggerClass}
        title="Download as a file"
      >
        <Icon name="download" className="text-slate-600 dark:text-slate-400 text-sm" />
        <span>Download</span>
      </button>
      {open && (
        <div
          data-testid="export-menu"
          className="absolute right-0 mt-2 w-44 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-lg shadow-lg z-20"
        >
          {formats.map((f) => (
            <button
              type="button"
              key={f}
              data-testid={`export-option-${f}`}
              onClick={() => triggerDownload(f)}
              className="w-full text-left px-3 py-2 text-sm text-slate-800 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800 first:rounded-t-lg last:rounded-b-lg"
            >
              {FORMAT_LABELS[f]}
            </button>
          ))}
        </div>
      )}
      {confirmation && (
        <div
          data-testid="export-confirmation"
          className="absolute right-0 top-10 text-xs text-emerald-800 dark:text-emerald-300 bg-emerald-500/15 border border-emerald-500/30 rounded-md px-2 py-1 whitespace-nowrap"
        >
          {confirmation}
        </div>
      )}
    </div>
  );
}
