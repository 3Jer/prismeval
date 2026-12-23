import type {
  DatasetResponse,
  EvalRunCancelResponse,
  EvalRunCreate,
  EvalRunDeleteResponse,
  EvalRunResponse,
  ExportFormat,
  GateEvaluateRequest,
  GateResult,
  HealthResponse,
  JsonObject,
  PaginatedResponse,
  PassMode,
  RunDiffReport,
  RunSummary,
  SpanPayloadResponse,
  TrialGradesResponse,
  TrialRegradeRequest,
  TrialResponse,
  TrialTraceResponse,
} from "../types/api";

const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");
const API = "/api/v1";

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

function errorDetail(body: unknown): string | undefined {
  if (!body || typeof body !== "object" || !("detail" in body)) return;
  if (typeof body.detail === "string") return body.detail;
  if (!Array.isArray(body.detail)) return;
  const messages = body.detail.flatMap((item: unknown) => {
    if (!item || typeof item !== "object" || !("msg" in item) || typeof item.msg !== "string") {
      return [];
    }
    const path = "loc" in item && Array.isArray(item.loc) ? item.loc.join(".") : "";
    return path ? `${path}: ${item.msg}` : item.msg;
  });
  return messages.join(" · ") || undefined;
}

async function request<T>(path: string, init?: RequestInit, acceptedStatus?: number): Promise<T> {
  let response: Response;
  try {
    response = await fetch(API_BASE + path, init);
  } catch (error) {
    if (init?.signal?.aborted) throw error;
    throw new ApiError(0, "Could not reach the PrismEval API. Check that the backend is running.");
  }

  const body: unknown = await response.json().catch(() => undefined);
  if (!response.ok && response.status !== acceptedStatus) {
    throw new ApiError(
      response.status,
      errorDetail(body) ?? `Request failed (HTTP ${response.status}).`,
    );
  }
  if (body === undefined) {
    throw new ApiError(response.status, "The PrismEval API returned an invalid JSON response.");
  }
  return body as T;
}

function post<T>(path: string, body: JsonObject | EvalRunCreate | TrialRegradeRequest | GateEvaluateRequest | undefined, signal?: AbortSignal) {
  return request<T>(path, {
    method: "POST",
    signal,
    ...(body === undefined ? {} : {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  });
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "An unexpected error occurred.";
}

export function parseConfig(source: string): { value?: JsonObject; error?: string } {
  if (!source.trim()) return {};
  try {
    const value: unknown = JSON.parse(source);
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      return { error: "Enter a JSON object, such as {}." };
    }
    return { value: value as JsonObject };
  } catch {
    return { error: "Enter valid JSON." };
  }
}

const runPath = (id: string) => `${API}/runs/${encodeURIComponent(id)}`;
const trialPath = (id: string) => `${API}/trials/${encodeURIComponent(id)}`;

export const getHealth = (signal?: AbortSignal) =>
  request<HealthResponse>("/health", { signal }, 503);
export const listDatasets = (signal?: AbortSignal) =>
  request<PaginatedResponse<DatasetResponse>>(`${API}/datasets?limit=100`, { signal });
export async function listRuns(signal?: AbortSignal) {
  const path = `${API}/runs?limit=100`;
  const first = await request<PaginatedResponse<EvalRunResponse>>(path, { signal });
  // The API pages in ascending creation order.
  const last = first.total > first.limit
    ? await request<PaginatedResponse<EvalRunResponse>>(
      `${path}&offset=${first.total - first.limit}`, { signal },
    )
    : first;
  return [...last.items].reverse();
}
export const createRun = (body: EvalRunCreate, signal?: AbortSignal) =>
  post<EvalRunResponse>(`${API}/runs`, body, signal);
export const getRunSummary = (id: string, mode: PassMode, signal?: AbortSignal) =>
  request<RunSummary>(`${runPath(id)}/summary?pass_mode=${mode}`, { signal });
export const cancelRun = (id: string, signal?: AbortSignal) =>
  post<EvalRunCancelResponse>(`${runPath(id)}/cancel`, undefined, signal);
export const deleteRun = (id: string, signal?: AbortSignal) =>
  request<EvalRunDeleteResponse>(runPath(id), { method: "DELETE", signal });
export function exportRunUrl(id: string, format: ExportFormat, mode: PassMode): string {
  const query = new URLSearchParams({ format, pass_mode: mode });
  return `${API_BASE}${runPath(id)}/export?${query}`;
}
export function parseFilenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const match = /filename="?([^";\r\n]+)"?/i.exec(header);
  return match?.[1]?.trim() || fallback;
}
export async function downloadRunExport(
  id: string,
  format: ExportFormat,
  mode: PassMode,
  signal?: AbortSignal,
): Promise<{ filename: string; blob: Blob }> {
  let response: Response;
  try {
    response = await fetch(exportRunUrl(id, format, mode), { signal });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError(0, "Could not reach the PrismEval API. Check that the backend is running.");
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => undefined);
    throw new ApiError(
      response.status,
      errorDetail(body) ?? `Export failed (HTTP ${response.status}).`,
    );
  }
  const ext = format === "archive" ? "tar.gz" : format;
  const fallback = `run-${id.slice(0, 8)}.${ext}`;
  const filename = parseFilenameFromDisposition(response.headers.get("content-disposition"), fallback);
  return { filename, blob: await response.blob() };
}
export const runEventsUrl = (id: string) => `${API_BASE}${runPath(id)}/events`;

export const getTrial = (id: string, signal?: AbortSignal) =>
  request<TrialResponse>(trialPath(id), { signal });
export const getTrialTrace = (id: string, signal?: AbortSignal) =>
  request<TrialTraceResponse>(`${trialPath(id)}/trace?view=tree`, { signal });
export const getSpanPayload = (id: string, spanId: string, signal?: AbortSignal) =>
  request<SpanPayloadResponse>(
    `${trialPath(id)}/spans/${encodeURIComponent(spanId)}/payload`, { signal },
  );
export const getTrialGrades = (id: string, signal?: AbortSignal) =>
  request<TrialGradesResponse>(`${trialPath(id)}/grades`, { signal });
export const regradeTrial = (id: string, body: TrialRegradeRequest, signal?: AbortSignal) =>
  post<TrialGradesResponse>(`${trialPath(id)}/regrade`, body, signal);

export function getRunDiff(baseline: string, candidate: string, mode: PassMode, signal?: AbortSignal) {
  const query = new URLSearchParams({
    baseline_run_id: baseline, candidate_run_id: candidate, pass_mode: mode,
  });
  return request<RunDiffReport>(`${API}/analytics/diff?${query}`, { signal });
}

export const evaluateGate = (body: GateEvaluateRequest, signal?: AbortSignal) =>
  post<GateResult>(`${API}/analytics/gate`, body, signal);
