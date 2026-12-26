import { useState, useEffect, useCallback, useMemo } from "react";
import SharePopover from "./SharePopover";
import Icon from "./Icon";
import { api } from "../lib/api";
import { reportError } from "../lib/reportError";
import { TEAM_MODE_VISIBLE, useAppStore } from "../stores/app";

export interface Label {
  id: string;
  name: string;
  color: string;
  task_count: number;
  open_count?: number;
  closed_count?: number;
}

interface LabelsResponse {
  labels: Label[];
}

interface ColorsResponse {
  colors: string[];
}

interface CreateLabelResponse {
  label: Label;
}

interface Props {
  /** Called when the user clicks a label to filter tasks by it. */
  onFilterByLabel?: (labelId: string | null) => void;
  /** The currently active label filter, if any. */
  activeLabelId?: string | null;
  /** Callback to notify parent that labels changed (so task list can refresh). */
  onLabelsChanged?: () => void;
}

const FALLBACK_COLOR = "#3b82f6";

function formatTaskCount(label: Label): string {
  if (label.task_count === 0) return "0 tasks";
  if (typeof label.open_count === "number") {
    const closedCount = label.closed_count ?? Math.max(0, label.task_count - label.open_count);
    if (closedCount > 0) {
      return `${label.open_count} open · ${label.task_count} total`;
    }
    return `${label.open_count} open`;
  }
  return `${label.task_count} ${label.task_count === 1 ? "task" : "tasks"}`;
}

export default function LabelsView({ onFilterByLabel, activeLabelId, onLabelsChanged }: Props) {
  const instanceMode = useAppStore((s) => s.instanceMode);
  const [labels, setLabels] = useState<Label[]>([]);
  const [colors, setColors] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [showCreate, setShowCreate] = useState(false);
  const [newName, setNewName] = useState("");
  const [newColor, setNewColor] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sharingLabelId, setSharingLabelId] = useState<string | null>(null);
  const [labelAllBusy, setLabelAllBusy] = useState(false);
  const [labelAllResult, setLabelAllResult] = useState<string | null>(null);
  const [labelAllError, setLabelAllError] = useState<string | null>(null);

  const [searchQuery, setSearchQuery] = useState("");
  const [selectMode, setSelectMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);

  const [editingLabelId, setEditingLabelId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editColor, setEditColor] = useState("");
  const [editBusy, setEditBusy] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  const [mergingLabelId, setMergingLabelId] = useState<string | null>(null);
  const [mergeTargetId, setMergeTargetId] = useState("");
  const [mergeBusy, setMergeBusy] = useState(false);
  const [mergeError, setMergeError] = useState<string | null>(null);

  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const fetchLabels = useCallback(async () => {
    try {
      const res = await api.get<LabelsResponse>("/labels");
      setLabels(res.labels ?? []);
    } catch (e) {
      reportError("Failed to fetch labels", e);
    } finally {
      setLoading(false);
    }
  }, []);

  const fetchColors = useCallback(async () => {
    try {
      const res = await api.get<ColorsResponse>("/labels/colors");
      const nextColors = res.colors ?? [];
      setColors(nextColors);
      if (nextColors.length > 0) {
        setNewColor((prev) => prev || nextColors[0]);
      }
    } catch (e) {
      reportError("Failed to fetch colors", e);
    }
  }, []);

  useEffect(() => {
    fetchLabels();
    fetchColors();
  }, [fetchLabels, fetchColors]);

  const sortedLabels = useMemo(() => {
    return [...labels].sort((a, b) => {
      const aOpen = a.open_count ?? a.task_count;
      const bOpen = b.open_count ?? b.task_count;
      if (bOpen !== aOpen) return bOpen - aOpen;
      if (b.task_count !== a.task_count) return b.task_count - a.task_count;
      return a.name.localeCompare(b.name);
    });
  }, [labels]);

  const showSearch = labels.length > 8;
  const visibleLabels = useMemo(() => {
    if (!showSearch) return sortedLabels;
    const q = searchQuery.trim().toLowerCase();
    if (!q) return sortedLabels;
    return sortedLabels.filter((l) => l.name.toLowerCase().includes(q));
  }, [showSearch, sortedLabels, searchQuery]);

  const effectiveNewColor = newColor || colors[0] || FALLBACK_COLOR;

  const toggleCreateForm = () => {
    setShowCreate((prev) => {
      const next = !prev;
      if (next) {
        setNewColor((c) => c || colors[0] || FALLBACK_COLOR);
        setError(null);
      } else {
        setNewName("");
        setError(null);
      }
      return next;
    });
  };

  const createLabel = async () => {
    const name = newName.trim();
    if (!name) return;
    const color = newColor || colors[0] || FALLBACK_COLOR;
    setNewColor(color);
    setError(null);
    try {
      const res = await api.post<CreateLabelResponse>("/labels", { name, color });
      setLabels((prev) => [...prev, res.label]);
      setNewName("");
      setNewColor(colors[0] || FALLBACK_COLOR);
      setShowCreate(false);
      onLabelsChanged?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not create label";
      setError(msg);
    }
  };

  const deleteLabel = async (label: Label) => {
    try {
      await api.delete("/labels/" + label.id);
      setLabels((prev) => prev.filter((l) => l.id !== label.id));
      setSelectedIds((prev) => {
        if (!prev.has(label.id)) return prev;
        const next = new Set(prev);
        next.delete(label.id);
        return next;
      });
      if (activeLabelId === label.id) {
        onFilterByLabel?.(null);
      }
      onLabelsChanged?.();
    } catch (e) {
      reportError("Failed to delete label", e);
    }
  };

  const handleCreateKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      createLabel();
    }
    if (e.key === "Escape") {
      setShowCreate(false);
      setNewName("");
      setError(null);
    }
  };

  const startEdit = (label: Label) => {
    setEditingLabelId(label.id);
    setEditName(label.name);
    setEditColor(label.color);
    setEditError(null);
    setMergingLabelId(null);
    setSharingLabelId(null);
  };

  const saveEdit = async (label: Label) => {
    const name = editName.trim();
    if (!name) return;
    const color = editColor || label.color;
    setEditBusy(true);
    setEditError(null);
    try {
      const res = await api.patch<{ label?: Label }>(`/labels/${label.id}`, { name, color });
      const updated = res?.label;
      setLabels((prev) =>
        prev.map((l) =>
          l.id === label.id
            ? {
                ...l,
                ...(updated ?? {}),
                name: updated?.name ?? name,
                color: updated?.color ?? color,
              }
            : l
        )
      );
      setEditingLabelId(null);
      onLabelsChanged?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not update label";
      setEditError(msg);
    } finally {
      setEditBusy(false);
    }
  };

  const startMerge = (label: Label) => {
    const candidates = sortedLabels.filter((l) => l.id !== label.id);
    if (candidates.length === 0) return;
    setMergingLabelId(label.id);
    setMergeTargetId(candidates[0].id);
    setMergeError(null);
    setEditingLabelId(null);
    setSharingLabelId(null);
  };

  const confirmMerge = async (source: Label) => {
    if (!mergeTargetId || mergeTargetId === source.id) return;
    setMergeBusy(true);
    setMergeError(null);
    setActionError(null);
    setStatusMessage(null);
    try {
      const target = labels.find((l) => l.id === mergeTargetId);
      const res = await api.post<{
        result: string;
        source_id: string;
        target_id: string;
        tasks_updated?: number;
      }>("/labels/merge", {
        source_id: source.id,
        target_id: mergeTargetId,
      });
      setMergingLabelId(null);
      if (activeLabelId === source.id) {
        onFilterByLabel?.(mergeTargetId);
      }
      const updatedCount = res?.tasks_updated ?? 0;
      setStatusMessage(
        `Merged "${source.name}" into "${target?.name ?? "target label"}"` +
          (updatedCount > 0 ? ` (${updatedCount} ${updatedCount === 1 ? "task" : "tasks"} updated).` : ".")
      );
      await fetchLabels();
      onLabelsChanged?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not merge labels";
      setMergeError(msg);
    } finally {
      setMergeBusy(false);
    }
  };

  const toggleSelectMode = () => {
    setSelectMode((prev) => {
      if (prev) {
        setSelectedIds(new Set());
        setConfirmReset(false);
      } else {
        setEditingLabelId(null);
        setMergingLabelId(null);
        setSharingLabelId(null);
      }
      return !prev;
    });
  };

  const toggleSelected = (labelId: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(labelId)) next.delete(labelId);
      else next.add(labelId);
      return next;
    });
  };

  const selectUnused = () => {
    const unusedIds = labels
      .filter((l) => l.task_count === 0 || l.open_count === 0)
      .map((l) => l.id);
    setSelectedIds(new Set(unusedIds));
  };

  const bulkDeleteSelected = async () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;
    setBulkBusy(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const res = await api.post<{ result: string; deleted_count?: number }>(
        "/labels/bulk-delete",
        { label_ids: ids }
      );
      const idSet = new Set(ids);
      setLabels((prev) => prev.filter((l) => !idSet.has(l.id)));
      if (activeLabelId && idSet.has(activeLabelId)) {
        onFilterByLabel?.(null);
      }
      const deletedCount = res?.deleted_count ?? ids.length;
      setSelectedIds(new Set());
      if (labels.length - ids.length <= 0) {
        setSelectMode(false);
      }
      setStatusMessage(`Deleted ${deletedCount} ${deletedCount === 1 ? "label" : "labels"}.`);
      onLabelsChanged?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not delete selected labels";
      setActionError(msg);
    } finally {
      setBulkBusy(false);
    }
  };

  const resetToStarters = async (replace: boolean) => {
    setResetBusy(true);
    setActionError(null);
    setStatusMessage(null);
    try {
      const res = await api.post<LabelsResponse>("/labels/reset-defaults", { replace });
      const nextLabels = res?.labels ?? [];
      setLabels(nextLabels);
      setConfirmReset(false);
      setSelectedIds(new Set());
      setSelectMode(false);
      if (activeLabelId && !nextLabels.some((l) => l.id === activeLabelId)) {
        onFilterByLabel?.(null);
      }
      setStatusMessage(
        replace
          ? `Reset to ${nextLabels.length} starter labels.`
          : `Added ${nextLabels.length} starter labels.`
      );
      onLabelsChanged?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not load starter labels";
      setActionError(msg);
    } finally {
      setResetBusy(false);
    }
  };

  const labelAll = async () => {
    setLabelAllBusy(true);
    setLabelAllResult(null);
    setLabelAllError(null);
    try {
      const res = await api.post<{ processed: number; labeled: number; total_open: number }>(
        "/tasks/backfill-labels"
      );
      // UAT item 10: report honestly. "labeled 0" is ambiguous between
      // "already labeled" and "processed some but matched no label".
      const processed = res.processed ?? 0;
      const labeled = res.labeled ?? 0;
      const totalOpen = res.total_open ?? 0;
      if (labeled > 0) {
        const missed = processed - labeled;
        setLabelAllResult(
          `Labeled ${labeled} item${labeled === 1 ? "" : "s"}.` +
            (missed > 0 ? ` ${missed} had no matching label yet.` : "")
        );
      } else if (processed > 0) {
        setLabelAllResult(
          `No matching labels for ${processed} item${processed === 1 ? "" : "s"}. Add a few labels first.`
        );
      } else if (totalOpen > 0) {
        setLabelAllResult("Every open task already has labels.");
      } else {
        setLabelAllResult("No open tasks to label.");
      }
      await fetchLabels();
      onLabelsChanged?.();
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : "Could not apply labels";
      setLabelAllError(msg);
    } finally {
      setLabelAllBusy(false);
    }
  };

  if (loading && labels.length === 0) {
    return <p className="text-sm text-slate-500 py-4">Loading labels...</p>;
  }

  return (
    <div>
      {/* Header with wrapping toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Use labels to organize your tasks into groups.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={labelAll}
            disabled={labelAllBusy}
            className="flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            <Icon name="label" className="text-base" />
            {labelAllBusy ? "Labeling..." : "Label all"}
          </button>
          {labels.length > 0 && (
            <button
              type="button"
              onClick={toggleSelectMode}
              className={`flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-lg border transition-colors ${
                selectMode
                  ? "bg-blue-50 dark:bg-blue-950/50 border-blue-300 dark:border-blue-700 text-blue-700 dark:text-blue-300"
                  : "bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300"
              }`}
            >
              <Icon name="checklist" className="text-base" />
              {selectMode ? "Done" : "Select multiple"}
            </button>
          )}
          <button
            type="button"
            onClick={toggleCreateForm}
            className="flex items-center gap-1.5 text-sm px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-medium transition-colors"
          >
            <Icon name="add" className="text-base" />
            New label
          </button>
        </div>
      </div>

      {labelAllResult !== null && (
        <p className="text-xs text-slate-500 dark:text-slate-400 mb-3">{labelAllResult}</p>
      )}
      {labelAllError && (
        <p className="text-xs text-red-600 dark:text-red-400 mb-3">{labelAllError}</p>
      )}
      {statusMessage && (
        <p className="text-xs text-slate-600 dark:text-slate-300 mb-3">{statusMessage}</p>
      )}
      {actionError && (
        <p className="text-xs text-red-600 dark:text-red-400 mb-3">{actionError}</p>
      )}

      {/* Create form */}
      {showCreate && (
        <div className="bg-white dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-xl px-5 py-4 mb-4">
          <div className="flex items-center gap-3 mb-3">
            <input
              type="text"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              onKeyDown={handleCreateKeyDown}
              placeholder="Label name"
              className="flex-1 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-lg px-3 py-2 text-sm text-slate-800 dark:text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500"
              autoFocus
            />
            <button
              type="button"
              onClick={createLabel}
              disabled={!newName.trim()}
              className="px-4 py-2 text-sm rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-medium disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              Create
            </button>
            <button
              type="button"
              onClick={() => {
                setShowCreate(false);
                setNewName("");
                setError(null);
              }}
              aria-label="Close create label form"
              className="p-2 text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
            >
              <Icon name="close" className="text-base" />
            </button>
          </div>

          {/* Color picker */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-slate-500 mr-1">Color:</span>
            {colors.map((color) => (
              <button
                type="button"
                key={color}
                onClick={() => setNewColor(color)}
                className={`w-6 h-6 rounded-full transition-all ${
                  effectiveNewColor === color
                    ? "ring-2 ring-slate-900 dark:ring-white ring-offset-2 ring-offset-white dark:ring-offset-slate-900 scale-110"
                    : "hover:scale-110"
                }`}
                style={{ backgroundColor: color }}
                title={color}
                aria-label={`Color ${color}`}
              />
            ))}
          </div>

          {/* Preview */}
          {newName.trim() && (
            <div className="mt-3 flex items-center gap-2">
              <span className="text-xs text-slate-500">Preview:</span>
              <span
                className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium"
                style={{
                  backgroundColor: effectiveNewColor + "20",
                  color: effectiveNewColor,
                  border: `1px solid ${effectiveNewColor}40`,
                }}
              >
                {newName.trim()}
              </span>
            </div>
          )}

          {error && (
            <p className="mt-2 text-xs text-red-600 dark:text-red-400">{error}</p>
          )}
        </div>
      )}

      {/* Bulk selection & cleanup toolbar */}
      {selectMode && labels.length > 0 && (
        <div
          data-testid="labels-bulk-bar"
          className="bg-slate-50 dark:bg-slate-800/70 border border-slate-200 dark:border-slate-700 rounded-xl px-4 py-2.5 mb-3 space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-slate-700 dark:text-slate-300">
                {selectedIds.size} selected
              </span>
              <button
                type="button"
                onClick={selectUnused}
                className="text-xs px-2.5 py-1 rounded-md bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                Select unused
              </button>
              {selectedIds.size > 0 && (
                <button
                  type="button"
                  onClick={() => setSelectedIds(new Set())}
                  className="text-xs text-slate-500 hover:text-slate-800 dark:hover:text-slate-200"
                >
                  Clear selection
                </button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={bulkDeleteSelected}
                disabled={selectedIds.size === 0 || bulkBusy}
                className="text-xs px-3 py-1.5 rounded-lg bg-red-600 hover:bg-red-500 text-white font-medium disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
              >
                {bulkBusy ? "Deleting..." : `Delete selected (${selectedIds.size})`}
              </button>
              <button
                type="button"
                onClick={() => setConfirmReset((v) => !v)}
                disabled={resetBusy}
                className="text-xs px-3 py-1.5 rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40 transition-colors"
              >
                Reset to 6 starters
              </button>
            </div>
          </div>

          {confirmReset && (
            <div
              data-testid="reset-starters-confirm"
              className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-200 dark:border-slate-700"
            >
              <span className="text-xs text-slate-600 dark:text-slate-300">
                Replace all current labels with the 6 starter labels?
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setConfirmReset(false)}
                  className="text-xs px-2.5 py-1 rounded-md text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => resetToStarters(true)}
                  disabled={resetBusy}
                  className="text-xs px-3 py-1 rounded-md bg-blue-600 hover:bg-blue-500 text-white font-medium disabled:opacity-50"
                >
                  {resetBusy ? "Resetting..." : "Confirm reset"}
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Search bar when more than 8 labels */}
      {showSearch && (
        <div className="relative mb-3">
          <Icon
            name="search"
            className="text-base text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
          />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search labels..."
            data-testid="labels-search-input"
            className="w-full bg-white dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-lg pl-9 pr-3 py-2 text-sm text-slate-800 dark:text-slate-200 placeholder-slate-500 focus:outline-none focus:border-blue-500"
          />
        </div>
      )}

      {/* Labels list or empty state */}
      {labels.length === 0 && !showCreate ? (
        <div className="text-center py-12 bg-white dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl">
          <Icon name="label" className="text-4xl text-slate-500 mb-3" />
          <p className="text-slate-700 dark:text-slate-300 text-sm font-medium">No labels yet.</p>
          <p className="text-slate-500 text-xs mt-1 mb-4">
            Create labels to organize your tasks into groups.
          </p>
          <button
            type="button"
            onClick={() => resetToStarters(false)}
            disabled={resetBusy}
            className="inline-flex items-center gap-1.5 text-sm px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-medium disabled:opacity-50 transition-colors"
          >
            <Icon name="auto_awesome" className="text-base" />
            {resetBusy ? "Adding..." : "Add 6 starter labels"}
          </button>
        </div>
      ) : visibleLabels.length === 0 && showSearch ? (
        <div className="text-center py-8 bg-white dark:bg-slate-900/40 border border-slate-200 dark:border-slate-800 rounded-xl">
          <p className="text-sm text-slate-500 dark:text-slate-400">
            No labels match &quot;{searchQuery.trim()}&quot;.
          </p>
        </div>
      ) : (
        <div className="bg-white dark:bg-slate-900/60 border border-slate-200 dark:border-slate-800 rounded-xl divide-y divide-slate-200/80 dark:divide-slate-800/80">
          {visibleLabels.map((label) => {
            const isEditing = editingLabelId === label.id;
            const isMerging = mergingLabelId === label.id;
            const isActive = activeLabelId === label.id;
            const isSelected = selectedIds.has(label.id);
            const mergeCandidates = sortedLabels.filter((l) => l.id !== label.id);

            if (isEditing) {
              return (
                <div
                  key={label.id}
                  data-testid={`label-row-${label.id}`}
                  className="px-4 py-3 space-y-3 bg-slate-50/70 dark:bg-slate-800/40"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") saveEdit(label);
                        if (e.key === "Escape") setEditingLabelId(null);
                      }}
                      aria-label="Edit label name"
                      data-testid={`edit-label-input-${label.id}`}
                      className="flex-1 min-w-[160px] bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-sm text-slate-900 dark:text-slate-100 focus:outline-none focus:border-blue-500"
                      autoFocus
                    />
                    <button
                      type="button"
                      onClick={() => saveEdit(label)}
                      disabled={!editName.trim() || editBusy}
                      className="px-3 py-1.5 text-xs font-medium rounded-lg bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40 transition-colors"
                    >
                      {editBusy ? "Saving..." : "Save"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setEditingLabelId(null)}
                      className="px-2.5 py-1.5 text-xs rounded-lg text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white transition-colors"
                    >
                      Cancel
                    </button>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-slate-500">Color:</span>
                    {colors.map((color) => (
                      <button
                        type="button"
                        key={color}
                        onClick={() => setEditColor(color)}
                        className={`w-5 h-5 rounded-full transition-all ${
                          editColor === color
                            ? "ring-2 ring-slate-900 dark:ring-white ring-offset-2 ring-offset-white dark:ring-offset-slate-900 scale-110"
                            : "hover:scale-110"
                        }`}
                        style={{ backgroundColor: color }}
                        title={color}
                      />
                    ))}
                  </div>
                  {editError && (
                    <p className="text-xs text-red-600 dark:text-red-400">{editError}</p>
                  )}
                </div>
              );
            }

            return (
              <div
                key={label.id}
                data-testid={`label-row-${label.id}`}
                className={`px-4 py-3 transition-colors ${
                  isActive
                    ? "bg-blue-50/70 dark:bg-blue-950/30"
                    : "hover:bg-slate-50/80 dark:hover:bg-slate-800/40"
                }`}
              >
                <div className="flex items-center justify-between gap-3">
                  {/* Clickable main area */}
                  <div
                    className="flex items-center gap-3 min-w-0 flex-1 cursor-pointer"
                    onClick={() => {
                      if (selectMode) {
                        toggleSelected(label.id);
                        return;
                      }
                      onFilterByLabel?.(isActive ? null : label.id);
                    }}
                  >
                    {selectMode && (
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={() => toggleSelected(label.id)}
                        onClick={(e) => e.stopPropagation()}
                        aria-label={`Select ${label.name}`}
                        className="w-4 h-4 rounded border-slate-300 dark:border-slate-600 text-blue-600 focus:ring-blue-500 flex-shrink-0"
                      />
                    )}
                    <span
                      className="w-3 h-3 rounded-full flex-shrink-0"
                      style={{ backgroundColor: label.color }}
                    />
                    <span className="text-sm font-medium text-slate-900 dark:text-slate-100 truncate">
                      {label.name}
                    </span>
                    <span
                      data-testid={`label-count-${label.id}`}
                      className={`text-xs px-2 py-0.5 rounded-full flex-shrink-0 ${
                        label.task_count === 0
                          ? "text-slate-500 dark:text-slate-400 bg-slate-100 dark:bg-slate-800/80"
                          : "text-slate-600 dark:text-slate-300 bg-slate-100 dark:bg-slate-800"
                      }`}
                    >
                      {formatTaskCount(label)}
                    </span>
                  </div>

                  {/* Always-reachable row actions */}
                  {!selectMode && (
                    <div
                      className="flex items-center gap-1 flex-shrink-0"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        onClick={() => startEdit(label)}
                        className="p-1.5 rounded-md text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                        title="Edit label"
                        aria-label={`Edit ${label.name}`}
                      >
                        <Icon name="edit" className="text-base" />
                      </button>

                      {labels.length > 1 && (
                        <button
                          type="button"
                          onClick={() => (isMerging ? setMergingLabelId(null) : startMerge(label))}
                          className={`p-1.5 rounded-md transition-colors ${
                            isMerging
                              ? "text-blue-600 dark:text-blue-400 bg-blue-50 dark:bg-blue-950/40"
                              : "text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-slate-800"
                          }`}
                          title="Merge into another label"
                          aria-label={`Merge ${label.name}`}
                        >
                          <Icon name="merge_type" className="text-base" />
                        </button>
                      )}

                      {TEAM_MODE_VISIBLE && instanceMode === "team" && (
                        <div className="relative">
                          <button
                            type="button"
                            onClick={() =>
                              setSharingLabelId(sharingLabelId === label.id ? null : label.id)
                            }
                            className="p-1.5 rounded-md text-slate-500 hover:text-blue-600 dark:text-slate-400 dark:hover:text-blue-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                            title="Share this label view"
                            aria-label={`Share ${label.name}`}
                          >
                            <Icon name="share" className="text-base" />
                          </button>
                          {sharingLabelId === label.id && (
                            <SharePopover
                              shareType="label_view"
                              contentIds={[label.id]}
                              title={`Label: ${label.name}`}
                              onClose={() => setSharingLabelId(null)}
                            />
                          )}
                        </div>
                      )}

                      <button
                        type="button"
                        onClick={() => deleteLabel(label)}
                        className="p-1.5 rounded-md text-slate-500 hover:text-red-600 dark:text-slate-400 dark:hover:text-red-400 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
                        title="Delete label"
                        aria-label={`Delete ${label.name}`}
                      >
                        <Icon name="delete_outline" className="text-base" />
                      </button>
                    </div>
                  )}
                </div>

                {/* Inline merge selector */}
                {isMerging && mergeCandidates.length > 0 && (
                  <div
                    data-testid={`merge-panel-${label.id}`}
                    className="mt-3 pt-3 border-t border-slate-200/80 dark:border-slate-800/80 flex flex-wrap items-center gap-2"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <span className="text-xs text-slate-600 dark:text-slate-400">
                      Merge &quot;{label.name}&quot; into:
                    </span>
                    <select
                      value={mergeTargetId}
                      onChange={(e) => setMergeTargetId(e.target.value)}
                      aria-label="Merge target label"
                      data-testid={`merge-target-select-${label.id}`}
                      className="bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs text-slate-800 dark:text-slate-200 focus:outline-none focus:border-blue-500"
                    >
                      {mergeCandidates.map((cand) => (
                        <option key={cand.id} value={cand.id}>
                          {cand.name}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => confirmMerge(label)}
                      disabled={mergeBusy || !mergeTargetId}
                      data-testid={`confirm-merge-${label.id}`}
                      className="px-3 py-1 text-xs font-medium rounded-lg bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40 transition-colors"
                    >
                      {mergeBusy ? "Merging..." : "Merge"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setMergingLabelId(null)}
                      className="px-2 py-1 text-xs text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white"
                    >
                      Cancel
                    </button>
                    {mergeError && (
                      <p className="w-full text-xs text-red-600 dark:text-red-400">{mergeError}</p>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
