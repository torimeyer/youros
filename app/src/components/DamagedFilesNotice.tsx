import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { useHostPlatformCopy } from "../lib/hostPlatformCopy";
import ConfirmModal from "./ConfirmModal";
import Icon from "./Icon";

interface DamagedFile {
  file: string;
  path: string;
  kept_at: string;
  found_at: string | null;
}

function describe(file: string): { title: string; effect: string } {
  const plan = /^(S\d{1,5})\.json$/.exec(file);
  if (plan) {
    return {
      title: `Some progress for plan ${plan[1]} was damaged`,
      effect: "New progress is still saved, but older progress is missing.",
    };
  }
  if (file === "task_source.json") {
    return {
      title: "The links from tasks to their plans and messages were damaged",
      effect: "Tasks still work, but older links are missing.",
    };
  }
  const titles: Record<string, string> = {
    "start_records.json": "The record of work already started was damaged",
    "workflows.json": "Your saved workflows were damaged",
  };
  return {
    title: titles[file] ?? `${file} was damaged`,
    effect: "Nothing new will start from it until it is repaired or you start fresh.",
  };
}

export default function DamagedFilesNotice() {
  const [files, setFiles] = useState<DamagedFile[]>([]);
  const [asking, setAsking] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ file: string; text: string } | null>(null);
  const hostCopy = useHostPlatformCopy({ enabled: files.length > 0 });

  const load = useCallback(async () => {
    try {
      const found = await api.get<DamagedFile[]>("/damaged-files");
      setFiles(Array.isArray(found) ? found : []);
    } catch {
      // This notice is extra help. Plans must work without it.
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const startFresh = async () => {
    const file = asking;
    setAsking(null);
    if (!file || busy) return;
    setBusy(file);
    setFailed(null);
    try {
      await api.post("/damaged-files/start-fresh", { file });
      setFiles((current) => current.filter((f) => f.file !== file));
    } catch (err) {
      const text = err instanceof Error && err.message ? err.message : "Could not start fresh.";
      setFailed({ file, text });
    } finally {
      setBusy(null);
    }
    await load();
  };

  if (files.length === 0) return null;

  return (
    <div className="mb-4 space-y-2">
      {files.map(({ file, kept_at }) => {
        const { title, effect } = describe(file);
        return (
          <div
            key={file}
            data-testid="damaged-file-notice"
            className="flex flex-col gap-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900 sm:flex-row sm:items-center dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200"
          >
            <div className="flex min-w-0 flex-1 items-start gap-2">
              <Icon name="warning" size={18} className="mt-0.5 shrink-0" />
              <div className="min-w-0">
                <p className="font-medium">{title}</p>
                <p className="text-xs break-words [overflow-wrap:anywhere]">
                  {effect} The original is safe at {kept_at}
                </p>
                {failed?.file === file && (
                  <p role="alert" className="mt-1 text-xs font-medium text-red-700 dark:text-red-300">
                    {failed.text}
                  </p>
                )}
              </div>
            </div>
            <button
              type="button"
              aria-label={`Start fresh: ${title}`}
              onClick={() => setAsking(file)}
              disabled={busy !== null}
              className="min-h-[44px] shrink-0 rounded-lg border border-amber-300 px-4 font-medium hover:bg-amber-100 disabled:opacity-50 dark:border-amber-700 dark:hover:bg-amber-900/40"
            >
              {busy === file ? "Waiting for approval..." : "Start fresh"}
            </button>
          </div>
        );
      })}
      <ConfirmModal
        open={asking !== null}
        title="Start fresh without this file?"
        message={`${asking ? describe(asking).title : ""}. yourOS will carry on without what was in it. The damaged original is kept, and ${hostCopy.host} will ask you to approve.`}
        confirmLabel="Start fresh"
        onConfirm={() => void startFresh()}
        onCancel={() => setAsking(null)}
      />
    </div>
  );
}
