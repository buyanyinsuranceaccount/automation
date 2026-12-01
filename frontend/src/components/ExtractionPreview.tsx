"use client";

import {
  CATEGORY_DISPLAY_LABELS,
  DocumentCategory,
  ExtractionResult,
  FIELD_LABELS,
  FieldIssue,
  FieldReason,
} from "@/lib/types";

const CUSTOMER_KEYS = [
  "name_en",
  "name_ar",
  "emirates_id_number",
  "date_of_birth",
  "nationality",
  "id_expiry",
  "gender",
] as const;

const LICENCE_KEYS = [
  "licence_number",
  "licence_issue_date",
  "licence_expiry_date",
  "licence_place_of_issue",
  "licence_issuing_authority",
  "licence_traffic_code",
] as const;

const VEHICLE_KEYS = [
  "vehicle_owner",
  "plate_raw",
  "plate_number",
  "plate_code",
  "registration_place",
  "chassis_number",
  "vehicle_make",
  "vehicle_model",
  "manufacturing_year",
  "registration_date",
  "traffic_file_number",
] as const;

// Only the name fields (backend-flagged) show "Needs verification". A value that
// was not read is simply blank: no highlight and no message.
function reasonFromField(
  issue: FieldIssue,
  reason?: FieldReason,
): FieldReason {
  if (reason === "not_extracted") return "ok";
  if (reason) return reason;
  return "ok";
}

function reasonLabel(reason: FieldReason): string | null {
  switch (reason) {
    case "document_not_uploaded":
      return "Document not uploaded";
    case "not_extracted":
      return "Not extracted";
    case "manual_input_required":
      return "Manual input required";
    case "needs_verification":
      return "Needs verification";
    default:
      return null;
  }
}

function reasonClass(reason: FieldReason): string {
  switch (reason) {
    case "needs_verification":
      return "border-amber-300 bg-amber-50";
    case "document_not_uploaded":
      return "border-slate-200 bg-slate-50";
    case "not_extracted":
      return "border-orange-200 bg-orange-50";
    case "manual_input_required":
      return "border-sky-200 bg-sky-50";
    default:
      return "border-border bg-surface";
  }
}

function categoryLabel(category: DocumentCategory | null | undefined): string {
  if (!category) return "";
  return CATEGORY_DISPLAY_LABELS[category] || category.replaceAll("_", " ");
}

function FieldGrid({
  title,
  keys,
  extraction,
}: {
  title: string;
  keys: readonly string[];
  extraction: ExtractionResult;
}) {
  const byField = Object.fromEntries(extraction.fields.map((f) => [f.field, f]));

  return (
    <div>
      <h4 className="text-sm font-semibold uppercase tracking-wide text-muted">
        {title}
      </h4>
      <dl className="mt-3 grid gap-3 sm:grid-cols-2">
        {keys.map((key) => {
          const meta = byField[key];
          const issue = meta?.issue || "missing";
          const reason = reasonFromField(issue, meta?.reason);
          const value = meta?.value ?? null;
          const badge = reasonLabel(reason);
          return (
            <div
              key={key}
              className={`rounded-md border px-3 py-2 ${reasonClass(reason)}`}
            >
              <div className="flex items-start justify-between gap-2">
                <dt className="text-xs font-medium text-muted">
                  {FIELD_LABELS[key] || key}
                </dt>
                {badge ? (
                  <span className="rounded bg-white/80 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-foreground">
                    {badge}
                  </span>
                ) : null}
              </div>
              <dd className="mt-1 break-words text-sm font-medium text-foreground">
                {value || "—"}
              </dd>
              {meta?.issue_detail && reason !== "ok" ? (
                <p className="mt-1 text-xs text-muted">{meta.issue_detail}</p>
              ) : null}
              {meta?.source_category ? (
                <p className="mt-1 text-[11px] text-muted">
                  Source: {categoryLabel(meta.source_category)}
                </p>
              ) : null}
            </div>
          );
        })}
      </dl>
    </div>
  );
}

export function ExtractionPreview({
  extraction,
  stale = false,
}: {
  extraction: ExtractionResult;
  stale?: boolean;
}) {
  const counts = extraction.fields.reduce(
    (acc, field) => {
      const reason = reasonFromField(field.issue, field.reason);
      if (reason !== "ok") acc[reason] = (acc[reason] || 0) + 1;
      return acc;
    },
    {} as Record<string, number>,
  );

  return (
    <section className="rounded-xl border border-border bg-surface p-6 shadow-sm">
      <div className="flex flex-col gap-1 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h3 className="font-[family-name:var(--font-source-serif)] text-xl font-semibold">
            Step 3 — Review information
          </h3>
          <p className="mt-1 text-sm text-muted">
            Read-only preview. Editable corrections arrive in Phase 3.
          </p>
        </div>
        <p className="text-xs text-muted">
          Model: {extraction.model} ·{" "}
          {new Date(extraction.extracted_at).toLocaleString()}
        </p>
      </div>

      {stale ? (
        <div className="mt-4 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-foreground">
          Documents changed after this extraction. Previous results are shown below —
          run extraction again to refresh them.
        </div>
      ) : null}

      <div className="mt-4 grid gap-2 text-sm text-muted sm:grid-cols-2">
        {counts.document_not_uploaded ? (
          <p>
            <strong className="text-foreground">{counts.document_not_uploaded}</strong>{" "}
            missing because the source document was not uploaded
          </p>
        ) : null}
        {counts.not_extracted ? (
          <p>
            <strong className="text-foreground">{counts.not_extracted}</strong> present
            on a document but not extracted
          </p>
        ) : null}
        {counts.needs_verification ? (
          <p>
            <strong className="text-foreground">{counts.needs_verification}</strong> need
            verification (uncertain or conflicting)
          </p>
        ) : null}
        {counts.manual_input_required ? (
          <p>
            <strong className="text-foreground">{counts.manual_input_required}</strong>{" "}
            normally require manual input
          </p>
        ) : null}
      </div>

      <div className="mt-6 space-y-8">
        <FieldGrid title="Customer" keys={CUSTOMER_KEYS} extraction={extraction} />
        <FieldGrid
          title="Driving licence"
          keys={LICENCE_KEYS}
          extraction={extraction}
        />
        <FieldGrid title="Vehicle" keys={VEHICLE_KEYS} extraction={extraction} />
      </div>
    </section>
  );
}
