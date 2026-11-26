"use client";

import {
  Alert,
  Badge,
  Button,
  FieldLabel,
  Panel,
  inputClass,
  selectClass,
} from "@/components/ui/primitives";
import { confirmReview, saveReview } from "@/lib/api";
import {
  CUSTOMER_KEYS,
  ExtractionResult,
  FIELD_LABELS,
  FieldProvenance,
  FieldReason,
  EMIRATES_TO_REGISTER_OPTIONS,
  Job,
  LICENCE_KEYS,
  ReviewConflict,
  ReviewPayload,
  VCC_KEYS,
  VCC_PORTAL_REQUIRED_DRIVING_LICENCE,
  VCC_VEHICLE_KEYS,
  VEHICLE_KEYS,
  emptyAdditional,
  payloadFromExtraction,
  planLabelFor,
  sharedRequiredFieldsFor,
} from "@/lib/types";
import { useEffect, useMemo, useState } from "react";

type ReviewSection = "customer" | "driving_licence" | "vehicle" | "vcc";

function reasonFromMeta(meta?: FieldProvenance): FieldReason {
  if (meta?.reason) return meta.reason;
  if (meta?.issue === "uncertain" || meta?.issue === "conflict") {
    return "needs_verification";
  }
  if (meta?.issue === "missing") return "not_extracted";
  return "ok";
}

function reasonBadge(reason: FieldReason): string | null {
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

function fieldClass(reason: FieldReason, requiredMissing: boolean): string {
  if (requiredMissing) return "border-red-300 bg-danger-soft";
  switch (reason) {
    case "needs_verification":
      return "border-amber-300 bg-warning-soft";
    case "document_not_uploaded":
      return "border-border bg-surface-muted";
    case "not_extracted":
      return "border-orange-200 bg-orange-50";
    default:
      return "border-border bg-surface-muted";
  }
}

function getValue(
  payload: ReviewPayload,
  section: ReviewSection,
  key: string,
): string {
  const group = (payload[section] ?? {}) as Record<string, string | null>;
  return group[key] ?? "";
}

function setValue(
  payload: ReviewPayload,
  section: ReviewSection,
  key: string,
  value: string,
): ReviewPayload {
  return {
    ...payload,
    [section]: {
      ...payload[section],
      [key]: value.trim() ? value : null,
    },
  };
}

function sectionForField(
  field: string,
): ReviewSection {
  if (CUSTOMER_KEYS.includes(field as (typeof CUSTOMER_KEYS)[number])) {
    return "customer";
  }
  if (LICENCE_KEYS.includes(field as (typeof LICENCE_KEYS)[number])) {
    return "driving_licence";
  }
  if (VCC_KEYS.includes(field as (typeof VCC_KEYS)[number])) {
    return "vcc";
  }
  return "vehicle";
}

function conflictNeedsResolution(
  conflict: ReviewConflict,
  payload: ReviewPayload,
  acks: Set<string>,
): boolean {
  const acknowledged = acks.has(conflict.field) || conflict.acknowledged;
  const section = sectionForField(conflict.field);
  const value = getValue(payload, section, conflict.field).trim();
  if (conflict.kind === "source_conflict" && conflict.critical) {
    return !acknowledged || !value;
  }
  return !acknowledged;
}

export function ReviewEditor({
  job,
  onJobUpdated,
  onError,
}: {
  job: Job;
  onJobUpdated: (job: Job) => void;
  onError: (message: string | null) => void;
}) {
  const extraction = job.extraction as ExtractionResult;
  const metaByField = useMemo(
    () => Object.fromEntries(extraction.fields.map((f) => [f.field, f])),
    [extraction.fields],
  );

  const [payload, setPayload] = useState<ReviewPayload>(() =>
    job.review?.payload || payloadFromExtraction(extraction),
  );
  const [acks, setAcks] = useState<Set<string>>(
    () =>
      new Set(
        (job.review?.conflicts || [])
          .filter((c) => c.acknowledged)
          .map((c) => c.field),
      ),
  );
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [localMessage, setLocalMessage] = useState<string | null>(null);

  useEffect(() => {
    if (job.review?.payload) {
      setPayload(job.review.payload);
      setAcks(
        new Set(
          job.review.conflicts.filter((c) => c.acknowledged).map((c) => c.field),
        ),
      );
    } else if (job.extraction) {
      setPayload(payloadFromExtraction(job.extraction));
    }
    // Sync when server review/extraction identity changes, not on every keystroke.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.id, job.review?.updated_at, job.extraction?.extracted_at]);

  const conflicts: ReviewConflict[] = job.review?.conflicts || [];
  const isVcc = job.insurance_type === "buy_vcc";
  const requiredFields = sharedRequiredFieldsFor(job.insurance_type);
  const emirateMissing =
    isVcc &&
    !EMIRATES_TO_REGISTER_OPTIONS.includes(
      (payload.additional?.registration_region ??
        "") as (typeof EMIRATES_TO_REGISTER_OPTIONS)[number],
    );
  const requiredMissing: string[] = [
    ...requiredFields.filter((field) => {
      const section = sectionForField(field);
      return !getValue(payload, section, field).trim();
    }),
    ...(emirateMissing ? ["emirates_to_register"] : []),
  ];
  const unresolvedConflicts = conflicts.filter((c) =>
    conflictNeedsResolution(c, payload, acks),
  );

  function acknowledgeField(field: string) {
    setAcks((prev) => {
      const next = new Set(prev);
      next.add(field);
      return next;
    });
  }

  function selectCandidate(
    field: string,
    section: ReviewSection,
    value: string,
  ) {
    setPayload(setValue(payload, section, field, value));
    acknowledgeField(field);
  }

  async function handleSave() {
    onError(null);
    setLocalMessage(null);
    setSaving(true);
    try {
      const updated = await saveReview(job.id, payload, Array.from(acks));
      onJobUpdated(updated);
      setLocalMessage("Draft saved. You can continue later.");
    } catch (err) {
      onError(err instanceof Error ? err.message : "Failed to save draft");
    } finally {
      setSaving(false);
    }
  }

  async function handleConfirm() {
    onError(null);
    setLocalMessage(null);
    setConfirming(true);
    try {
      const updated = await confirmReview(job.id, payload, Array.from(acks));
      onJobUpdated(updated);
      setLocalMessage("Information confirmed for this job.");
    } catch (err) {
      onError(err instanceof Error ? err.message : "Confirmation failed");
    } finally {
      setConfirming(false);
    }
  }

  function renderConflictPanel(
    key: string,
    section: ReviewSection,
    conflict: ReviewConflict,
  ) {
    const current = getValue(payload, section, key);
    const isSource = conflict.kind === "source_conflict";
    const candidates = conflict.candidates || [];

    return (
      <div className="mt-2 rounded-xl border border-amber-300 bg-white/90 p-3 text-xs shadow-[var(--shadow-sm)]">
        {isSource ? (
          <>
            <p className="font-semibold text-warning">
              Human attention · OCR conflict — choose the correct value or enter
              a verified correction.
            </p>
            <div className="mt-2 space-y-1.5">
              {candidates.map((candidate, index) => {
                const selected = current === candidate.value;
                return (
                  <label
                    key={`${candidate.source_document_id || "c"}-${index}`}
                    className="flex cursor-pointer items-start gap-2 rounded-lg border border-border bg-surface px-2.5 py-2"
                  >
                    <input
                      type="radio"
                      name={`conflict-${key}`}
                      checked={selected}
                      onChange={() =>
                        selectCandidate(key, section, candidate.value)
                      }
                    />
                    <span>
                      <span className="font-semibold">{candidate.value}</span>
                      {candidate.source_label ? (
                        <span className="mt-0.5 block text-[11px] text-muted">
                          Source: {candidate.source_label}
                          {candidate.source_document_id
                            ? ` (${candidate.source_document_id.slice(0, 8)}…)`
                            : ""}
                        </span>
                      ) : null}
                    </span>
                  </label>
                );
              })}
            </div>
            <p className="mt-2 text-[11px] text-muted">
              Or type a verified correction in the field above, then confirm you
              reviewed it.
            </p>
          </>
        ) : (
          <p>
            Extraction now suggests:{" "}
            <strong>{conflict.extracted_value || "—"}</strong>
            {conflict.extracted_value ? (
              <button
                type="button"
                className="ml-2 font-semibold text-accent underline"
                onClick={() =>
                  selectCandidate(key, section, conflict.extracted_value || "")
                }
              >
                Use extracted
              </button>
            ) : null}
          </p>
        )}
        <label className="mt-2 flex items-center gap-2">
          <input
            type="checkbox"
            checked={acks.has(key) || conflict.acknowledged}
            onChange={(e) => {
              setAcks((prev) => {
                const next = new Set(prev);
                if (e.target.checked) next.add(key);
                else next.delete(key);
                return next;
              });
            }}
          />
          I reviewed this conflict and kept / corrected the value
        </label>
      </div>
    );
  }

  function renderSection(
    title: string,
    section: ReviewSection,
    keys: readonly string[],
  ) {
    return (
      <div>
        <h4 className="text-sm font-semibold tracking-tight text-navy">{title}</h4>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          {keys.map((key) => {
            const meta = metaByField[key];
            const reason = reasonFromMeta(meta);
            const badge = reasonBadge(reason);
            const isRequired =
              requiredFields.includes(key) ||
              (isVcc &&
                (VCC_PORTAL_REQUIRED_DRIVING_LICENCE as readonly string[]).includes(
                  key,
                ));
            const missingRequired =
              isRequired && !getValue(payload, section, key).trim();
            const conflict = conflicts.find((c) => c.field === key);
            return (
              <label
                key={key}
                className={`rounded-xl border px-3 py-2.5 ${fieldClass(reason, missingRequired)}`}
              >
                <FieldLabel
                  hint={
                    badge ? (
                      <Badge
                        tone={
                          reason === "needs_verification" ? "warning" : "neutral"
                        }
                      >
                        {badge}
                      </Badge>
                    ) : null
                  }
                >
                  {FIELD_LABELS[key] || key}
                  {isRequired ? " *" : ""}
                </FieldLabel>
                <input
                  value={getValue(payload, section, key)}
                  onChange={(e) =>
                    setPayload(setValue(payload, section, key, e.target.value))
                  }
                  className={inputClass}
                />
                {meta?.issue_detail && reason !== "ok" ? (
                  <p className="mt-1 text-xs text-muted">{meta.issue_detail}</p>
                ) : null}
                {conflict ? renderConflictPanel(key, section, conflict) : null}
              </label>
            );
          })}
        </div>
      </div>
    );
  }

  const additional = { ...emptyAdditional(), ...(payload.additional || {}) };

  return (
    <Panel>
      <div className="mb-5 border-b border-border pb-4">
        <p className="text-xs font-semibold uppercase tracking-[0.14em] text-accent">
          Step 3 · Review
        </p>
        <h2 className="mt-1 font-[family-name:var(--font-source-serif)] text-xl font-semibold text-navy">
          Review information
        </h2>
        <p className="mt-1 text-sm text-muted">
          Correct extracted values, complete missing fields, then save a draft or
          confirm for quotation.
        </p>
      </div>

      {job.extraction_stale ? (
        <div className="mb-4">
          <Alert tone="warning" title="Documents changed after extraction">
            Re-run extraction before confirming. Manual corrections are preserved.
          </Alert>
        </div>
      ) : null}

      {job.review?.status === "confirmed" ? (
        <div className="mb-4">
          <Alert tone="success" title="Review confirmed">
            {job.review.confirmed_at
              ? `Confirmed on ${new Date(job.review.confirmed_at).toLocaleString()}. `
              : ""}
            Saving again returns the case to draft.
          </Alert>
        </div>
      ) : null}

      {unresolvedConflicts.length > 0 ? (
        <div className="mb-4">
          <Alert tone="warning" title="Resolve conflicts before confirmation">
            {unresolvedConflicts
              .map((c) => FIELD_LABELS[c.field] || c.field)
              .join(", ")}
          </Alert>
        </div>
      ) : null}

      <div className="space-y-8">
        {renderSection("Customer", "customer", CUSTOMER_KEYS)}
        {renderSection("Driving licence", "driving_licence", LICENCE_KEYS)}
        {isVcc ? (
          <>
            {renderSection(
              "Vehicle Clearance Certificate (VCC)",
              "vcc",
              VCC_KEYS,
            )}
            {renderSection("Vehicle (from VCC)", "vehicle", VCC_VEHICLE_KEYS)}
          </>
        ) : (
          renderSection("Vehicle", "vehicle", VEHICLE_KEYS)
        )}

        <div className="rounded-2xl border border-border bg-surface-muted/60 p-4 sm:p-5">
          <h4 className="text-sm font-semibold tracking-tight text-navy">
            Additional insurance information
          </h4>
          <p className="mt-1 text-xs text-muted">
            {isVcc
              ? "Emirates to register is required. Years without claim, phone, email and gender are needed by Fidelity. Nothing is chosen for you."
              : "Optional for shared confirmation. Dry-run reports which values each portal still needs. Nothing is auto-selected for coverage."}
          </p>
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            {(
              [
                ["phone", "tel"],
                ["email", "email"],
                ["first_name", "text"],
                ["last_name", "text"],
                ["mileage", "text"],
                ["vehicle_value", "text"],
                ...(isVcc ? [] : ([["registration_region", "text"]] as const)),
                ["gcc_specification", "text"],
                ["uae_driving_experience", "text"],
                ["home_country_driving_experience", "text"],
                ["vehicle_variant", "text"],
              ] as const
            ).map(([key, type]) => (
              <label
                key={key}
                className="rounded-xl border border-border bg-surface px-3 py-2.5"
              >
                <FieldLabel>{FIELD_LABELS[key]}</FieldLabel>
                <input
                  type={type}
                  value={additional[key] ?? ""}
                  onChange={(e) =>
                    setPayload({
                      ...payload,
                      additional: {
                        ...additional,
                        [key]: e.target.value.trim() ? e.target.value : null,
                        ...(key === "first_name" || key === "last_name"
                          ? { name_parts_verified: false }
                          : {}),
                      },
                    })
                  }
                  className={inputClass}
                />
                {key === "first_name" || key === "last_name" ? (
                  <p className="mt-1 text-[11px] text-muted">
                    Suggested from full name when empty — not verified until you
                    confirm below.
                  </p>
                ) : null}
              </label>
            ))}

            {isVcc ? (
              <>
                <label
                  className={`rounded-xl border px-3 py-2.5 ${
                    emirateMissing
                      ? "border-red-300 bg-danger-soft"
                      : "border-border bg-surface"
                  }`}
                >
                  <FieldLabel>{FIELD_LABELS.emirates_to_register} *</FieldLabel>
                  <select
                    value={additional.registration_region ?? ""}
                    onChange={(e) =>
                      setPayload({
                        ...payload,
                        additional: {
                          ...additional,
                          registration_region: e.target.value || null,
                        },
                      })
                    }
                    className={selectClass}
                  >
                    <option value="">Select emirate</option>
                    {EMIRATES_TO_REGISTER_OPTIONS.map((emirate) => (
                      <option key={emirate} value={emirate}>
                        {emirate}
                      </option>
                    ))}
                  </select>
                  <p className="mt-1 text-[11px] text-muted">
                    Chosen by you — never inferred from documents. Dubai also
                    needs the licence Traffic Code.
                  </p>
                </label>

                <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
                  <FieldLabel>{FIELD_LABELS.first_registration_date} *</FieldLabel>
                  <input
                    type="text"
                    value={additional.first_registration_date ?? ""}
                    onChange={(e) =>
                      setPayload({
                        ...payload,
                        additional: {
                          ...additional,
                          first_registration_date: e.target.value.trim()
                            ? e.target.value
                            : null,
                        },
                      })
                    }
                    placeholder="DD/MM/YYYY"
                    className={inputClass}
                  />
                </label>

                <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
                  <FieldLabel>{FIELD_LABELS.agency_repair}</FieldLabel>
                  <select
                    value={additional.agency_repair ?? ""}
                    onChange={(e) =>
                      setPayload({
                        ...payload,
                        additional: {
                          ...additional,
                          agency_repair: e.target.value || null,
                        },
                      })
                    }
                    className={selectClass}
                  >
                    <option value="">Portal decides</option>
                    <option value="yes">Yes</option>
                    <option value="no">No</option>
                  </select>
                  <p className="mt-1 text-[11px] text-muted">
                    The portal sets this from the first registration date. Only
                    used if it leaves it empty.
                  </p>
                </label>

                <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
                  <FieldLabel>{FIELD_LABELS.has_valid_insurance} *</FieldLabel>
                  <select
                    value={additional.has_valid_insurance ?? ""}
                    onChange={(e) =>
                      setPayload({
                        ...payload,
                        additional: {
                          ...additional,
                          has_valid_insurance: e.target.value || null,
                        },
                      })
                    }
                    className={selectClass}
                  >
                    <option value="">Select</option>
                    <option value="yes">Yes</option>
                    <option value="no">No</option>
                  </select>
                </label>

                <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
                  <FieldLabel>{FIELD_LABELS.previous_policy_type} *</FieldLabel>
                  <select
                    value={additional.previous_policy_type ?? ""}
                    onChange={(e) =>
                      setPayload({
                        ...payload,
                        additional: {
                          ...additional,
                          previous_policy_type: e.target.value || null,
                        },
                      })
                    }
                    className={selectClass}
                  >
                    <option value="">Select</option>
                    <option value="Motor Comprehensive">Motor Comprehensive</option>
                    <option value="Motor Third Party Liability">
                      Motor Third Party Liability
                    </option>
                  </select>
                </label>
              </>
            ) : null}

            <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
              <FieldLabel>{FIELD_LABELS.gender}</FieldLabel>
              <select
                value={additional.gender ?? ""}
                onChange={(e) =>
                  setPayload({
                    ...payload,
                    additional: {
                      ...additional,
                      gender: e.target.value || null,
                    },
                  })
                }
                className={selectClass}
              >
                <option value="">Not set</option>
                <option value="male">Male</option>
                <option value="female">Female</option>
                <option value="other">Other</option>
              </select>
            </label>

            <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
              <FieldLabel>{FIELD_LABELS.policyholder_type}</FieldLabel>
              <select
                value={additional.policyholder_type ?? ""}
                onChange={(e) =>
                  setPayload({
                    ...payload,
                    additional: {
                      ...additional,
                      policyholder_type: e.target.value || null,
                    },
                  })
                }
                className={selectClass}
              >
                <option value="">Not set</option>
                <option value="individual">Individual</option>
                <option value="corporate">Corporate</option>
              </select>
            </label>

            <label className="flex items-start gap-2 rounded-xl border border-amber-200 bg-warning-soft px-3 py-2.5 sm:col-span-2">
              <input
                type="checkbox"
                className="mt-0.5"
                checked={Boolean(additional.name_parts_verified)}
                disabled={!additional.first_name || !additional.last_name}
                onChange={(e) =>
                  setPayload({
                    ...payload,
                    additional: {
                      ...additional,
                      name_parts_verified: e.target.checked,
                    },
                  })
                }
              />
              <span className="text-xs text-foreground">
                I verified first and last name for insurer use (required before
                Sukoon live automation; suggested splits are not trusted).
              </span>
            </label>

            <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
              <FieldLabel>
                {FIELD_LABELS.years_without_claim}
                {isVcc ? " *" : ""}
              </FieldLabel>
              <input
                type="text"
                inputMode="numeric"
                value={additional.years_without_claim ?? ""}
                onChange={(e) =>
                  setPayload({
                    ...payload,
                    additional: {
                      ...additional,
                      years_without_claim: e.target.value.trim()
                        ? e.target.value.trim()
                        : null,
                    },
                  })
                }
                placeholder="Operator-verified only"
                className={inputClass}
              />
            </label>

        <label className="rounded-xl border border-border bg-surface px-3 py-2.5">
          <FieldLabel>Vehicle modified</FieldLabel>
          <select
            value={
              /^(yes|no)$/i.test(additional.vehicle_modifications ?? "")
                ? (additional.vehicle_modifications ?? "").toLowerCase()
                : ""
            }
            onChange={(e) =>
              setPayload({
                ...payload,
                additional: {
                  ...additional,
                  vehicle_modifications: e.target.value || null,
                },
              })
            }
            className={selectClass}
          >
            <option value="">I will choose in the portal</option>
            <option value="yes">Yes</option>
            <option value="no">No</option>
          </select>
          <p className="mt-1 text-[11px] text-muted">
            Only an explicit Yes/No is applied; otherwise the portal asks
            you to choose.
          </p>
        </label>

            <div className="rounded-xl border border-border bg-surface-muted px-3 py-2.5 sm:col-span-2">
              <FieldLabel>Coverage</FieldLabel>
              <p className="mt-1 text-sm font-medium text-navy">
                {planLabelFor(job.insurance_type)}
              </p>
              <p className="mt-1 text-[11px] text-muted">
                Selected automatically. Buy → VCC uses Motor Comprehensive
                Non-High Value; Renewal uses Motor Third Party Liability.
              </p>
            </div>
          </div>
        </div>
      </div>

      {requiredMissing.length > 0 ? (
        <p className="mt-4 text-xs text-muted">
          Shared required fields still empty:{" "}
          {requiredMissing.map((f) => FIELD_LABELS[f] || f).join(", ")}
        </p>
      ) : null}

      {localMessage ? (
        <div className="mt-4">
          <Alert tone="success">{localMessage}</Alert>
        </div>
      ) : null}

      <div className="sticky bottom-3 z-10 mt-6 flex flex-col gap-2 rounded-2xl border border-border bg-surface/95 p-3 shadow-[var(--shadow-md)] backdrop-blur sm:flex-row sm:justify-end">
        <Button
          type="button"
          variant="secondary"
          onClick={handleSave}
          disabled={saving || confirming}
        >
          {saving ? "Saving…" : "Save draft"}
        </Button>
        <Button
          type="button"
          onClick={handleConfirm}
          disabled={
            saving ||
            confirming ||
            Boolean(job.extraction_stale) ||
            unresolvedConflicts.length > 0 ||
            emirateMissing
          }
        >
          {confirming ? "Confirming…" : "Confirm information"}
        </Button>
      </div>
    </Panel>
  );
}
