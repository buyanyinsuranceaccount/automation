"use client";

export type WorkflowStepId = 1 | 2 | 3 | 4;

const STEPS: { id: WorkflowStepId; label: string; short: string }[] = [
  { id: 1, label: "Upload", short: "Docs" },
  { id: 2, label: "Extract", short: "OCR" },
  { id: 3, label: "Review", short: "Review" },
  { id: 4, label: "Quotation", short: "Quote" },
];

export function WorkflowStepper({
  active,
  completed,
  onSelect,
}: {
  active: WorkflowStepId;
  completed: Set<WorkflowStepId>;
  onSelect: (step: WorkflowStepId) => void;
}) {
  const maxReached = Math.max(
    active,
    completed.size ? Math.max(...Array.from(completed)) : 1,
  ) as WorkflowStepId;

  return (
    <nav
      aria-label="Job progress"
      className="sticky top-0 z-20 -mx-1 mb-6 rounded-2xl border border-border bg-surface/95 px-2 py-3 shadow-[var(--shadow-sm)] backdrop-blur-md sm:mx-0 sm:px-4"
    >
      <ol className="grid grid-cols-4 gap-1 sm:gap-2">
        {STEPS.map((step) => {
          const isActive = active === step.id;
          const isDone = completed.has(step.id);
          const canOpen = step.id <= maxReached;

          return (
            <li key={step.id} className="min-w-0">
              <button
                type="button"
                disabled={!canOpen}
                onClick={() => {
                  if (canOpen) onSelect(step.id);
                }}
                className={`flex w-full flex-col items-center gap-1.5 rounded-xl px-1 py-2 transition sm:flex-row sm:items-center sm:gap-3 sm:px-3 ${
                  isActive
                    ? "bg-accent-soft"
                    : canOpen
                      ? "hover:bg-surface-muted"
                      : "cursor-not-allowed opacity-40"
                }`}
              >
                <span
                  className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                    isActive
                      ? "bg-accent text-white"
                      : isDone
                        ? "bg-navy text-white"
                        : "border border-border-strong bg-surface text-muted"
                  }`}
                >
                  {isDone && !isActive ? "✓" : step.id}
                </span>
                <span className="min-w-0 text-center sm:text-left">
                  <span
                    className={`block truncate text-[10px] font-semibold uppercase tracking-[0.12em] sm:text-[11px] ${
                      isActive ? "text-accent" : "text-muted"
                    }`}
                  >
                    Step {step.id}
                  </span>
                  <span
                    className={`block truncate text-xs font-semibold sm:text-sm ${
                      isActive ? "text-navy" : "text-foreground"
                    }`}
                  >
                    <span className="sm:hidden">{step.short}</span>
                    <span className="hidden sm:inline">{step.label}</span>
                  </span>
                </span>
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
