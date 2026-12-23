import { ArrowRight, Download, GitCompareArrows, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { CreateRunModal } from "../components/CreateRunModal";
import { DeleteRunModal } from "../components/DeleteRunModal";
import { RunProgressBar } from "../components/RunProgressBar";
import { StatusBadge } from "../components/StatusBadge";
import { useRunEvents } from "../hooks/useRunEvents";
import { cancelRun, downloadRunExport, errorMessage, getRunSummary, listRuns } from "../lib/api";
import { formatCostUsd, formatDurationMs, formatPercent } from "../lib/format";
import {
  gradeDimensions,
  runStatuses,
  type EvalRunDeleteResponse,
  type EvalRunResponse,
  type EvalRunStatus,
  type ExportFormat,
  type PassMode,
  type RunEvent,
  type RunSummary,
} from "../types/api";

const isActive = (status: EvalRunStatus | undefined) => status === "pending" || status === "running";
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function RunsConsolePage() {
  const { runId } = useParams();
  const navigate = useNavigate();
  const [runs, setRuns] = useState<EvalRunResponse[]>();
  const [listError, setListError] = useState("");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<EvalRunStatus | "all">("all");
  const [mode, setMode] = useState<PassMode>("overall");
  const [pair, setPair] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);
  const [deleteNotice, setDeleteNotice] = useState("");
  const observedStatuses = useRef(new Map<string, EvalRunStatus>());

  useEffect(() => {
    const controller = new AbortController();
    void listRuns(controller.signal).then(
      (items) => {
        if (controller.signal.aborted) return;
        setRuns((current) => {
          const localIds = new Set(current?.map((run) => run.id));
          const fetched = items.filter((run) => !localIds.has(run.id)).map((run) => ({
            ...run,
            status: observedStatuses.current.get(run.id) ?? run.status,
          }));
          return [...(current ?? []), ...fetched];
        });
      },
      (error: unknown) => { if (!controller.signal.aborted) setListError(errorMessage(error)); },
    );
    return () => controller.abort();
  }, []);

  const updateStatus = useCallback((id: string, next: EvalRunStatus) => {
    observedStatuses.current.set(id, next);
    setRuns((current) => current?.map((run) => run.id === id && run.status !== next
      ? { ...run, status: next } : run));
  }, []);

  const handleDeleted = useCallback((result: EvalRunDeleteResponse) => {
    observedStatuses.current.delete(result.run_id);
    setPair((current) => current.filter((id) => id !== result.run_id));
    setDeleteNotice(
      `Deleted "${result.run_name}" (${result.deleted_trials} trials, ${result.deleted_artifact_files} artifact files removed).`,
    );
    const nextId = runs?.find((run) => run.id !== result.run_id)?.id;
    setRuns((current) => (current ?? []).filter((run) => run.id !== result.run_id));
    navigate(nextId ? `/runs/${nextId}` : "/runs", { replace: true });
  }, [navigate, runs]);

  const selected = runId ?? runs?.[0]?.id;
  const searchText = search.trim().toLocaleLowerCase();
  const filtered = runs?.filter((run) =>
    (status === "all" || run.status === status)
    && [run.name, run.agent_name, run.agent_version].some((value) => value.toLocaleLowerCase().includes(searchText)),
  );
  const compareQuery = new URLSearchParams({ baseline: pair[0] ?? "", candidate: pair[1] ?? "", pass_mode: mode });

  return (
    <div className="grid gap-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1>Runs Console</h1>
          <p className="muted mt-2">Launch evaluations and inspect trial results as they arrive.</p>
        </div>
        <button className="button button-primary" onClick={() => setCreating(true)}>
          <Plus size={17} aria-hidden /> New Eval Run
        </button>
      </header>
      {deleteNotice && (
        <div className="notice flex items-center justify-between gap-3" role="status">
          <span>{deleteNotice}</span>
          <button type="button" className="button px-2 py-1 text-xs" onClick={() => setDeleteNotice("")}>
            Dismiss
          </button>
        </div>
      )}
      <div className="grid items-start gap-5 lg:grid-cols-[300px_minmax(0,1fr)] xl:grid-cols-[326px_minmax(0,1fr)]">
        <aside className="panel overflow-hidden" aria-label="Run list">
          <div className="grid gap-3 border-b border-stone-200 px-4 py-4">
            <div className="flex items-center justify-between gap-2">
              <h2>Recent runs</h2>
              {runs && <span className="metric muted text-xs">{runs.length} runs</span>}
            </div>
            <label className="relative">
              <span className="sr-only">Search runs by name or agent</span>
              <Search size={16} aria-hidden className="pointer-events-none absolute left-3 top-3 text-stone-500" />
              <input className="input pl-9" type="search" placeholder="Search by name or agent" value={search}
                onChange={(event) => setSearch(event.target.value)} />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label className="label text-xs">Status
                <select className="input capitalize" value={status}
                  onChange={(event) => setStatus(event.target.value as EvalRunStatus | "all")}>
                  <option value="all">All statuses</option>
                  {runStatuses.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </label>
              <label className="label text-xs">Pass mode
                <select className="input capitalize" value={mode} onChange={(event) => setMode(event.target.value as PassMode)}>
                  <option value="overall">Overall</option>
                  <option value="outcome">Outcome</option>
                </select>
              </label>
            </div>
          </div>
          {listError && <p className="notice notice-error m-4" role="alert">{listError}</p>}
          {!runs && !listError && <p className="muted px-4 py-5" role="status">Loading runs…</p>}
          {runs && !runs.length && <p className="muted px-4 py-5">Create your first evaluation to see it here.</p>}
          {runs && runs.length > 0 && !filtered?.length && <p className="muted px-4 py-5">No runs match the current filters.</p>}
          <ul className="max-h-[22rem] divide-y divide-stone-100 overflow-y-auto lg:max-h-[32rem]">
            {filtered?.map((run) => (
              <li key={run.id} className={`flex items-start gap-2 border-l-2 pl-3 pr-2 ${
                selected === run.id ? "border-accent bg-emerald-50/80" : "border-transparent hover:bg-stone-50"
              }`}>
                <input
                  className="mt-[1.04rem] shrink-0 disabled:opacity-30"
                  type="checkbox"
                  aria-label={`Select ${run.name} for comparison`}
                  title={pair[0] === run.id ? "Baseline" : pair[1] === run.id ? "Candidate" : "Select for comparison"}
                  checked={pair.includes(run.id)}
                  disabled={pair.length === 2 && !pair.includes(run.id)}
                  onChange={(event) => {
                    const checked = event.target.checked;
                    setPair((current) => checked ? [...current, run.id] : current.filter((id) => id !== run.id));
                  }}
                />
                <Link className="min-w-0 flex-1 rounded py-3 pl-1 pr-2" to={`/runs/${run.id}`}
                  aria-current={selected === run.id ? "page" : undefined}>
                  <span className="flex flex-wrap items-start justify-between gap-1">
                    <span className="font-medium [overflow-wrap:anywhere]">{run.name}</span>
                    <StatusBadge status={run.status} />
                  </span>
                  <span className="muted mt-1 block break-all text-xs">{run.agent_name}@{run.agent_version}</span>
                  <time className="metric muted mt-1 block text-[11px]" dateTime={run.created_at}>
                    {dateTime.format(new Date(run.created_at))}
                  </time>
                </Link>
              </li>
            ))}
          </ul>
          <div className="grid gap-2 border-t border-stone-200 bg-stone-50/60 p-4">
            <p className="muted text-xs">
              {pair.length < 2 ? "Select two runs in baseline, then candidate order." : "Baseline and candidate selected."}
            </p>
            {pair.length === 2 ? (
              <Link className="button w-full" to={`/compare?${compareQuery}`}>
                <GitCompareArrows size={16} aria-hidden /> Compare selected runs
              </Link>
            ) : (
              <button className="button w-full" disabled>
                <GitCompareArrows size={16} aria-hidden /> Compare selected runs
              </button>
            )}
          </div>
        </aside>
        {selected ? (
          <RunDetails key={selected} id={selected} mode={mode}
            listedRun={runs?.find((run) => run.id === selected)}
            onStatus={updateStatus} onDeleted={handleDeleted} />
        ) : (
          <div className="panel px-6 py-12 text-center">
            <h2>{runs?.length === 0 ? "No evaluations yet" : "Run details"}</h2>
            <p className="muted mt-2">
              {runs?.length === 0 ? "Start an evaluation to see progress, scores, and traces."
                : listError ? "Run details are unavailable until the run list loads." : "Waiting for the most recent run…"}
            </p>
          </div>
        )}
      </div>
      {creating && <CreateRunModal onClose={() => setCreating(false)} onCreated={(run) => {
        setRuns((current) => [run, ...(current ?? []).filter((item) => item.id !== run.id)]);
        setSearch("");
        setStatus("all");
        setCreating(false);
        navigate(`/runs/${run.id}`);
      }} />}
    </div>
  );
}

function RunDetails({
  id, mode, listedRun, onStatus, onDeleted,
}: {
  id: string;
  mode: PassMode;
  listedRun?: EvalRunResponse;
  onStatus: (id: string, status: EvalRunStatus) => void;
  onDeleted: (result: EvalRunDeleteResponse) => void;
}) {
  const [summary, setSummary] = useState<RunSummary>();
  const [summaryError, setSummaryError] = useState("");
  const [refreshing, setRefreshing] = useState(true);
  const [progress, setProgress] = useState<RunEvent>();
  const [cancelled, setCancelled] = useState(false);
  const [cancelError, setCancelError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [exportFormat, setExportFormat] = useState<ExportFormat>("json");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const cancelRequest = useRef<AbortController>();
  const exportRequest = useRef<AbortController>();
  const refreshTimer = useRef<ReturnType<typeof setTimeout>>();
  const loadSummary = useRef<() => void>(() => {});

  const refresh = useCallback(() => {
    clearTimeout(refreshTimer.current);
    refreshTimer.current = undefined;
    loadSummary.current();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let inFlight = false;
    let refreshAgain = false;
    async function load() {
      if (inFlight) {
        refreshAgain = true;
        return;
      }
      inFlight = true;
      setRefreshing(true);
      setSummaryError("");
      try {
        const data = await getRunSummary(id, mode, controller.signal);
        if (controller.signal.aborted) return;
        setSummary(data);
        onStatus(data.run_id, data.status);
      } catch (error) {
        if (!controller.signal.aborted) setSummaryError(errorMessage(error));
      } finally {
        inFlight = false;
        if (!controller.signal.aborted) {
          if (refreshAgain) {
            refreshAgain = false;
            void load();
          } else {
            setRefreshing(false);
          }
        }
      }
    }
    loadSummary.current = () => void load();
    loadSummary.current();
    return () => controller.abort();
  }, [id, mode, onStatus]);

  useEffect(() => () => {
    clearTimeout(refreshTimer.current);
    cancelRequest.current?.abort();
    exportRequest.current?.abort();
  }, []);

  const knownStatus = cancelled ? "cancelled" : summary?.status ?? listedRun?.status;
  const receive = (event: RunEvent) => {
    setProgress(event);
    if (isActive(event.run_status) || event.event_type === "done") {
      onStatus(event.run_id, event.run_status);
    }
    if (event.event_type === "done") {
      refresh();
    } else if (refreshTimer.current === undefined) {
      // A burst of worker updates shares one summary request.
      refreshTimer.current = setTimeout(refresh, 400);
    }
  };
  const connection = useRunEvents(id, isActive(knownStatus), receive);
  const showProgress = progress && isActive(knownStatus);
  const status = showProgress ? progress.run_status : knownStatus;
  const activeSummary = summary?.pass_mode === mode ? summary : undefined;
  const name = summary?.run_name ?? listedRun?.name;

  async function cancel() {
    const controller = new AbortController();
    cancelRequest.current = controller;
    setCancelling(true);
    setCancelError("");
    try {
      const result = await cancelRun(id, controller.signal);
      if (controller.signal.aborted) return;
      setCancelled(result.run.status === "cancelled");
      onStatus(id, result.run.status);
      refresh();
    } catch (error) {
      if (!controller.signal.aborted) {
        setCancelError(errorMessage(error));
        refresh();
      }
    } finally {
      if (!controller.signal.aborted) setCancelling(false);
    }
  }

  async function triggerExport() {
    if (exporting) return;
    const controller = new AbortController();
    exportRequest.current = controller;
    setExporting(true);
    setExportError("");
    try {
      const { filename, blob } = await downloadRunExport(id, exportFormat, mode, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      if (!controller.signal.aborted) setExportError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setExporting(false);
    }
  }

  return (
    <section className="grid min-w-0 gap-5" aria-label="Run details">
      <div className="panel grid gap-4 p-5">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="break-words text-2xl">{name ?? "Run details"}</h2>
              {status && <StatusBadge status={status} />}
            </div>
            {summary ? (
              <p className="muted mt-1 break-words">{summary.agent_name}@{summary.agent_version} · {summary.dataset_name}@{summary.dataset_version} · {summary.runner_type}</p>
            ) : listedRun && <p className="muted mt-1 break-words">{listedRun.agent_name}@{listedRun.agent_version} · {listedRun.runner_type}</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button className="button" onClick={refresh} disabled={refreshing}>
              <RefreshCw size={15} aria-hidden /> {refreshing ? "Refreshing…" : "Refresh summary"}
            </button>
            <div className="flex items-center gap-1.5">
              <label className="sr-only" htmlFor={`export-format-${id}`}>Export format</label>
              <select
                id={`export-format-${id}`}
                className="input w-auto py-1.5 text-xs"
                value={exportFormat}
                onChange={(event) => setExportFormat(event.target.value as ExportFormat)}
                disabled={exporting}
              >
                <option value="json">JSON report</option>
                <option value="csv">CSV table</option>
                <option value="archive">Archive (.tar.gz)</option>
              </select>
              <button className="button" onClick={() => void triggerExport()} disabled={exporting}>
                <Download size={15} aria-hidden /> {exporting ? "Exporting…" : "Export"}
              </button>
            </div>
            {isActive(status) ? (
              <button className="button button-danger" onClick={() => void cancel()} disabled={cancelling}>
                {cancelling ? "Cancelling…" : "Cancel Run"}
              </button>
            ) : status !== undefined && (
              <button
                className="button button-danger"
                onClick={() => setConfirmingDelete(true)}
              >
                <Trash2 size={15} aria-hidden /> Delete Run
              </button>
            )}
          </div>
        </header>
        <RunProgressBar
          counts={showProgress ? progress.counts : summary?.status_counts ?? {}}
          total={showProgress ? progress.total_trials : summary?.total_trials ?? listedRun?.total_trials ?? 0}
        />
        {isActive(status) && (
          <p className="muted flex items-center gap-2 text-xs" role="status">
            {connection === "live" && <span className="size-2 rounded-full bg-emerald-500" aria-hidden />}
            {connection === "live" ? "Live updates"
              : connection === "reconnecting" ? "Reconnecting to live updates…"
                : connection === "unavailable" ? "Live updates unavailable. Refresh summary to check for changes."
                  : "Connecting to live updates…"}
          </p>
        )}
        {cancelError && <p className="notice notice-error" role="alert">{cancelError}</p>}
        {exportError && <p className="notice notice-error" role="alert">{exportError}</p>}
      </div>
      {summaryError && <p className="notice notice-error" role="alert">{summaryError}</p>}
      {!activeSummary && !summaryError && <p className="notice" role="status">Loading run summary…</p>}
      {activeSummary && <RunResults summary={activeSummary} />}
      {confirmingDelete && (
        <DeleteRunModal
          runId={id}
          runName={name ?? id}
          totalTrials={summary?.total_trials ?? listedRun?.total_trials}
          onClose={() => setConfirmingDelete(false)}
          onDeleted={(result) => {
            setConfirmingDelete(false);
            onDeleted(result);
          }}
        />
      )}
    </section>
  );
}

function RunResults({ summary }: { summary: RunSummary }) {
  const k = String(summary.k);
  const stats = [
    ["Pass@1", formatPercent(summary.pass_at_1)],
    [`Pass@k · k=${k}`, formatPercent(summary.pass_at_k[k])],
    [`Pass^k · k=${k}`, formatPercent(summary.pass_pow_k[k])],
    ["Outcome pass rate", formatPercent(summary.outcome_pass_rate)],
    ["Total cost", formatCostUsd(summary.total_cost_usd)],
    ["Cache hit rate", formatPercent(summary.cache_hit_rate)],
    ["Latency avg / P95", `${formatDurationMs(summary.latency.avg_ms)} / ${formatDurationMs(summary.latency.p95_ms)}`],
    ["Safety violations", String(summary.safety_violation_count)],
  ];
  const failureTags = Object.entries(summary.failure_tag_counts);
  const highestTagCount = Math.max(1, ...failureTags.map(([, count]) => count));

  return (
    <>
      <dl className="grid grid-cols-2 gap-3 xl:grid-cols-4" aria-label="Run metrics">
        {stats.map(([label, value]) => (
          <div className="panel min-w-0 p-3.5 sm:p-4" key={label}>
            <dt className="muted text-xs font-medium">{label}</dt>
            <dd className="metric mt-2 break-words text-lg font-semibold">{value}</dd>
          </div>
        ))}
      </dl>
      <div className="grid gap-4 lg:grid-cols-2">
        <section className="panel">
          <div className="panel-heading">
            <h2>Grade dimensions</h2>
            <span className="metric muted text-xs">{summary.graded_trials} graded</span>
          </div>
          <ul className="grid gap-3 px-5 py-4">
            {gradeDimensions.map((dimension) => {
              const score = summary.dimensions[dimension]?.avg_score;
              return (
                <li key={dimension} className="grid grid-cols-[5.2rem_minmax(0,1fr)_4rem] items-center gap-2 text-xs">
                  <span className="capitalize">{dimension}</span>
                  <span className="h-2 overflow-hidden rounded-full bg-stone-100" aria-hidden>
                    <span className="block h-full rounded-full bg-accent" style={{ width: `${(score ?? 0) * 100}%` }} />
                  </span>
                  <span className="metric text-right">{formatPercent(score)}</span>
                </li>
              );
            })}
          </ul>
        </section>
        <section className="panel min-w-0">
          <div className="panel-heading"><h2>Failure tags</h2></div>
          {failureTags.length ? (
            <ul className="grid gap-2 px-5 py-4">
              {failureTags.map(([tag, count]) => (
                <li className="grid grid-cols-[minmax(6rem,1.4fr)_minmax(2rem,1fr)_auto] items-center gap-3 text-xs" key={tag}>
                  <span className="break-all">{tag}</span>
                  <span className="h-2 overflow-hidden rounded-full bg-stone-100" aria-hidden>
                    <span className="block h-full rounded-full bg-amber-500" style={{ width: `${count / highestTagCount * 100}%` }} />
                  </span>
                  <span className="metric">{count}</span>
                </li>
              ))}
            </ul>
          ) : <p className="muted px-5 py-4">No failure tags recorded.</p>}
        </section>
      </div>
      <section className="panel overflow-hidden">
        <div className="panel-heading">
          <h2>Cases and trials</h2>
          <span className="metric muted text-xs">{summary.total_cases} cases · {summary.passed_trials} / {summary.total_trials} passed</span>
        </div>
        {!summary.cases.length && <p className="muted p-5">No cases are available for this evaluation.</p>}
        <ul className="divide-y divide-stone-200">
          {summary.cases.map((item) => (
            <li key={item.case_id} className="grid gap-3 px-5 py-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <h3 className="break-words">{item.case_title}</h3>
                  <p className="metric muted break-all text-xs">{item.case_external_id}</p>
                </div>
                <span className="metric text-xs">{item.passed_trials} / {item.total_trials} passed</span>
              </div>
              <ul className="flex flex-wrap gap-2">
                {item.trials.map((trial) => (
                  <li key={trial.trial_id} className="min-w-0 max-w-full">
                    <Link className="button flex-wrap justify-start text-xs" to={`/trials/${trial.trial_id}`}>
                      <span className="metric">#{trial.sample_index + 1}</span>
                      <StatusBadge status={trial.status} />
                      <StatusBadge status={trial.graded ? (trial.passed ? "pass" : "fail") : "ungraded"} />
                      {trial.primary_failure_tag && <span className="break-all text-red-800">{trial.primary_failure_tag}</span>}
                      <ArrowRight size={13} aria-hidden />
                    </Link>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
