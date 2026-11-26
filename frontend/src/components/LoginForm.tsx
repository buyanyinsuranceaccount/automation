"use client";

import { Button, inputClass } from "@/components/ui/primitives";
import { ApiError, login } from "@/lib/api";
import { setToken } from "@/lib/auth";
import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";

export function LoginForm() {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const token = await login(username.trim(), password);
      setToken(token);
      router.replace("/");
    } catch (err) {
      const message =
        err instanceof ApiError ? err.message : "Unable to sign in. Please try again.";
      setError(message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <form
      onSubmit={onSubmit}
      className="mx-auto w-full max-w-md rounded-2xl border border-border bg-surface p-7 shadow-[var(--shadow-md)]"
    >
      <p className="text-xs font-semibold uppercase tracking-[0.16em] text-accent">
        Operator access
      </p>
      <h2 className="mt-2 font-[family-name:var(--font-source-serif)] text-3xl font-semibold tracking-tight text-navy">
        Sign in
      </h2>
      <p className="mt-2 text-sm text-muted">
        Authenticate to upload customer documents and prepare insurer quotations.
      </p>

      <label className="mt-7 block text-sm font-medium text-foreground">
        Username
        <input
          className={inputClass}
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="username"
          required
        />
      </label>

      <label className="mt-4 block text-sm font-medium text-foreground">
        Password
        <input
          type="password"
          className={inputClass}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="current-password"
          required
        />
      </label>

      {error ? (
        <p className="mt-4 rounded-xl border border-red-200 bg-danger-soft px-3 py-2 text-sm text-danger">
          {error}
        </p>
      ) : null}

      <Button type="submit" disabled={loading} className="mt-6 w-full">
        {loading ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}
