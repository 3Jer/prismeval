import { Play, ShieldCheck } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { errorMessage, evaluateGate } from "../lib/api";
import type { GateConfig, GateResult, PassMode } from "../types/api";
import { StatusBadge } from "./StatusBadge";

const thresholds = [
  { name: "max_pass_rate_drop", label: "Max Pass@1 drop", unit: "0–1", step: "any", max: 1, preset: "0.05" },
  { name: "max_regressions", label: "Max regressions", unit: "cases", step: "1", preset: "0" },
  { name: "max_cost_increase_pct", label: "Max cost increase", unit: "%", step: "any", preset: "10" },
  { name: "max_new_safety_violations", label: "Max new safety violations", unit: "trials", step: "1", preset: "0" },
] as const;

type Threshold = typeof thresholds[number]["name"];

export function GateCheckPanel({
  baseline, candidate, mode,
}: {
  baseline: string;
  candidate: string;
  mode: PassMode;
}) {
  const [values, setValues] = useState<Partial<Record<Threshold, string>>>({});
  const [significant, setSignificant] = useState(false);
  const [allowIncomplete, setAllowIncomplete] = useState(false);
  const [result, setResult] = useState<GateResult>();
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const controller = useRef<AbortController>();

  useEffect(() => () => controller.current?.abort(), []);

  function clearResult() {
    setResult(undefined);
    setError("");
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (running) return;
    clearResult();
    const rules: GateConfig = { require_significant_drop: significant, allow_incomplete: allowIncomplete };
    for (const { name } of thresholds) {
      const value = values[name];
      if (value?.trim()) rules[name] = Number(value);
    }
    const request = new AbortController();
    controller.current = request;
    setRunning(true);
    try {
      const data = await evaluateGate({
        baseline_run_id: baseline,
        candidate_run_id: candidate,
        pass_mode: mode,
        rules,
      }, request.signal);
      if (!request.signal.aborted) setResult(data);
    } catch (failure) {
      if (!request.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (!request.signal.aborted) setRunning(false);
    }
  }

  return (
    <details className="panel">
      <summary className="px-5 py-4 text-lg font-semibold">
        <span className="ml-2 inline-flex items-center gap-2 align-middle">
          <ShieldCheck size={19} aria-hidden className="text-accent" /> CI gate dry run
        </span>
      </summary>
      <form onSubmit={(event) => void submit(event)} className="grid gap-4 border-t border-stone-200 p-5">
        <fieldset disabled={running} className="grid gap-3">
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {thresholds.map((item) => (
              <label className="label" key={item.name}>
                {item.label} <span className="muted text-xs">({item.unit})</span>
                <input type="number" className="input" min={0} max={"max" in item ? item.max : undefined}
                  step={item.step} value={values[item.name] ?? ""} placeholder="—"
                  onChange={(event) => {
                    const value = event.target.value;
                    setValues((current) => ({ ...current, [item.name]: value }));
                    clearResult();
                  }} />
              </label>
            ))}
          </div>
          <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={significant} onChange={(event) => { setSignificant(event.target.checked); clearResult(); }} />
              Require significant pass rate drop
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={allowIncomplete} onChange={(event) => { setAllowIncomplete(event.target.checked); clearResult(); }} />
              Allow incomplete runs
            </label>
          </div>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="button" onClick={() => {
              setValues(Object.fromEntries(thresholds.map(({ name, preset }) => [name, preset])));
              clearResult();
            }}>Use common thresholds</button>
            <button className="button button-primary" disabled={!thresholds.some(({ name }) => values[name]?.trim())}>
              <Play size={15} aria-hidden /> {running ? "Checking…" : "Run gate"}
            </button>
          </div>
        </fieldset>
        {error && <p className="notice notice-error" role="alert">{error}</p>}
        {result && (
          <div className="grid gap-3" aria-live="polite">
            <div className="flex flex-wrap items-center gap-2">
              <strong>{result.passed ? "Gate passed" : "Gate blocked"}</strong>
              <span className="metric muted text-xs">{result.summary}</span>
            </div>
            <ul className="divide-y divide-stone-200 rounded-lg border border-stone-200">
              {result.checks.map((check) => (
                <li key={check.rule} className="flex flex-wrap items-start gap-x-3 gap-y-2 px-4 py-3">
                  <StatusBadge status={check.passed ? "pass" : "fail"} />
                  <div>
                    <p className="font-medium">{thresholds.find(({ name }) => name === check.rule)?.label ?? check.rule}</p>
                    <p className="metric muted text-xs">Observed {check.actual ?? "—"} · Threshold {check.threshold}</p>
                    <p className="muted mt-1 text-xs">{check.message}</p>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        )}
      </form>
    </details>
  );
}
