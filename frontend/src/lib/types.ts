export type DocumentCategory =
  | "emirates_id"
  | "driving_licence"
  | "mulkiya"
  | "mulkiya_front"
  | "mulkiya_back"
  | "vcc"
  | "other";

/** Workflow chosen before document upload. */
export type InsuranceType = "renewal" | "buy_vcc";

export const INSURANCE_TYPE_OPTIONS: {
  value: InsuranceType;
  label: string;
  description: string;
}[] = [
  {
    value: "renewal",
    label: "Renew My Own Vehicle Insurance",
    description: "Emirates ID, driving licence and Mulkiya.",
  },
  {
    value: "buy_vcc",
    label: "Buy Insurance for a New or Used Car",
    description: "Vehicle Clearance Certificate (VCC), Emirates ID, Driving Licence.",
  },
];

export function insuranceTypeLabel(type: InsuranceType | undefined): string {
  return (
    INSURANCE_TYPE_OPTIONS.find((o) => o.value === (type ?? "renewal"))?.label ??
    "Renewal"
  );
}

/** Plan the portal run selects automatically for each workflow. */
export function planLabelFor(type: InsuranceType | undefined): string {
  return type === "buy_vcc"
    ? "Motor Comprehensive Non-High Value"
    : "Motor Third Party Liability";
}

export type JobStatus =
  | "created"
  | "uploaded"
  | "extracting"
  | "review"
  | "queued"
  | "automating"
  | "needs_action"
  | "quoted"
  | "failed";

export type FieldIssue = "none" | "missing" | "uncertain" | "conflict";

export type FieldReason =
  | "ok"
  | "document_not_uploaded"
  | "not_extracted"
  | "manual_input_required"
  | "needs_verification";

export interface DocumentItem {
  id: string;
  job_id: string;
  category: DocumentCategory;
  original_filename: string;
  content_type: string;
  size_bytes: number;
  created_at: string;
}

export interface FieldProvenance {
  field: string;
  value: string | null;
  source_document_id: string | null;
  source_category: DocumentCategory | null;
  issue: FieldIssue;
  reason?: FieldReason;
  issue_detail: string | null;
}

export interface ExtractionIssue {
  field: string;
  kind: "missing" | "uncertain" | "conflict";
  detail: string;
  reason?: FieldReason | null;
  document_ids: string[];
}

/** Vehicle Clearance Certificate values (Buy → VCC). Empty on Renewal jobs. */
export interface VccFields {
  vcc_card_number: string | null;
  vcc_certificate_date: string | null;
  vcc_declaration_number: string | null;
  vcc_declaration_date: string | null;
  vcc_customs_center: string | null;
  vcc_vehicle_type: string | null;
  vcc_color: string | null;
  vcc_engine_number: string | null;
  vcc_origin_country: string | null;
  vcc_importer_owner: string | null;
}

export function emptyVcc(): VccFields {
  return {
    vcc_card_number: null,
    vcc_certificate_date: null,
    vcc_declaration_number: null,
    vcc_declaration_date: null,
    vcc_customs_center: null,
    vcc_vehicle_type: null,
    vcc_color: null,
    vcc_engine_number: null,
    vcc_origin_country: null,
    vcc_importer_owner: null,
  };
}

export interface ExtractionResult {
  customer: {
    name_en: string | null;
    name_ar: string | null;
    emirates_id_number: string | null;
    date_of_birth: string | null;
    nationality: string | null;
    id_expiry: string | null;
    gender: string | null;
  };
  driving_licence: {
    licence_number: string | null;
    licence_issue_date: string | null;
    licence_expiry_date: string | null;
    licence_place_of_issue: string | null;
    licence_issuing_authority: string | null;
    licence_traffic_code: string | null;
  };
  vehicle: {
    vehicle_owner: string | null;
    plate_raw: string | null;
    plate_number: string | null;
    plate_code: string | null;
    registration_place: string | null;
    chassis_number: string | null;
    vehicle_make: string | null;
    vehicle_model: string | null;
    manufacturing_year: string | null;
    registration_date: string | null;
    traffic_file_number: string | null;
  };
  vcc?: VccFields;
  fields: FieldProvenance[];
  issues: ExtractionIssue[];
  model: string;
  extracted_at: string;
  skipped_documents: string[];
}

export interface AdditionalInsuranceInfo {
  phone: string | null;
  email: string | null;
  mileage: string | null;
  vehicle_value: string | null;
  accident_history: string | null;
  claims_history: string | null;
  coverage_preference: string | null;
  first_name: string | null;
  last_name: string | null;
  name_parts_verified: boolean;
  gender: string | null;
  policyholder_type: string | null;
  registration_region: string | null;
  gcc_specification: string | null;
  vehicle_modifications: string | null;
  uae_driving_experience: string | null;
  home_country_driving_experience: string | null;
  previous_insurance: string | null;
  vehicle_variant: string | null;
  years_without_claim: string | null;
  /** Buy → VCC (Fidelity Basic Information). */
  first_registration_date: string | null;
  has_valid_insurance: string | null;
  previous_policy_type: string | null;
  agency_repair: string | null;
}

export interface ReviewPayload {
  customer: ExtractionResult["customer"];
  driving_licence: ExtractionResult["driving_licence"];
  vehicle: ExtractionResult["vehicle"];
  vcc?: VccFields;
  additional: AdditionalInsuranceInfo;
}

export interface ReviewConflictCandidate {
  value: string;
  source_document_id?: string | null;
  source_category?: string | null;
  source_label?: string | null;
}

export interface ReviewConflict {
  field: string;
  reviewed_value: string | null;
  extracted_value: string | null;
  acknowledged: boolean;
  kind?: "manual_vs_extracted" | "source_conflict";
  critical?: boolean;
  candidates?: ReviewConflictCandidate[];
  candidate_fingerprint?: string | null;
}

export interface ReviewState {
  status: "draft" | "confirmed";
  payload: ReviewPayload;
  conflicts: ReviewConflict[];
  confirmed_at: string | null;
  updated_at: string | null;
  source_extraction_at: string | null;
}

export interface ExtractionStats {
  openai_calls: number;
  cache_hits: number;
  documents_considered: number;
}

export type InsurerId = "fidelity_united" | "sukoon";

export interface MappedFieldStatus {
  mapping_id: string;
  section: string;
  case_field: string | null;
  portal_field_intent: string;
  verification: string;
  availability: string;
  value_present: boolean;
  required_for_live: boolean;
  typically_manual: boolean;
  notes: string | null;
}

export interface DryRunValidation {
  insurer: InsurerId;
  insurer_display_name: string;
  portal_url: string | null;
  job_id: string;
  review_confirmed: boolean;
  adapter_configured: boolean;
  browser_automation_implemented: boolean;
  ready_for_live_automation: boolean;
  automation_status: string;
  fields_available: MappedFieldStatus[];
  missing_required: MappedFieldStatus[];
  manual_input_required: MappedFieldStatus[];
  unverified_portal_mappings: MappedFieldStatus[];
  blockers: string[];
  warnings: string[];
  quotation: null;
}

export interface AutomationDryRunResponse {
  validation: DryRunValidation;
  quotation: null;
  playwright_launched: false;
}

export interface FieldActionResult {
  field_id: string;
  status: string;
  detail: string | null;
}

export interface FidelityBasicInfoTestResponse {
  job_id: string;
  success: boolean;
  stopped_at: string;
  playwright_launched: boolean;
  session_reused: boolean;
  session_saved: boolean;
  mulem_error_seen: boolean;
  mulem_dismissed: boolean;
  proceeded_to_quote: boolean;
  basic_info_reached: boolean;
  next_clicked: boolean;
  submit_clicked: false;
  print_clicked: false;
  payment_clicked: false;
  field_results: FieldActionResult[];
  chassis_autofill_observed: Record<string, boolean>;
  missing_fields: string[];
  blockers: string[];
  errors: string[];
  warnings: string[];
  portal_url: string | null;
  warning_banner: string;
}

export interface FidelityPlanDetailsResponse {
  job_id: string;
  success: boolean;
  stopped_at: string;
  playwright_launched: boolean;
  session_reused: boolean;
  session_saved: boolean;
  resumed_from_plan_details: boolean;
  plan_key: string;
  plan_label: string;
  plan_selected: boolean;
  comprehensive_selected: false;
  next_clicked: boolean;
  plan_details_reached: boolean;
  additional_details_reached: boolean;
  premium_summary: Record<string, unknown>;
  net_to_pay: string | null;
  quotation_reference: string | null;
  human_action_required: string | null;
  field_results: FieldActionResult[];
  missing_fields: string[];
  blockers: string[];
  errors: string[];
  warnings: string[];
  portal_url: string | null;
  submit_clicked: false;
  print_clicked: false;
  payment_clicked: false;
  warning_banner: string;
}

export interface FidelityGenerateQuotationResponse {
  job_id: string;
  success: boolean;
  stopped_at: string;
  stage: string;
  progress: string[];
  playwright_launched: boolean;
  /** Buy → VCC additions (absent / "renewal" for Renewal runs). */
  insurance_type?: InsuranceType;
  outcome?: "quotation" | "referred" | "unknown" | null;
  referral_reasons?: string[];
  plan_label: string;
  plan_selected: boolean;
  net_to_pay: string | null;
  quotation_reference: string | null;
  quotation_status: string | null;
  summary_captured: boolean;
  submit_clicked: boolean;
  print_clicked: boolean;
  payment_clicked: false;
  awaiting_submit_approval: boolean;
  pdf_relative_path: string | null;
  pdf_available: boolean;
  human_action_required: string | null;
  errors: string[];
  warnings: string[];
  blockers: string[];
  portal_url: string | null;
  warning_banner: string;
}

export interface Job {
  id: string;
  status: JobStatus;
  insurance_type?: InsuranceType;
  /** Informational: upload categories this workflow needs / still lacks. */
  required_documents?: DocumentCategory[];
  missing_documents?: DocumentCategory[];
  notes: string | null;
  created_at: string;
  updated_at: string;
  documents: DocumentItem[];
  extraction: ExtractionResult | null;
  extraction_error: string | null;
  extraction_stale?: boolean;
  review?: ReviewState | null;
  extraction_stats?: ExtractionStats | null;
}

/** Categories offered in the upload UI (front/back share Mulkiya). */
export const DOCUMENT_CATEGORIES: { value: DocumentCategory; label: string }[] = [
  { value: "emirates_id", label: "Emirates ID" },
  { value: "driving_licence", label: "Driving Licence" },
  { value: "mulkiya", label: "Mulkiya" },
  { value: "other", label: "Other" },
];

/** Upload categories offered for a workflow. VCC is never offered on Renewal. */
export function documentCategoriesFor(
  type: InsuranceType | undefined,
): { value: DocumentCategory; label: string }[] {
  if (type === "buy_vcc") {
    return [
      { value: "emirates_id", label: "Emirates ID" },
      { value: "driving_licence", label: "Driving Licence" },
      { value: "vcc", label: "Vehicle Clearance Certificate (VCC)" },
      { value: "other", label: "Other" },
    ];
  }
  return DOCUMENT_CATEGORIES;
}

/** Display labels including legacy side-specific Mulkiya values. */
export const CATEGORY_DISPLAY_LABELS: Record<string, string> = {
  emirates_id: "Emirates ID",
  driving_licence: "Driving Licence",
  mulkiya: "Mulkiya",
  mulkiya_front: "Mulkiya",
  mulkiya_back: "Mulkiya",
  vcc: "Vehicle Clearance Certificate (VCC)",
  other: "Other",
};

export const FIELD_LABELS: Record<string, string> = {
  name_en: "Name (English)",
  name_ar: "Name (Arabic)",
  emirates_id_number: "Emirates ID number",
  date_of_birth: "Date of birth",
  nationality: "Nationality",
  id_expiry: "ID expiry",
  licence_number: "Licence number",
  licence_issue_date: "Licence issue date",
  licence_expiry_date: "Licence expiry",
  licence_place_of_issue: "Place of issue",
  licence_issuing_authority: "Issuing authority",
  licence_traffic_code: "Licence traffic code",
  vehicle_owner: "Vehicle owner (Mulkiya)",
  plate_raw: "Plate (as printed)",
  plate_number: "Plate number",
  plate_code: "Plate code",
  registration_place: "Registration place",
  chassis_number: "Chassis number",
  vehicle_make: "Make",
  vehicle_model: "Model",
  manufacturing_year: "Manufacturing year",
  registration_date: "Registration date",
  traffic_file_number: "Traffic file number",
  phone: "Mobile number",
  email: "Email",
  mileage: "Mileage",
  vehicle_value: "Vehicle value",
  accident_history: "Accident history",
  claims_history: "Claims history",
  coverage_preference: "Coverage preference",
  first_name: "First name",
  last_name: "Last name",
  name_parts_verified: "Name parts verified",
  gender: "Gender",
  policyholder_type: "Policyholder type",
  registration_region: "Registration region / emirate",
  gcc_specification: "GCC specifications",
  vehicle_modifications: "Vehicle modified",
  uae_driving_experience: "UAE driving experience",
  home_country_driving_experience: "Home-country driving experience",
  previous_insurance: "Previous insurance",
  vehicle_variant: "Vehicle variant (portal selection)",
  years_without_claim: "Years without claim",
  // Buy → VCC
  vcc_card_number: "Card number",
  vcc_certificate_date: "Certificate date (header — reference only)",
  vcc_declaration_number: "Declaration number",
  vcc_declaration_date: "Declaration date (Fidelity Custom Card Date)",
  vcc_customs_center: "Customs center",
  vcc_vehicle_type: "Vehicle type (as printed)",
  vcc_color: "Colour",
  vcc_engine_number: "Engine number",
  vcc_origin_country: "Country of origin",
  vcc_importer_owner: "Importer / owner (reference only)",
  emirates_to_register: "Emirates to register",
  first_registration_date: "Date of first registration",
  has_valid_insurance: "Valid insurance policy currently",
  previous_policy_type: "Previous policy type",
  agency_repair: "Agency type (agency repair)",
};

/** Buy → VCC: portal-mandatory values shown with * (checked at dry-run / run). */
export const VCC_PORTAL_REQUIRED_DRIVING_LICENCE = [
  "licence_issue_date",
  "licence_place_of_issue",
] as const;

export const CUSTOMER_KEYS = [
  "name_en",
  "name_ar",
  "emirates_id_number",
  "date_of_birth",
  "nationality",
  "id_expiry",
] as const;

export const LICENCE_KEYS = [
  "licence_number",
  "licence_issue_date",
  "licence_expiry_date",
  "licence_place_of_issue",
  "licence_issuing_authority",
  "licence_traffic_code",
] as const;

export const VEHICLE_KEYS = [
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

export const VCC_KEYS = [
  "vcc_card_number",
  "vcc_declaration_number",
  "vcc_declaration_date", // the certificate header date (client rule)
  "vcc_customs_center",
  "vcc_vehicle_type",
  "vcc_color",
  "vcc_engine_number",
  "vcc_origin_country",
  "vcc_importer_owner",
] as const;

/** Vehicle fields a VCC supplies directly (no Mulkiya needed). */
export const VCC_VEHICLE_KEYS = [
  "chassis_number",
  "vehicle_make",
  "vehicle_model",
  "manufacturing_year",
] as const;

/** Shared confirm minimum — insurer-specific extras live in dry-run adapters. */
export const SHARED_REQUIRED_FIELDS = [
  "name_en",
  "emirates_id_number",
  "date_of_birth",
  "nationality",
  "licence_number",
  "plate_number",
  "chassis_number",
  "manufacturing_year",
] as const;

/** Buy → VCC: no plate / Mulkiya / registration year; VCC values are required. */
export const SHARED_REQUIRED_FIELDS_VCC = [
  "name_en",
  "emirates_id_number",
  "date_of_birth",
  "nationality",
  "licence_number",
  "chassis_number",
  "vcc_card_number",
  "vcc_declaration_date",
  "vcc_customs_center",
] as const;

export function sharedRequiredFieldsFor(
  type: InsuranceType | undefined,
): readonly string[] {
  return type === "buy_vcc" ? SHARED_REQUIRED_FIELDS_VCC : SHARED_REQUIRED_FIELDS;
}

/**
 * Operator-entered fields required before a quotation, per flow. Mirrors
 * REQUIRED_ADDITIONAL_FIELDS(_VCC) in the backend review schema. Everything else
 * in the additional section is optional.
 */
export const REQUIRED_ADDITIONAL_RENEWAL = [
  "phone",
  "email",
  "years_without_claim",
  "vehicle_modifications",
] as const;

export const REQUIRED_ADDITIONAL_VCC = [
  "phone",
  "email",
  "registration_region", // Emirates To Register
  "first_registration_date",
  "has_valid_insurance",
  "previous_policy_type",
  "years_without_claim",
  "vehicle_modifications",
] as const;

export function requiredAdditionalFor(
  type: InsuranceType | undefined,
): readonly (keyof AdditionalInsuranceInfo)[] {
  return type === "buy_vcc" ? REQUIRED_ADDITIONAL_VCC : REQUIRED_ADDITIONAL_RENEWAL;
}

/** True when a required operator field is still empty (Vehicle modified needs Yes/No). */
export function additionalFieldMissing(
  key: keyof AdditionalInsuranceInfo,
  additional: AdditionalInsuranceInfo,
): boolean {
  const raw = additional[key];
  const value = typeof raw === "string" ? raw.trim() : "";
  if (key === "vehicle_modifications") return !/^(yes|no)$/i.test(value);
  if (key === "registration_region") {
    return !EMIRATES_TO_REGISTER_OPTIONS.includes(
      value as (typeof EMIRATES_TO_REGISTER_OPTIONS)[number],
    );
  }
  return !value;
}

/** Fidelity "Emirates To Register" options (observed in the client recording). */
export const EMIRATES_TO_REGISTER_OPTIONS = [
  "Abu Dhabi",
  "Dubai",
  "Sharjah",
  "Ajman",
  "Umm Al Quwain",
  "Ras Al Khaimah",
  "Fujairah",
] as const;

export const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const ACCEPTED_EXTENSIONS = ".pdf,.jpg,.jpeg,.png,.webp,.tif,.tiff";

export function emptyAdditional(): AdditionalInsuranceInfo {
  return {
    phone: null,
    email: null,
    mileage: null,
    vehicle_value: null,
    accident_history: null,
    claims_history: null,
    coverage_preference: null,
    first_name: null,
    last_name: null,
    name_parts_verified: false,
    gender: null,
    policyholder_type: null,
    registration_region: null,
    gcc_specification: null,
    vehicle_modifications: null,
    uae_driving_experience: null,
    home_country_driving_experience: null,
    previous_insurance: null,
    vehicle_variant: null,
    years_without_claim: null,
    first_registration_date: null,
    has_valid_insurance: null,
    previous_policy_type: null,
    agency_repair: null,
  };
}

export function suggestNameParts(
  nameEn: string | null | undefined,
): { first_name: string | null; last_name: string | null } {
  const cleaned = (nameEn || "").trim().replace(/\s+/g, " ");
  if (!cleaned) return { first_name: null, last_name: null };
  const parts = cleaned.split(" ");
  return {
    first_name: parts[0] || null,
    last_name: parts.length > 1 ? parts.slice(1).join(" ") : null,
  };
}

export function payloadFromExtraction(extraction: ExtractionResult): ReviewPayload {
  const additional = emptyAdditional();
  const suggested = suggestNameParts(extraction.customer.name_en);
  additional.first_name = suggested.first_name;
  additional.last_name = suggested.last_name;
  additional.name_parts_verified = false;
  return {
    customer: { ...extraction.customer },
    driving_licence: { ...extraction.driving_licence },
    vehicle: { ...extraction.vehicle },
    vcc: { ...emptyVcc(), ...(extraction.vcc ?? {}) },
    additional,
  };
}
