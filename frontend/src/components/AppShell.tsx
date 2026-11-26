"use client";

import { clearToken } from "@/lib/auth";
import { useRouter } from "next/navigation";

export function AppShell({
  children,
  showLogout = false,
}: {
  children: React.ReactNode;
  showLogout?: boolean;
}) {
  const router = useRouter();

  function handleLogout() {
    clearToken();
    router.replace("/login");
  }

  return (
    <div className="mx-auto flex min-h-screen w-full max-w-6xl flex-col px-4 py-6 sm:px-6 sm:py-8">
      <header className="mb-6 flex items-center justify-between gap-4 border-b border-border/80 pb-5">
        <div className="flex min-w-0 items-center gap-3">
          <div
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-navy text-sm font-bold tracking-tight text-white shadow-[var(--shadow-sm)]"
            aria-hidden
          >
            AI
          </div>
          <div className="min-w-0">
            <p className="font-[family-name:var(--font-source-serif)] text-lg font-semibold tracking-tight text-navy sm:text-xl">
              AI Insurance Portal
            </p>
            <p className="truncate text-xs text-muted sm:text-sm">
              Document intake · OCR review · insurer quotation
            </p>
          </div>
        </div>
        {showLogout ? (
          <button
            type="button"
            onClick={handleLogout}
            className="shrink-0 rounded-lg border border-border bg-surface px-3 py-2 text-sm font-medium text-foreground shadow-[var(--shadow-sm)] transition hover:bg-surface-muted"
          >
            Sign out
          </button>
        ) : null}
      </header>
      <main className="flex-1 animate-fade-up">{children}</main>
      <footer className="mt-10 border-t border-border/70 pt-4 text-center text-[11px] text-muted">
        Secure operator workspace · never stores insurer passwords in the browser
      </footer>
    </div>
  );
}
