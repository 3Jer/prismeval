import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  deleteRun,
  downloadRunExport,
  exportRunUrl,
  parseFilenameFromDisposition,
} from "../api";

describe("run export and delete API helpers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("builds export URLs with format and pass_mode", () => {
    expect(exportRunUrl("run-123", "json", "overall")).toBe(
      "/api/v1/runs/run-123/export?format=json&pass_mode=overall",
    );
    expect(exportRunUrl("run/1", "archive", "outcome")).toBe(
      "/api/v1/runs/run%2F1/export?format=archive&pass_mode=outcome",
    );
  });

  it("parses Content-Disposition filenames with safe fallback", () => {
    expect(
      parseFilenameFromDisposition('attachment; filename="run-demo-12345678.tar.gz"', "fallback.tar.gz"),
    ).toBe("run-demo-12345678.tar.gz");
    expect(parseFilenameFromDisposition(null, "fallback.json")).toBe("fallback.json");
    expect(parseFilenameFromDisposition("attachment", "fallback.csv")).toBe("fallback.csv");
  });

  it("downloads run export blobs and surfaces API error details", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockResolvedValueOnce(
      new Response(new Blob(['{"ok":true}'], { type: "application/json" }), {
        status: 200,
        headers: { "Content-Disposition": 'attachment; filename="run-v1-abcd1234.json"' },
      }),
    );

    const downloaded = await downloadRunExport("abcd1234-0000", "json", "overall");
    expect(downloaded.filename).toBe("run-v1-abcd1234.json");
    expect(await downloaded.blob.text()).toBe('{"ok":true}');

    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Run not found" }), {
        status: 404,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await expect(downloadRunExport("missing", "csv", "overall")).rejects.toEqual(
      new ApiError(404, "Run not found"),
    );
  });

  it("deletes terminal runs and raises ApiError on 409 conflict", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          run_id: "r1",
          run_name: "eval-v1",
          status: "completed",
          deleted_trials: 12,
          deleted_artifact_files: 48,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const result = await deleteRun("r1");
    expect(result.deleted_trials).toBe(12);
    expect(result.deleted_artifact_files).toBe(48);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/runs/r1",
      expect.objectContaining({ method: "DELETE" }),
    );

    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Cannot delete active run r2" }), {
        status: 409,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await expect(deleteRun("r2")).rejects.toEqual(
      new ApiError(409, "Cannot delete active run r2"),
    );
  });
});
