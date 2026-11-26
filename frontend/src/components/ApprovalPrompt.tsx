"use client";

import { Alert, Button } from "@/components/ui/primitives";
import { answerApproval, getPendingApproval, type PendingApproval } from "@/lib/api";
import { useEffect, useState } from "react";

/** Shows a portal notice that needs the operator's decision while a run is active. */
export function ApprovalPrompt({ active }: { active: boolean }) {
  const [pending, setPending] = useState<PendingApproval>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!active) {
      setPending(null);
      return;
    }
    let stop = false;
    const tick = async () => {
      try {
        const p = await getPendingApproval();
        if (!stop) setPending(p);
      } catch {
        /* ignore transient errors */
      }
    };
    void tick();
    const id = setInterval(tick, 2000);
    return () => {
      stop = true;
      clearInterval(id);
    };
  }, [active]);

  if (!pending) return null;

  const answer = async (decision: "approve" | "stop") => {
    setBusy(true);
    try {
      await answerApproval(decision);
      setPending(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-4">
      <Alert tone="warning" title="Automation paused — your approval is needed">
        <p className="mb-3">Portal notice: {pending.message}</p>
        <div className="flex gap-3">
          <Button type="button" onClick={() => answer("approve")} disabled={busy}>
            Approve and continue
          </Button>
          <Button type="button" variant="secondary" onClick={() => answer("stop")} disabled={busy}>
            Stop
          </Button>
        </div>
      </Alert>
    </div>
  );
}
