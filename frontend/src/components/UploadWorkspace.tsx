"use client";

import { ApprovalPrompt } from "@/components/ApprovalPrompt";
import { LiveBrowserPanel } from "@/components/LiveBrowserPanel";
import { ReviewEditor } from "@/components/ReviewEditor";
import {
  WorkflowStepId,
  WorkflowStepper,
} from "@/components/WorkflowStepper";
import {
  Alert,
  Badge,
  Button,
  Panel,
  inputClass,
} from "@/components/ui/primitives";
import {
  ApiError,
  automationDryRun,
  createJob,
  downloadQuotationPdf,
  extractJob,
  fidelityGenerateQuotation,
  getJob,
  uploadDocuments,
} from "@/lib/api";
import { clearToken, isAuthenticated } from "@/lib/auth";
import {
  ACCEPTED_EXTENSIONS,
  AutomationDryRunResponse,
  CATEGORY_DISPLAY_LABELS,
  DocumentCategory,
  FidelityGenerateQuotationResponse,
  INSURANCE_TYPE_OPTIONS,
  InsuranceType,
  Job,
  MAX_FILE_BYTES,
  documentCategoriesFor,
  insuranceTypeLabel,
  planLabelFor,
} from "@/lib/types";
import { useRouter } from "next/navigation";
import { ChangeEvent, useEffect, useMemo, useState } from "react";

type PendingFile = {
  id: string;
  file: File;
  category: DocumentCategory | "";
};

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function categoryLabel(category: DocumentCategory): string {
  return CATEGORY_DISPLAY_LABELS[category] || category.replaceAll("_", " ");
}

function allCategoriesAssigned(pending: PendingFile[]): boolean {
  return pending.length > 0 && pending.every((item) => item.category !== "");
}

function shortJobId(id: string): string {
  return id.length > 12 ? `${id.slice(0, 8)}…` : id;
}

function humanProgressLabel(step: string): string {
  return step.replaceAll("_", " ").replaceAll(":", " — ");
}

function PendingFileList({
  pending,
  categories,
  onCategoryChange,
  onRemove,
}: {
  pending: PendingFile[];
  categories: { value: DocumentCategory; label: string }[];
  onCategoryChange: (id: string, category: DocumentCategory) => void;
  onRemove: (id: string) => void;
}) {
  if (!pending.length) {
    return (
      <div className="rounded-xl border border-dashed border-border bg-surface-muted px-4 py-10 text-center">
        <p className="text-sm font-medium text-foreground">No files selected</p>
        <p className="mt-1 text-sm text-muted">
          Choose files, then assign a document type to each before uploading.
        </p>
      </div>
    );
  }

  return (
    <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border">
      {pending.map((item) => (
        <li
          key={item.id}
          className="flex flex-col gap-3 bg-surface px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold text-foreground">
              {item.file.name}
            </p>
            <p className="text-xs text-muted">
              {item.file.type || "unknown type"} · {formatBytes(item.file.size)}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <select
              value={item.category}
              onChange={(e) =>
                onCategoryChange(item.id, e.target.value as DocumentCategory)
              }
              aria-label={`Document type for ${item.file.name}`}
              className={`rounded-lg border bg-surface-muted px-2.5 py-2 text-sm outline-none focus:border-accent focus:ring-2 focus:ring-[var(--ring)] ${
                item.category
                  ? "border-border text-foreground"
                  : "border-amber-300 text-muted"
              }`}
            >
              <option value="" disabled>
                Select document type
              </option>
              {categories.map((category) => (
                <option key={category.value} value={category.value}>
                  {category.label}
                </option>
              ))}
            </select>
            <Button
              type="button"
              variant="ghost"
              className="px-2.5 py-2 text-muted hover:text-danger"
              onClick={() => onRemove(item.id)}
            >
              Remove
            </Button>
          </div>
        </li>
      ))}
    </ul>
  );
}

export function UploadWorkspace() {
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [notes, setNotes] = useState("");
  const [pending, setPending] = useState<PendingFile[]>([]);
  const [addMorePending, setAddMorePending] = useState<PendingFile[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [addingMore, setAddingMore] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [dryRunning, setDryRunning] = useState(false);
  const [dryRunResult, setDryRunResult] =
    useState<AutomationDryRunResponse | null>(null);
  const [quoteRunning, setQuoteRunning] = useState(false);
  const [quoteResult, setQuoteResult] =
    useState<FidelityGenerateQuotationResponse | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  // Explicit choice before upload (no silent default).
  const [insuranceType, setInsuranceType] = useState<InsuranceType | "">("");
  const [activeStep, setActiveStep] = useState<WorkflowStepId>(1);
  const [showFullJobId, setShowFullJobId] = useState(false);

  useEffect(() => {
    if (!isAuthenticated()) {
      router.replace("/login");
      return;
    }
    setReady(true);
  }, [router]);

  const completedSteps = useMemo(() => {
    const set = new Set<WorkflowStepId>();
    if (job && job.documents.length > 0) set.add(1);
    if (job?.extraction && !job.extraction_stale) set.add(2);
    if (job?.review?.status === "confirmed") set.add(3);
    if (quoteResult?.success || quoteResult?.pdf_available) set.add(4);
    return set;
  }, [job, quoteResult]);

  const totalBytes = useMemo(
    () => pending.reduce((sum, item) => sum + item.file.size, 0),
    [pending],
  );
  const addMoreTotalBytes = useMemo(
    () => addMorePending.reduce((sum, item) => sum + item.file.size, 0),
    [addMorePending],
  );
  const activeType: InsuranceType | undefined =
    job?.insurance_type ?? (insuranceType || undefined);
  const isVccJob = activeType === "buy_vcc";
  const uploadCategories = useMemo(
    () => documentCategoriesFor(activeType),
    [activeType],
  );
  const initialReadyToUpload =
    Boolean(insuranceType) && allCategoriesAssigned(pending);
  const addMoreReadyToUpload = allCategoriesAssigned(addMorePending);

  function onSelectInsuranceType(type: InsuranceType) {
    setInsuranceType(type);
    setError(null);
    // Drop category choices that are not offered for the new workflow.
    const allowed = new Set(documentCategoriesFor(type).map((c) => c.value));
    setPending((prev) =>
      prev.map((item) =>
        item.category && !allowed.has(item.category)
          ? { ...item, category: "" }
          : item,
      ),
    );
  }

  function handleAuthError(err: unknown): boolean {
    if (err instanceof ApiError && err.status === 401) {
      clearToken();
      router.replace("/login");
      return true;
    }
    return false;
  }

  function appendPending(selected: File[], target: "initial" | "more") {
    setError(null);
    const next: PendingFile[] = [];
    for (const file of selected) {
      if (file.size > MAX_FILE_BYTES) {
        setError(`"${file.name}" exceeds the 10 MB limit.`);
        continue;
      }
      next.push({
        id: `${file.name}-${file.size}-${file.lastModified}-${Math.random()}`,
        file,
        category: "",
      });
    }
    if (!next.length) return;
    if (target === "initial") {
      setPending((prev) => [...prev, ...next]);
    } else {
      setAddMorePending((prev) => [...prev, ...next]);
    }
  }

  function onFilesSelected(
    event: ChangeEvent<HTMLInputElement>,
    target: "initial" | "more",
  ) {
    const selected = Array.from(event.target.files || []);
    event.target.value = "";
    appendPending(selected, target);
  }

  function updatePendingCategory(
    id: string,
    category: DocumentCategory,
    target: "initial" | "more",
  ) {
    const updater = (prev: PendingFile[]) =>
      prev.map((item) => (item.id === id ? { ...item, category } : item));
    if (target === "initial") setPending(updater);
    else setAddMorePending(updater);
  }

  function removePending(id: string, target: "initial" | "more") {
    if (target === "initial") {
      setPending((prev) => prev.filter((item) => item.id !== id));
    } else {
      setAddMorePending((prev) => prev.filter((item) => item.id !== id));
    }
  }

  async function onCreateAndUpload() {
    setError(null);
    if (!insuranceType) {
      setError("Choose an insurance type before uploading documents.");
      return;
    }
    if (!pending.length) {
      setError("Add at least one document before creating a job.");
      return;
    }
    if (!allCategoriesAssigned(pending)) {
      setError("Assign a document type to every selected file before uploading.");
      return;
    }

    setSubmitting(true);
    try {
      const created = await createJob(notes.trim() || undefined, insuranceType);
      await uploadDocuments(
        created.id,
        pending.map((item) => ({
          file: item.file,
          category: item.category as DocumentCategory,
        })),
      );
      const refreshed = await getJob(created.id);
      setJob(refreshed);
      setPending([]);
      setNotes("");
      setAddMorePending([]);
      setActiveStep(2);
    } catch (err) {
      if (handleAuthError(err)) return;
      setError(
        err instanceof ApiError
          ? err.message
          : "Upload failed. Check that the API is running.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function onAddMoreDocuments() {
    if (!job) return;
    setError(null);
    if (!addMorePending.length) {
      setError("Select at least one document to add to this job.");
      return;
    }
    if (!allCategoriesAssigned(addMorePending)) {
      setError("Assign a document type to every selected file before uploading.");
      return;
    }

    for (const item of addMorePending) {
      const category = item.category as DocumentCategory;
      const duplicate = job.documents.some(
        (doc) =>
          doc.category === category &&
          doc.original_filename.toLowerCase() === item.file.name.toLowerCase() &&
          doc.size_bytes === item.file.size,
      );
      if (duplicate) {
        setError(
          `"${item.file.name}" (${categoryLabel(category)}) looks like a duplicate of an existing document on this job.`,
        );
        return;
      }
    }

    setAddingMore(true);
    try {
      await uploadDocuments(
        job.id,
        addMorePending.map((item) => ({
          file: item.file,
          category: item.category as DocumentCategory,
        })),
      );
      const refreshed = await getJob(job.id);
      setJob(refreshed);
      setAddMorePending([]);
    } catch (err) {
      if (handleAuthError(err)) return;
      setError(
        err instanceof ApiError
          ? err.message
          : "Could not add documents to this job.",
      );
    } finally {
      setAddingMore(false);
    }
  }

  async function onExtract(force = false) {
    if (!job) return;
    setError(null);
    setExtracting(true);
    try {
      const updated = await extractJob(job.id, { force });
      setJob(updated);
      if (updated.extraction && !updated.extraction_stale) {
        setActiveStep(3);
      }
    } catch (err) {
      if (handleAuthError(err)) return;
      try {
        const refreshed = await getJob(job.id);
        setJob(refreshed);
      } catch {
        /* ignore refresh failure */
      }
      setError(
        err instanceof ApiError
          ? err.message
          : "Extraction failed. Check API configuration and try again.",
      );
    } finally {
      setExtracting(false);
    }
  }

  function startNewJob() {
    setJob(null);
    setPending([]);
    setAddMorePending([]);
    setNotes("");
    setError(null);
    setDryRunResult(null);
    setQuoteResult(null);
    setInsuranceType("");
    setActiveStep(1);
    setShowFullJobId(false);
  }

  async function onValidateInformation() {
    if (!job) return;
    setError(null);
    setDryRunning(true);
    try {
      const result = await automationDryRun(job.id, "fidelity_united");
      setDryRunResult(result);
      setQuoteResult(null);
    } catch (err) {
      if (handleAuthError(err)) return;
      setDryRunResult(null);
      setError(
        err instanceof ApiError
          ? err.message
          : "Validation failed. Confirm the review and try again.",
      );
    } finally {
      setDryRunning(false);
    }
  }

  async function onGenerateQuotation() {
    if (!job) return;

    const confirmed = window.confirm(
      isVccJob
        ? "Buy → VCC runs once on Fidelity United:\n\n• Fill the VCC form and Basic Information\n• Select Motor Comprehensive Non-High Value\n• Click Submit Quotation on Plan Details → Summary\n• Report the quotation or the referral\n\nA referral is never submitted automatically. Never pays or issues a policy. Continue?"
        : "Generate Quotation runs once end-to-end on Fidelity United:\n\n• Select Motor Third Party Liability on Plan Details\n• Submit Quotation on that same page\n• Summary → Print Documents → Print Section\n\nThen use Save quotation PDF… to pick your file name and folder.\n\nNever pays or issues a policy. Continue?",
    );
    if (!confirmed) return;

    setError(null);
    setQuoteRunning(true);
    try {
      const result = await fidelityGenerateQuotation(job.id, {
        acknowledgeLiveDraft: true,
        // One-shot for both workflows. For VCC the run ends at the Summary
        // (quotation or referral); a referral is never submitted automatically.
        acknowledgeSubmitQuotation: true,
        resume: false,
      });
      setQuoteResult(result);
      setDryRunResult(null);
      if (result.blockers.length) {
        setError(result.blockers[0] ?? "Quotation was blocked.");
      } else if (result.errors.length && !result.success) {
        setError(result.errors[0] ?? "Quotation failed.");
      }
    } catch (err) {
      if (handleAuthError(err)) return;
      setQuoteResult(null);
      setError(
        err instanceof ApiError
          ? err.message
          : "Generate Quotation failed. Confirm the review and try again.",
      );
    } finally {
      setQuoteRunning(false);
    }
  }

  async function onDownloadQuotePdf() {
    if (!job || !quoteResult?.pdf_relative_path) return;
    try {
      await downloadQuotationPdf(job.id, quoteResult.pdf_relative_path);
    } catch (err) {
      if (handleAuthError(err)) return;
      setError(
        err instanceof ApiError
          ? err.message
          : "Could not download the quotation PDF.",
      );
    }
  }

  function handleJobUpdated(updated: Job) {
    setJob(updated);
    if (updated.review?.status === "confirmed") {
      setActiveStep(4);
    }
  }

  if (!ready) {
    return (
      <Panel className="text-sm text-muted">
        Checking secure session…
      </Panel>
    );
  }

  const needsHumanAttention =
    Boolean(quoteRunning) ||
    Boolean(
      quoteResult?.warnings.some((w) =>
        /vehicle modified|save as|print|human|manual|close|chromium/i.test(w),
      ),
    );

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 className="font-[family-name:var(--font-source-serif)] text-2xl font-semibold tracking-tight text-navy">
            Quotation workspace
          </h2>
          <p className="mt-1 text-sm text-muted">
            Upload documents, review extracted data, then validate and generate a
            Fidelity United quotation.
          </p>
        </div>
        {job ? (
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="accent">Job {shortJobId(job.id)}</Badge>
            <Badge tone="neutral">{insuranceTypeLabel(job.insurance_type)}</Badge>
            <Badge tone="neutral">{job.status}</Badge>
            <Button
              type="button"
              variant="ghost"
              className="px-2 py-1 text-xs"
              onClick={() => setShowFullJobId((v) => !v)}
            >
              {showFullJobId ? "Hide ID" : "Show full ID"}
            </Button>
            <Button type="button" variant="secondary" onClick={startNewJob}>
              Start new job
            </Button>
          </div>
        ) : null}
      </div>

      {showFullJobId && job ? (
        <p className="rounded-lg border border-border bg-surface-muted px-3 py-2 font-mono text-xs text-muted">
          {job.id}
        </p>
      ) : null}

      <WorkflowStepper
        active={activeStep}
        completed={completedSteps}
        onSelect={setActiveStep}
      />

      {error ? (
        <Alert tone="danger" title="Action needed">
          {error}
        </Alert>
      ) : null}

      {/* Step 1 */}
      {activeStep === 1 ? (
        <Panel className="animate-fade-up">
          <div className="mb-5 border-b border-border pb-4">
            <p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent">
              Step 1 · Upload
            </p>
            <h3 className="mt-1 font-[family-name:var(--font-source-serif)] text-xl font-semibold text-navy">
              Customer documents
            </h3>
            <p className="mt-1 text-sm text-muted">
              {isVccJob
                ? "Assign a document type to each file. Required: Emirates ID, driving licence and Vehicle Clearance Certificate (VCC). Mulkiya is not needed."
                : "Assign a document type to each file. Typical set: Emirates ID, driving licence, Mulkiya front/back."}
            </p>
          </div>

          {!job ? (
            <fieldset className="mb-6">
              <legend className="text-sm font-semibold text-foreground">
                Insurance type
              </legend>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                {INSURANCE_TYPE_OPTIONS.map((option) => {
                  const selected = insuranceType === option.value;
                  return (
                    <label
                      key={option.value}
                      className={`flex cursor-pointer items-start gap-3 rounded-2xl border px-4 py-3 transition ${
                        selected
                          ? "border-accent bg-accent-soft"
                          : "border-border bg-surface hover:bg-surface-muted"
                      }`}
                    >
                      <input
                        type="radio"
                        name="insurance-type"
                        className="mt-1"
                        checked={selected}
                        onChange={() => onSelectInsuranceType(option.value)}
                      />
                      <span>
                        <span className="block text-sm font-semibold text-navy">
                          {option.label}
                        </span>
                        <span className="mt-0.5 block text-xs text-muted">
                          {option.description}
                        </span>
                      </span>
                    </label>
                  );
                })}
              </div>
              {!insuranceType ? (
                <p className="mt-2 text-xs text-warning">
                  Choose an insurance type to continue.
                </p>
              ) : null}
            </fieldset>
          ) : null}

          {!job && !insuranceType ? null : !job ? (
            <>
              <label className="block text-sm font-medium">
                Notes (optional)
                <textarea
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  rows={2}
                  maxLength={2000}
                  className={inputClass}
                  placeholder="Internal reference for this customer"
                />
              </label>

              <div className="mt-5 rounded-2xl border border-dashed border-border-strong bg-surface-muted px-4 py-8 text-center">
                <p className="text-sm font-semibold text-foreground">
                  Select documents to upload
                </p>
                <p className="mt-1 text-sm text-muted">
                  PDF, JPEG, PNG, WEBP, or TIFF · max 10 MB each
                </p>
                <label className="mt-5 inline-flex cursor-pointer">
                  <span className="rounded-lg bg-accent px-5 py-2.5 text-sm font-semibold text-white shadow-[var(--shadow-sm)] transition hover:bg-accent-hover">
                    Choose files
                  </span>
                  <input
                    type="file"
                    multiple
                    accept={ACCEPTED_EXTENSIONS}
                    className="hidden"
                    onChange={(e) => onFilesSelected(e, "initial")}
                  />
                </label>
              </div>

              <div className="mt-5 flex items-center justify-between gap-3">
                <h4 className="text-sm font-semibold text-foreground">
                  Selected files ({pending.length})
                </h4>
                <p className="text-xs text-muted">Total {formatBytes(totalBytes)}</p>
              </div>
              <div className="mt-3">
                <PendingFileList
                  pending={pending}
                  categories={uploadCategories}
                  onCategoryChange={(id, category) =>
                    updatePendingCategory(id, category, "initial")
                  }
                  onRemove={(id) => removePending(id, "initial")}
                />
              </div>

              {pending.length > 0 && !initialReadyToUpload ? (
                <p className="mt-3 text-xs text-warning">
                  Assign a document type to every file before you can upload.
                </p>
              ) : null}

              <div className="mt-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-end">
                {pending.length > 0 ? (
                  <label className="inline-flex cursor-pointer">
                    <span className="rounded-lg border border-border bg-surface px-4 py-2.5 text-sm font-semibold text-foreground transition hover:bg-surface-muted">
                      Add more files
                    </span>
                    <input
                      type="file"
                      multiple
                      accept={ACCEPTED_EXTENSIONS}
                      className="hidden"
                      onChange={(e) => onFilesSelected(e, "initial")}
                    />
                  </label>
                ) : null}
                <Button
                  type="button"
                  onClick={onCreateAndUpload}
                  disabled={submitting || !initialReadyToUpload}
                >
                  {submitting ? "Uploading…" : "Create job & upload"}
                </Button>
              </div>
            </>
          ) : (
            <>
              <Alert tone="success" title="Documents on this job">
                {job.documents.length} document
                {job.documents.length === 1 ? "" : "s"} uploaded · status{" "}
                {job.status}
              </Alert>
              {isVccJob && (job.missing_documents?.length ?? 0) > 0 ? (
                <div className="mt-3">
                  <Alert tone="warning" title="Still needed for Buy → VCC">
                    {(job.missing_documents ?? []).map(categoryLabel).join(", ")}.
                    A single image that clearly shows several documents also counts
                    once extracted.
                  </Alert>
                </div>
              ) : null}

              <ul className="mt-4 divide-y divide-border overflow-hidden rounded-xl border border-border">
                {job.documents.map((doc) => (
                  <li
                    key={doc.id}
                    className="flex flex-col gap-1 bg-surface px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div>
                      <p className="text-sm font-semibold">
                        {doc.original_filename}
                      </p>
                      <p className="text-xs text-muted">
                        {categoryLabel(doc.category)} ·{" "}
                        {formatBytes(doc.size_bytes)}
                      </p>
                    </div>
                  </li>
                ))}
              </ul>

              <div className="mt-6 rounded-2xl border border-dashed border-border bg-surface-muted p-4">
                <h4 className="text-sm font-semibold text-foreground">
                  Add more documents
                </h4>
                <p className="mt-1 text-xs text-muted">
                  Uploads stay on this job. If extraction already ran, re-extract
                  after adding files.
                </p>
                <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-sm text-muted">
                    Choose files, then set a document type for each.
                  </p>
                  <label className="inline-flex cursor-pointer">
                    <span className="rounded-lg border border-accent px-4 py-2.5 text-sm font-semibold text-accent transition hover:bg-accent hover:text-white">
                      Choose files
                    </span>
                    <input
                      type="file"
                      multiple
                      accept={ACCEPTED_EXTENSIONS}
                      className="hidden"
                      onChange={(e) => onFilesSelected(e, "more")}
                    />
                  </label>
                </div>
                <div className="mt-4 flex items-center justify-between gap-3">
                  <h5 className="text-sm font-semibold text-muted">
                    Selected ({addMorePending.length})
                  </h5>
                  <p className="text-xs text-muted">
                    Total {formatBytes(addMoreTotalBytes)}
                  </p>
                </div>
                <div className="mt-3">
                  <PendingFileList
                    pending={addMorePending}
                    categories={uploadCategories}
                    onCategoryChange={(id, category) =>
                      updatePendingCategory(id, category, "more")
                    }
                    onRemove={(id) => removePending(id, "more")}
                  />
                </div>
                {addMorePending.length > 0 && !addMoreReadyToUpload ? (
                  <p className="mt-3 text-xs text-warning">
                    Assign a document type to every file before you can upload.
                  </p>
                ) : null}
                <div className="mt-4 flex flex-col gap-3 sm:flex-row sm:justify-end">
                  {addMorePending.length > 0 ? (
                    <label className="inline-flex cursor-pointer">
                      <span className="rounded-lg border border-border bg-surface px-4 py-2 text-sm font-semibold">
                        Add more files
                      </span>
                      <input
                        type="file"
                        multiple
                        accept={ACCEPTED_EXTENSIONS}
                        className="hidden"
                        onChange={(e) => onFilesSelected(e, "more")}
                      />
                    </label>
                  ) : null}
                  <Button
                    type="button"
                    onClick={onAddMoreDocuments}
                    disabled={addingMore || !addMoreReadyToUpload}
                  >
                    {addingMore ? "Adding…" : "Upload to this job"}
                  </Button>
                </div>
              </div>

              <div className="mt-5 flex justify-end">
                <Button type="button" onClick={() => setActiveStep(2)}>
                  Continue to extract
                </Button>
              </div>
            </>
          )}
        </Panel>
      ) : null}

      {/* Step 2 */}
      {activeStep === 2 ? (
        <Panel className="animate-fade-up">
          <div className="mb-5 border-b border-border pb-4">
            <p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent">
              Step 2 · Extract
            </p>
            <h3 className="mt-1 font-[family-name:var(--font-source-serif)] text-xl font-semibold text-navy">
              Extract information
            </h3>
            <p className="mt-1 text-sm text-muted">
              Run OCR extraction on the documents in this job.
            </p>
          </div>

          {!job ? (
            <Alert tone="warning">Upload documents in Step 1 to continue.</Alert>
          ) : (
            <div className="space-y-4">
              {job.extraction_stale ? (
                <Alert tone="warning" title="Documents changed">
                  Documents were added after the last extraction. Re-run extraction
                  to refresh results. Previous values remain until then.
                </Alert>
              ) : null}
              {job.extraction_error ? (
                <Alert tone="danger" title="Extraction error">
                  {job.extraction_error}
                </Alert>
              ) : null}
              {job.extraction && !job.extraction_stale ? (
                <Alert tone="success">
                  Extraction complete. Continue to review the fields.
                </Alert>
              ) : null}

              <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() => onExtract(true)}
                  disabled={extracting || job.documents.length === 0}
                  title="Ignores cache and calls OpenAI for every extractable document"
                >
                  Force re-extract all
                </Button>
                <Button
                  type="button"
                  onClick={() => onExtract(false)}
                  disabled={extracting || job.documents.length === 0}
                  className={extracting ? "animate-pulse-soft" : ""}
                >
                  {extracting
                    ? "Extracting…"
                    : job.extraction
                      ? "Extract new / changed only"
                      : "Extract information"}
                </Button>
              </div>

              {job.extraction && !job.extraction_stale ? (
                <div className="flex justify-end">
                  <Button type="button" onClick={() => setActiveStep(3)}>
                    Continue to review
                  </Button>
                </div>
              ) : null}
            </div>
          )}
        </Panel>
      ) : null}

      {/* Step 3 */}
      {activeStep === 3 ? (
        <div className="animate-fade-up">
          {job?.extraction ? (
            <ReviewEditor
              job={job}
              onJobUpdated={handleJobUpdated}
              onError={setError}
            />
          ) : (
            <Panel>
              <div className="mb-4 border-b border-border pb-4">
                <p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent">
                  Step 3 · Review
                </p>
                <h3 className="mt-1 font-[family-name:var(--font-source-serif)] text-xl font-semibold text-navy">
                  Review information
                </h3>
              </div>
              <Alert tone="warning">
                No extraction results yet. Complete Step 2 first.
              </Alert>
            </Panel>
          )}
        </div>
      ) : null}

      {/* Step 4 */}
      {activeStep === 4 ? (
        <Panel className="animate-fade-up">
          <div className="mb-5 border-b border-border pb-4">
            <p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent">
              Step 4 · Quotation
            </p>
            <h3 className="mt-1 font-[family-name:var(--font-source-serif)] text-xl font-semibold text-navy">
              Validate & generate quotation
            </h3>
            <p className="mt-1 text-sm text-muted">
              {planLabelFor(activeType)} on Fidelity United · never pays or
              issues a policy
            </p>
          </div>

          <div className="rounded-2xl border border-border bg-surface-muted p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="text-base font-semibold text-navy">Fidelity United</p>
                <p className="mt-1 text-sm text-muted">
                  Validate case data, then run Generate Quotation in Chromium.
                </p>
              </div>
              <Badge tone="accent">{isVccJob ? "VCC · Comprehensive NHV" : "TPL"}</Badge>
            </div>


            <div className="mt-5 grid gap-2 sm:grid-cols-2">
              <Button
                type="button"
                variant="secondary"
                onClick={onValidateInformation}
                disabled={
                  dryRunning ||
                  quoteRunning ||
                  !job ||
                  job.review?.status !== "confirmed"
                }
              >
                {dryRunning ? "Validating…" : "Validate Information (Dry Run)"}
              </Button>
              <Button
                type="button"
                onClick={() => onGenerateQuotation()}
                disabled={
                  dryRunning ||
                  quoteRunning ||
                  !job ||
                  job.review?.status !== "confirmed"
                }
                className={quoteRunning ? "animate-pulse-soft" : ""}
              >
                {quoteRunning ? "Working in portal…" : "Generate Quotation"}
              </Button>
            </div>

            {job && job.review?.status !== "confirmed" ? (
              <p className="mt-3 text-xs text-muted">
                Confirm the review in Step 3 before validating or generating a
                quotation.
              </p>
            ) : null}
          </div>

          {quoteRunning || needsHumanAttention ? (
            <div className="mt-4">
              <Alert tone="warning" title="Operator attention may be required">
                {quoteRunning
                  ? "Chromium is open for Generate Quotation. Leave the window open. You may need to answer Vehicle Modified (Yes/No) and complete Save As for the PDF."
                  : "Check the portal window and the messages below for any human steps."}
              </Alert>
            </div>
          ) : null}

          <ApprovalPrompt active={quoteRunning} />
          {job ? <LiveBrowserPanel jobId={job.id} active={quoteRunning} /> : null}

          {dryRunResult ? (
            <div className="mt-4 space-y-3 rounded-2xl border border-border bg-surface p-4 text-sm">
              <p className="font-semibold text-navy">Validation result</p>
              <Alert
                tone={
                  dryRunResult.validation.ready_for_live_automation
                    ? "success"
                    : "warning"
                }
              >
                {dryRunResult.validation.ready_for_live_automation
                  ? "Ready to generate a quotation."
                  : "Not ready yet — resolve the items below first."}
              </Alert>
              {dryRunResult.validation.blockers.length > 0 ? (
                <ul className="list-disc space-y-1 pl-5 text-danger">
                  {dryRunResult.validation.blockers.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              ) : null}
              {dryRunResult.validation.missing_required.length > 0 ? (
                <div>
                  <p className="text-xs font-semibold uppercase tracking-wide text-muted">
                    Missing required
                  </p>
                  <ul className="mt-1 list-disc space-y-1 pl-5 text-muted">
                    {dryRunResult.validation.missing_required.map((f) => (
                      <li key={f.mapping_id}>{f.portal_field_intent}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
              {dryRunResult.validation.warnings.length > 0 ? (
                <ul className="list-disc space-y-1 pl-5 text-xs text-muted">
                  {dryRunResult.validation.warnings.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}

          {quoteResult ? (
            <div className="mt-4 space-y-3 rounded-2xl border border-border bg-surface p-4 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-semibold text-navy">Quotation progress</p>
                <Badge tone={quoteResult.success ? "success" : "warning"}>
                  {quoteResult.success
                    ? "Success"
                    : humanProgressLabel(quoteResult.stopped_at)}
                </Badge>
              </div>

              {quoteResult.progress.length > 0 ? (
                <ol className="space-y-2">
                  {quoteResult.progress.map((step, index) => (
                    <li
                      key={step}
                      className="flex items-start gap-3 rounded-lg border border-border bg-surface-muted px-3 py-2"
                    >
                      <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-navy text-[10px] font-bold text-white">
                        {index + 1}
                      </span>
                      <span className="text-muted">{humanProgressLabel(step)}</span>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="text-muted">
                  {quoteResult.success
                    ? "Completed."
                    : `Stopped: ${humanProgressLabel(quoteResult.stopped_at)}`}
                </p>
              )}

              {quoteResult.outcome === "referred" ? (
                <Alert tone="warning" title="Referral — not submitted">
                  Fidelity flagged this quotation for review. Nothing was
                  submitted automatically; the premium is hidden by the portal
                  and no PDF is available.
                  {(quoteResult.referral_reasons ?? []).length > 0 ? (
                    <ul className="mt-2 list-disc space-y-1 pl-5 text-xs">
                      {(quoteResult.referral_reasons ?? []).map((reason) => (
                        <li key={reason}>{reason}</li>
                      ))}
                    </ul>
                  ) : null}
                </Alert>
              ) : null}

              {(quoteResult.plan_selected ||
                quoteResult.net_to_pay ||
                quoteResult.quotation_reference) && (
                <div className="rounded-xl border border-border bg-surface-muted px-4 py-3">
                  <p className="font-medium text-foreground">
                    Plan: {quoteResult.plan_label}
                    {quoteResult.plan_selected ? "" : " (not selected)"}
                  </p>
                  {quoteResult.quotation_reference ? (
                    <p className="mt-1 text-muted">
                      Quotation reference: {quoteResult.quotation_reference}
                    </p>
                  ) : null}
                  {quoteResult.net_to_pay ? (
                    <p className="mt-1 text-lg font-semibold text-navy">
                      Premium (AED + VAT): {quoteResult.net_to_pay}
                    </p>
                  ) : null}
                  {quoteResult.quotation_status ? (
                    <p className="mt-1 text-muted">
                      Status: {quoteResult.quotation_status}
                    </p>
                  ) : null}
                </div>
              )}

              {quoteResult.blockers.length > 0 ? (
                <Alert tone="danger" title="Blocked">
                  <ul className="list-disc space-y-1 pl-5">
                    {quoteResult.blockers.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </Alert>
              ) : null}
              {quoteResult.errors.length > 0 ? (
                <Alert tone="danger" title="Errors">
                  <ul className="list-disc space-y-1 pl-5">
                    {quoteResult.errors.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </Alert>
              ) : null}
              {quoteResult.warnings.length > 0 ? (
                <Alert tone="warning" title="Warnings">
                  <ul className="list-disc space-y-1 pl-5 text-xs">
                    {quoteResult.warnings.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                </Alert>
              ) : null}

              {quoteResult.pdf_available && quoteResult.pdf_relative_path ? (
                <div className="space-y-2 rounded-xl border border-emerald-200 bg-success-soft px-4 py-3 text-emerald-950">
                  <p className="font-medium">
                    Quotation PDF is ready. Choose the file name and folder on
                    your PC (Save As).
                  </p>
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={onDownloadQuotePdf}
                  >
                    Save quotation PDF…
                  </Button>
                </div>
              ) : null}
            </div>
          ) : null}
        </Panel>
      ) : null}
    </div>
  );
}
