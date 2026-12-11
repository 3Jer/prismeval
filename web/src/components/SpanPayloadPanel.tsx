import { Clipboard, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { errorMessage, getSpanPayload } from "../lib/api";
import type { JsonObject, JsonValue, TraceSpanNode } from "../types/api";

type CacheEntry = { data: JsonValue } | { error: string };

const fields = [
  "messages", "message", "reasoning", "tool_calls", "arguments", "output", "patch_diff", "stdout", "stderr",
] as const;

function isObject(value: JsonValue): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: JsonValue) {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function PayloadBlock({ value, diff = false }: { value: JsonValue; diff?: boolean }) {
  const content = text(value);
  return (
    <pre className="metric max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md bg-stone-100 px-3 py-2.5 text-xs">
      {diff && typeof value === "string" ? content.split("\n").map((line, index) => (
        <span key={index} className={`block min-h-[1em] ${
          line.startsWith("+") ? "bg-emerald-100 text-emerald-900"
            : line.startsWith("-") ? "bg-red-100 text-red-900"
              : line.startsWith("@@") ? "text-blue-800" : ""
        }`}>{line}</span>
      )) : content}
    </pre>
  );
}

function Message({ value }: { value: JsonValue }) {
  if (!isObject(value) || typeof value.role !== "string") return <PayloadBlock value={value} />;
  const { role, content, ...other } = value;
  return (
    <div className="grid gap-1.5 rounded-md border border-stone-200 p-2">
      <span className="text-xs font-semibold capitalize">{role}</span>
      {content !== undefined && <PayloadBlock value={content} />}
      {Object.keys(other).length > 0 && <PayloadBlock value={other} />}
    </div>
  );
}

function PayloadContent({ payload }: { payload: JsonValue }) {
  if (payload === null) return <p className="muted">No payload data was returned.</p>;
  if (!isObject(payload)) return <PayloadBlock value={payload} />;
  const remaining = Object.fromEntries(Object.entries(payload).filter(([key]) => !fields.some((field) => field === key)));
  return (
    <div className="grid gap-4">
      {fields.map((field) => {
        if (!Object.hasOwn(payload, field)) return null;
        const value = payload[field];
        return (
          <section key={field} className="grid min-w-0 gap-1.5">
            <h3 className="capitalize">{field.replaceAll("_", " ")}</h3>
            {field === "messages" && Array.isArray(value) && value.length ? (
              value.map((message, index) => <Message key={index} value={message} />)
            ) : field === "message" ? <Message value={value} />
              : <PayloadBlock value={value} diff={field === "patch_diff"} />}
          </section>
        );
      })}
      {Object.keys(remaining).length > 0 && (
        <section className="grid min-w-0 gap-1.5">
          <h3>Additional fields</h3>
          <PayloadBlock value={remaining} />
        </section>
      )}
      {!Object.keys(payload).length && <p className="muted">This payload is empty.</p>}
    </div>
  );
}

function CopyPayload({ value }: { value: JsonValue }) {
  const [status, setStatus] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text(value));
      setStatus("Copied to clipboard.");
    } catch {
      setStatus("Clipboard unavailable. Select the payload text to copy it.");
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button type="button" className="button" onClick={() => void copy()}>
        <Clipboard aria-hidden size={15} /> Copy payload
      </button>
      {status && <span className="muted text-xs" role="status">{status}</span>}
    </div>
  );
}

export function SpanPayloadPanel({
  trialId, span, onClose,
}: {
  trialId: string;
  span?: TraceSpanNode;
  onClose: () => void;
}) {
  const [cache, setCache] = useState(() => new Map<string, CacheEntry>());
  const pending = useRef(new Map<string, AbortController>());
  const id = span?.has_payload ? span.span_id : undefined;
  const entry = id ? cache.get(id) : undefined;

  useEffect(() => {
    const requests = pending.current;
    return () => {
      for (const request of requests.values()) request.abort();
      requests.clear();
    };
  }, []);

  useEffect(() => {
    if (!id || entry || pending.current.has(id)) return;

    const controller = new AbortController();
    pending.current.set(id, controller);
    void getSpanPayload(trialId, id, controller.signal).then(
      ({ payload }) => {
        if (!controller.signal.aborted) setCache((current) => new Map(current).set(id, { data: payload }));
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setCache((current) => new Map(current).set(id, { error: errorMessage(error) }));
        }
      },
    ).finally(() => {
      if (pending.current.get(id) === controller) pending.current.delete(id);
    });
  }, [entry, id, trialId]);

  if (!span) return null;
  return (
    <aside className="panel fixed inset-x-3 bottom-3 z-20 max-h-[55dvh] min-w-0 overflow-auto shadow-xl xl:static xl:max-h-[38rem] xl:self-start xl:shadow-none"
      aria-labelledby="payload-heading">
      <div className="panel-heading">
        <h2 id="payload-heading">Span payload</h2>
        <button type="button" className="button px-2.5" aria-label="Close payload" onClick={onClose}>
          <X size={16} aria-hidden />
        </button>
      </div>
      <div className="grid gap-3 p-4">
        <div className="min-w-0">
          <h3 className="break-words">{span.name}</h3>
          <p className="metric muted break-all text-xs">{span.span_id}</p>
        </div>
        {!span.has_payload && <p className="muted">This span has no stored payload.</p>}
        {id && !entry && <p className="muted" role="status">Loading payload…</p>}
        {id && entry && "error" in entry && (
          <div className="notice notice-error grid gap-2" role="alert">
            <span>{entry.error}</span>
            <button className="button w-fit" onClick={() => {
              setCache((current) => {
                const updated = new Map(current);
                updated.delete(id);
                return updated;
              });
            }}>Retry</button>
          </div>
        )}
        {entry && "data" in entry && (
          <>
            <CopyPayload key={span.span_id} value={entry.data} />
            <PayloadContent payload={entry.data} />
          </>
        )}
      </div>
    </aside>
  );
}
