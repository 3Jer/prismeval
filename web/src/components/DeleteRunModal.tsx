import { Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { deleteRun, errorMessage } from "../lib/api";
import type { EvalRunDeleteResponse } from "../types/api";

export function DeleteRunModal({
  runId,
  runName,
  totalTrials,
  onClose,
  onDeleted,
}: {
  runId: string;
  runName: string;
  totalTrials?: number;
  onClose: () => void;
  onDeleted: (result: EvalRunDeleteResponse) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController>();
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => {
      element?.close();
      request.current?.abort();
    };
  }, []);

  async function confirmDelete() {
    if (deleting) return;
    const controller = new AbortController();
    request.current = controller;
    setDeleting(true);
    setDeleteError("");
    try {
      const result = await deleteRun(runId, controller.signal);
      if (!controller.signal.aborted) onDeleted(result);
    } catch (error) {
      if (!controller.signal.aborted) setDeleteError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setDeleting(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="delete-run-title"
      onCancel={(event) => {
        event.preventDefault();
        if (!deleting) onClose();
      }}
      className="panel max-h-[90dvh] w-[min(32rem,calc(100%-2rem))] p-0 text-ink shadow-xl backdrop:bg-ink/50"
    >
      <header className="panel-heading">
        <h2 id="delete-run-title">Delete Eval Run</h2>
        <button
          type="button"
          className="button px-2.5"
          aria-label="Close"
          onClick={onClose}
          disabled={deleting}
        >
          <X size={16} aria-hidden />
        </button>
      </header>
      <div className="grid gap-4 p-5">
        <p className="text-sm">
          Permanently delete <strong className="break-words">{runName}</strong>?
        </p>
        <dl className="grid gap-1.5 rounded border border-stone-200 bg-stone-50 px-3.5 py-3 text-xs">
          <div className="flex justify-between gap-2">
            <dt className="muted">Run ID</dt>
            <dd className="metric break-all">{runId}</dd>
          </div>
          {totalTrials !== undefined && (
            <div className="flex justify-between gap-2">
              <dt className="muted">Trials</dt>
              <dd className="metric">{totalTrials}</dd>
            </div>
          )}
        </dl>
        <p className="muted text-xs">
          This removes all associated trials, trace spans, grade results, and stored cold artifacts
          from disk. This action cannot be undone.
        </p>
        {deleteError && <p className="notice notice-error" role="alert">{deleteError}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="button" onClick={onClose} disabled={deleting}>
            Cancel
          </button>
          <button
            type="button"
            className="button button-danger"
            onClick={() => void confirmDelete()}
            disabled={deleting}
          >
            <Trash2 size={15} aria-hidden /> {deleting ? "Deleting…" : "Delete permanently"}
          </button>
        </div>
      </div>
    </dialog>
  );
}
