import { clearToken, getToken } from "./auth";
import type {
  AutomationDryRunResponse,
  DocumentCategory,
  FidelityGenerateQuotationResponse,
  InsuranceType,
  InsurerId,
  Job,
  ReviewPayload,
} from "./types";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") ||
  "http://localhost:8000";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function parseError(response: Response): Promise<string> {
  try {
    const body = await response.json();
    if (typeof body?.detail === "string") return body.detail;
    if (body?.detail && typeof body.detail === "object" && !Array.isArray(body.detail)) {
      const detail = body.detail as {
        message?: string;
        missing_fields?: string[];
        unresolved_conflicts?: string[];
      };
      const parts = [detail.message || "Request failed"];
      if (detail.missing_fields?.length) {
        parts.push(`Missing: ${detail.missing_fields.join(", ")}`);
      }
      if (detail.unresolved_conflicts?.length) {
        parts.push(`Conflicts: ${detail.unresolved_conflicts.join(", ")}`);
      }
      return parts.join(" — ");
    }
    if (Array.isArray(body?.detail)) {
      return body.detail.map((d: { msg?: string }) => d.msg || "Error").join(", ");
    }
    return response.statusText || "Request failed";
  } catch {
    return response.statusText || "Request failed";
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  });

  if (response.status === 401) {
    clearToken();
  }

  if (!response.ok) {
    throw new ApiError(response.status, await parseError(response));
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}

export async function login(username: string, password: string): Promise<string> {
  const data = await request<{ access_token: string }>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  return data.access_token;
}

export async function createJob(
  notes?: string,
  insuranceType: InsuranceType = "renewal",
): Promise<Job> {
  return request<Job>("/api/jobs", {
    method: "POST",
    body: JSON.stringify({
      notes: notes || null,
      insurance_type: insuranceType,
    }),
  });
}

export async function getJob(jobId: string): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}`);
}

export async function uploadDocuments(
  jobId: string,
  items: { file: File; category: DocumentCategory }[],
): Promise<Job["documents"]> {
  const form = new FormData();
  for (const item of items) {
    form.append("files", item.file);
    form.append("categories", item.category);
  }
  return request(`/api/jobs/${jobId}/documents`, {
    method: "POST",
    body: form,
  });
}

export async function extractJob(
  jobId: string,
  options: { force?: boolean } = {},
): Promise<Job> {
  const force = options.force ? "true" : "false";
  return request<Job>(`/api/jobs/${jobId}/extract?force=${force}`, {
    method: "POST",
  });
}

export async function saveReview(
  jobId: string,
  payload: ReviewPayload,
  acknowledgedFields: string[] = [],
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/review`, {
    method: "PUT",
    body: JSON.stringify({
      payload,
      acknowledged_fields: acknowledgedFields,
    }),
  });
}

export async function confirmReview(
  jobId: string,
  payload: ReviewPayload,
  acknowledgedFields: string[] = [],
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/review/confirm`, {
    method: "POST",
    body: JSON.stringify({
      payload,
      acknowledged_fields: acknowledgedFields,
    }),
  });
}

export async function automationDryRun(
  jobId: string,
  insurer: InsurerId = "fidelity_united",
): Promise<AutomationDryRunResponse> {
  return request<AutomationDryRunResponse>(
    `/api/jobs/${jobId}/automation/dry-run`,
    {
      method: "POST",
      body: JSON.stringify({ insurer }),
    },
  );
}

export async function fidelityGenerateQuotation(
  jobId: string,
  options: {
    acknowledgeLiveDraft: boolean;
    acknowledgeSubmitQuotation?: boolean;
    resume?: boolean;
    planKey?: string | null;
  },
): Promise<FidelityGenerateQuotationResponse> {
  return request<FidelityGenerateQuotationResponse>(
    `/api/jobs/${jobId}/automation/fidelity-generate-quotation`,
    {
      method: "POST",
      body: JSON.stringify({
        acknowledge_live_draft: options.acknowledgeLiveDraft,
        acknowledge_submit_quotation: Boolean(options.acknowledgeSubmitQuotation),
        resume: Boolean(options.resume),
        plan_key: options.planKey ?? null,
      }),
    },
  );
}

export async function downloadQuotationPdf(
  jobId: string,
  relativePath: string,
): Promise<void> {
  const filename = relativePath.split(/[/\\]/).pop();
  if (!filename) {
    throw new ApiError(400, "Invalid quotation PDF path");
  }
  const headers = new Headers();
  const token = getToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await fetch(
    `${API_BASE}/api/jobs/${jobId}/quotations/${encodeURIComponent(filename)}`,
    { headers },
  );
  if (response.status === 401) {
    clearToken();
  }
  if (!response.ok) {
    throw new ApiError(response.status, await parseError(response));
  }
  const blob = await response.blob();
  const suggestedName = filename.toLowerCase().endsWith(".pdf")
    ? filename
    : `${filename}.pdf`;

  // Let the operator pick filename + personal directory (Chrome/Edge Save As).
  const w = window as Window & {
    showSaveFilePicker?: (options?: {
      suggestedName?: string;
      types?: Array<{
        description?: string;
        accept: Record<string, string[]>;
      }>;
    }) => Promise<FileSystemFileHandle>;
  };
  if (typeof w.showSaveFilePicker === "function") {
    try {
      const handle = await w.showSaveFilePicker({
        suggestedName,
        types: [
          {
            description: "PDF document",
            accept: { "application/pdf": [".pdf"] },
          },
        ],
      });
      const writable = await handle.createWritable();
      await writable.write(blob);
      await writable.close();
      return;
    } catch (err) {
      // User cancelled the Save As dialog — do not fall back to auto-download.
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      // Unsupported / blocked picker — fall through to anchor download.
    }
  }

  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = suggestedName;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export function getApiBase(): string {
  return API_BASE;
}

/** Live browser view: single-use, short-lived ticket (never put the login token in a URL). */
export async function createLiveTicket(jobId: string): Promise<{ ticket: string; expires_in: number }> {
  return request<{ ticket: string; expires_in: number }>("/api/live/ticket", {
    method: "POST",
    body: JSON.stringify({ job_id: jobId }),
  });
}

export function liveSocketUrl(): string {
  return `${API_BASE.replace(/^http/, "ws")}/api/live/ws`;
}

export type PendingApproval = { kind: string; message: string } | null;

export async function getPendingApproval(): Promise<PendingApproval> {
  const data = await request<{ pending: PendingApproval }>("/api/live/approval");
  return data.pending;
}

export async function answerApproval(decision: "approve" | "stop"): Promise<void> {
  await request("/api/live/approval", {
    method: "POST",
    body: JSON.stringify({ decision }),
  });
}
