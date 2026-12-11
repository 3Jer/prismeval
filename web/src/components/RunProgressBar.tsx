import { trialStatuses, type TrialStatus } from "../types/api";
import { StatusBadge } from "./StatusBadge";

const colors: Record<TrialStatus, string> = {
  pending: "bg-stone-300",
  running: "bg-blue-500",
  grading: "bg-violet-500",
  succeeded: "bg-emerald-500",
  failed: "bg-red-500",
  timeout: "bg-amber-500",
  cancelled: "bg-stone-500",
};

export function RunProgressBar({ counts, total }: { counts: Record<string, number>; total: number }) {
  const terminal = (counts.succeeded ?? 0) + (counts.failed ?? 0)
    + (counts.timeout ?? 0) + (counts.cancelled ?? 0);
  const complete = Math.min(total, terminal);

  return (
    <div className="grid gap-3">
      <div className="flex justify-between gap-3">
        <h3>Trial progress</h3>
        <span className="metric muted text-xs">{complete} / {total} finished</span>
      </div>
      <div
        className="flex h-3 overflow-hidden rounded-full bg-stone-100"
        role="progressbar"
        aria-label="Finished trials"
        aria-valuemin={0}
        aria-valuemax={total || 1}
        aria-valuenow={complete}
        aria-valuetext={`${complete} of ${total} trials finished`}
      >
        {total > 0 && trialStatuses.map((status) => (
          <div
            key={status}
            className={`shrink-0 transition-[width] motion-reduce:transition-none ${colors[status]}`}
            style={{ width: `${((counts[status] ?? 0) / total) * 100}%` }}
          />
        ))}
      </div>
      <ul className="flex flex-wrap gap-x-4 gap-y-2">
        {trialStatuses.map((status) => (
          <li className="flex items-center gap-1.5" key={status}>
            <span className={`size-2 shrink-0 rounded-full ${colors[status]}`} aria-hidden />
            <StatusBadge status={status} />
            <span className="metric text-xs">{counts[status] ?? 0}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
