import type { CaseDiffStatus, EvalRunStatus, SpanType, TrialStatus } from "../types/api";

type Status = EvalRunStatus | TrialStatus | CaseDiffStatus | SpanType
  | "pass" | "fail" | "ungraded" | "error" | "new_safety";
type Tone = "gray" | "blue" | "violet" | "green" | "red" | "amber" | "cyan" | "indigo";

const tones: Record<Tone, string> = {
  gray: "bg-stone-100 text-stone-700",
  blue: "bg-blue-100 text-blue-800",
  violet: "bg-violet-100 text-violet-800",
  green: "bg-emerald-100 text-emerald-800",
  red: "bg-red-100 text-red-800",
  amber: "bg-amber-100 text-amber-900",
  cyan: "bg-cyan-100 text-cyan-900",
  indigo: "bg-indigo-100 text-indigo-800",
};

const statuses: Record<Status, [string, Tone]> = {
  pending: ["Pending", "gray"],
  running: ["Running", "blue"],
  grading: ["Grading", "violet"],
  completed: ["Completed", "green"],
  succeeded: ["Succeeded", "green"],
  failed: ["Failed", "red"],
  timeout: ["Timeout", "amber"],
  cancelled: ["Cancelled", "gray"],
  regression: ["Regression", "red"],
  improvement: ["Improvement", "green"],
  unchanged_fail: ["Still failing", "gray"],
  unchanged_pass: ["Still passing", "gray"],
  trial: ["Trial", "gray"],
  turn: ["Turn", "indigo"],
  llm_call: ["LLM call", "blue"],
  tool_call: ["Tool call", "cyan"],
  compact_event: ["Compact", "amber"],
  subagent: ["Subagent", "violet"],
  verifier: ["Verifier", "green"],
  pass: ["Pass", "green"],
  fail: ["Fail", "red"],
  ungraded: ["Ungraded", "gray"],
  error: ["ERROR", "red"],
  new_safety: ["NEW SAFETY", "red"],
};

export function StatusBadge({ status }: { status: Status }) {
  const [label, tone] = statuses[status];
  return (
    <span className={`inline-flex w-fit whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>
      {label}
    </span>
  );
}
