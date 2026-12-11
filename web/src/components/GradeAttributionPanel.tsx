import { Crosshair, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { errorMessage, parseConfig, regradeTrial } from "../lib/api";
import { formatPercent } from "../lib/format";
import { gradeDimensions, type TrialGradesResponse, type TrialResponse } from "../types/api";
import { StatusBadge } from "./StatusBadge";

export function GradeAttributionPanel({
  trial,
  grades,
  onEvidence,
  onRegraded,
}: {
  trial: TrialResponse | undefined;
  grades: TrialGradesResponse | undefined;
  onEvidence: (spanId: string) => void;
  onRegraded: (grades: TrialGradesResponse) => void;
}) {
  const [source, setSource] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState<{ message: string; error?: boolean }>();
  const controller = useRef<AbortController>();
  const config = parseConfig(source);
  const eligible = trial?.status === "succeeded";

  useEffect(() => () => controller.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!trial || !eligible || submitting || config.error) return;
    const request = new AbortController();
    controller.current = request;
    setSubmitting(true);
    setFeedback(undefined);
    try {
      const result = await regradeTrial(trial.id, { grader_config: config.value }, request.signal);
      if (!request.signal.aborted) {
        onRegraded(result);
        setFeedback({ message: "Grades updated." });
      }
    } catch (error) {
      if (!request.signal.aborted) setFeedback({ message: errorMessage(error), error: true });
    } finally {
      if (!request.signal.aborted) setSubmitting(false);
    }
  }

  return (
    <section className="panel overflow-hidden">
      <div className="panel-heading">
        <h2>Grades and attribution</h2>
        {grades && <StatusBadge status={grades.overall_passed === null ? "ungraded" : grades.overall_passed ? "pass" : "fail"} />}
      </div>
      {grades && !grades.graded && <p className="muted px-5 py-4">No grades have been recorded for this trial.</p>}
      {grades?.graded && (
        <div className="grid gap-5 px-5 py-4">
          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {gradeDimensions.map((dimension) => (
              <div key={dimension} className="rounded-lg border border-stone-200 bg-stone-50 p-3">
                <dt className="muted text-xs capitalize">{dimension}</dt>
                <dd className="metric mt-1 text-lg font-semibold">{formatPercent(grades.dimension_scores[dimension])}</dd>
              </div>
            ))}
          </dl>
          <div className="grid gap-2">
            <h3>Failure attribution</h3>
            {grades.primary_failure_tag && (
              <span className="w-fit break-all rounded bg-red-100 px-2 py-1 text-xs font-medium text-red-800">
                {grades.primary_failure_tag}
              </span>
            )}
            {grades.attribution_reason && <p className="whitespace-pre-wrap break-words">{grades.attribution_reason}</p>}
            {!grades.attribution_reason && !grades.primary_failure_tag && <p className="muted">No failure attribution recorded.</p>}
            {grades.failure_tags.filter((tag) => tag !== grades.primary_failure_tag).length > 0 && (
              <p className="muted break-words text-xs">{grades.failure_tags.filter((tag) => tag !== grades.primary_failure_tag).join(" · ")}</p>
            )}
            {grades.evidence_span_ids.length > 0 && (
              <div className="grid gap-2">
                <h3 className="text-xs">Evidence spans</h3>
                <div className="flex flex-wrap gap-2">
                  {grades.evidence_span_ids.map((id) => (
                    <button className="button metric max-w-full text-xs" key={id} onClick={() => onEvidence(id)}>
                      <Crosshair size={14} className="shrink-0" aria-hidden /> <span className="break-all">{id}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
          <div className="grid gap-2">
            <h3>Grader results</h3>
            <ul className="divide-y divide-stone-200 rounded-lg border border-stone-200">
              {grades.grades.map((grade) => (
                <li key={grade.id} className="grid gap-2 px-3 py-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <strong className="break-all font-medium">{grade.grader_name}</strong>
                    <span className="muted text-xs capitalize">{grade.dimension}</span>
                    <span className="metric ml-auto text-xs">{formatPercent(grade.score)}</span>
                    <StatusBadge status={grade.passed ? "pass" : "fail"} />
                  </div>
                  {grade.failure_tag && <p className="break-words text-xs text-red-800">{grade.failure_tag}</p>}
                  {grade.reason && <p className="muted whitespace-pre-wrap break-words text-xs">{grade.reason}</p>}
                  {Object.keys(grade.details).length > 0 && (
                    <details className="muted text-xs">
                      <summary>Grader details</summary>
                      <pre className="metric mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded bg-stone-100 p-2">
                        {JSON.stringify(grade.details, null, 2)}
                      </pre>
                    </details>
                  )}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
      <form className="grid gap-3 border-t border-stone-200 p-5" onSubmit={(event) => void submit(event)}>
        <div className="flex flex-wrap items-center gap-3">
          <button className="button" disabled={!eligible || submitting || Boolean(config.error)}>
            <RefreshCw size={16} aria-hidden /> {submitting ? "Regrading…" : "Regrade"}
          </button>
          {!eligible && <p className="muted text-xs">Regrade is available for succeeded trials.</p>}
        </div>
        {eligible && (
          <details className="text-xs">
            <summary>Grader config override (optional JSON)</summary>
            <textarea
              aria-label="Grader config override"
              aria-invalid={Boolean(config.error)}
              aria-describedby={config.error ? "grader-config-error" : undefined}
              className="input metric mt-2"
              value={source}
              onChange={(event) => setSource(event.target.value)}
              disabled={submitting}
              placeholder="{}" rows={3}
            />
            {config.error && <p id="grader-config-error" role="alert" className="mt-1 text-red-700">{config.error}</p>}
          </details>
        )}
        {feedback && <p className={feedback.error ? "notice notice-error" : "notice"}
          role={feedback.error ? "alert" : "status"}>{feedback.message}</p>}
      </form>
    </section>
  );
}
