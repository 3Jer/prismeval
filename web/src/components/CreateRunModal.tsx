import { X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { createRun, errorMessage, listDatasets, parseConfig } from "../lib/api";
import { runnerTypes, type DatasetResponse, type EvalRunResponse, type RunnerType } from "../types/api";

const intMax = 2 ** 31 - 1;

export function CreateRunModal({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (run: EvalRunResponse) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const submission = useRef<AbortController>();
  const [datasets, setDatasets] = useState<DatasetResponse[]>();
  const [datasetError, setDatasetError] = useState("");
  const [configText, setConfigText] = useState("");
  const [submitError, setSubmitError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const config = parseConfig(configText);
  const hasCases = datasets?.some((dataset) => dataset.case_count > 0);

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    const controller = new AbortController();
    void listDatasets(controller.signal).then(
      (result) => { if (!controller.signal.aborted) setDatasets(result.items); },
      (error: unknown) => { if (!controller.signal.aborted) setDatasetError(errorMessage(error)); },
    );
    return () => {
      element?.close();
      controller.abort();
      submission.current?.abort();
    };
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting || config.error) return;
    setSubmitError("");
    const form = new FormData(event.currentTarget);
    const name = String(form.get("name") ?? "").trim();
    const agent_name = String(form.get("agent_name") ?? "").trim();
    const agent_version = String(form.get("agent_version") ?? "").trim();
    if (!name || !agent_name || !agent_version) {
      setSubmitError("Enter a run name, agent name, and agent version.");
      return;
    }

    const controller = new AbortController();
    submission.current = controller;
    setSubmitting(true);
    try {
      const run = await createRun({
        name,
        dataset_id: String(form.get("dataset_id")),
        runner_type: form.get("runner_type") as RunnerType,
        agent_name,
        agent_version,
        k: Number(form.get("k")),
        max_attempts: Number(form.get("max_attempts")),
        timeout_seconds: Number(form.get("timeout_seconds")),
        agent_config: config.value,
      }, controller.signal);
      if (!controller.signal.aborted) onCreated(run);
    } catch (error) {
      if (!controller.signal.aborted) setSubmitError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setSubmitting(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="create-run-title"
      onCancel={(event) => { event.preventDefault(); if (!submitting) onClose(); }}
      className="panel max-h-[90dvh] w-[min(36rem,calc(100%-2rem))] p-0 text-ink shadow-xl backdrop:bg-ink/50"
    >
      <header className="panel-heading">
        <h2 id="create-run-title">New Eval Run</h2>
        <button type="button" className="button px-2.5" aria-label="Close" onClick={onClose} disabled={submitting}>
          <X size={16} aria-hidden />
        </button>
      </header>
      <form onSubmit={(event) => void submit(event)} className="grid gap-4 p-5">
        <label className="label">Run name
          <input className="input" name="name" placeholder="e.g. Agent v2 regression" required maxLength={256} />
        </label>
        <label className="label">Dataset
          <select className="input" name="dataset_id" required defaultValue="" disabled={!hasCases}>
            <option value="" disabled>Select a dataset</option>
            {datasets?.map((dataset) => (
              <option key={dataset.id} value={dataset.id} disabled={!dataset.case_count}>
                {dataset.name}@{dataset.version} · {dataset.case_count} cases
              </option>
            ))}
          </select>
        </label>
        {datasetError && <p className="notice notice-error" role="alert">{datasetError}</p>}
        {!datasets && !datasetError && <p className="muted text-xs" role="status">Loading datasets…</p>}
        {datasets && !hasCases && (
          <p className="notice">No datasets with cases are available. Add a dataset with cases through the API and reopen this form.</p>
        )}
        <label className="label">Runner
          <select className="input" name="runner_type" defaultValue="harbor">
            {runnerTypes.map((runner) => <option key={runner}>{runner}</option>)}
          </select>
        </label>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="label">Agent name
            <input className="input" name="agent_name" required maxLength={128} placeholder="e.g. TreeJCode" />
          </label>
          <label className="label">Agent version
            <input className="input" name="agent_version" required maxLength={64} placeholder="e.g. v2" />
          </label>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <label className="label">Samples (k)
            <input className="input" type="number" name="k" min={1} max={intMax} defaultValue={1} required />
          </label>
          <label className="label">Max attempts
            <input className="input" type="number" name="max_attempts" min={1} max={intMax} defaultValue={3} required />
          </label>
          <label className="label">Timeout (s)
            <input className="input" type="number" name="timeout_seconds" min={1} max={intMax} defaultValue={300} required />
          </label>
        </div>
        <label className="label">Agent config (optional JSON)
          <textarea
            className="input font-mono"
            value={configText}
            onChange={(event) => setConfigText(event.target.value)}
            aria-invalid={Boolean(config.error)}
            aria-describedby={config.error ? "agent-config-error" : undefined}
            placeholder="{}"
            rows={3}
          />
        </label>
        {config.error && <p id="agent-config-error" className="text-sm text-red-700" role="alert">{config.error}</p>}
        {submitError && <p className="notice notice-error" role="alert">{submitError}</p>}
        <footer className="flex justify-end gap-2">
          <button className="button" type="button" onClick={onClose} disabled={submitting}>Close</button>
          <button className="button button-primary" disabled={!hasCases || Boolean(config.error) || submitting}>
            {submitting ? "Creating…" : "Create Run"}
          </button>
        </footer>
      </form>
    </dialog>
  );
}
