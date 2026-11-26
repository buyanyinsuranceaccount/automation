"use client";

import { createLiveTicket, liveSocketUrl } from "@/lib/api";
import { useEffect, useRef, useState } from "react";

type Props = { jobId: string; active: boolean };

/**
 * Streams the server-side Chromium into the page. Auth: a single-use ticket
 * (fetched with the normal login header) is sent as the first WebSocket
 * message, so no token is ever placed in a URL. Renders nothing if the
 * server has live view disabled.
 */
export function LiveBrowserPanel({ jobId, active }: Props) {
  const holder = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<"idle" | "connecting" | "live" | "ended">("idle");

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let rfb: { disconnect(): void } | null = null;
    let socket: WebSocket | null = null;

    (async () => {
      try {
        setState("connecting");
        const { ticket } = await createLiveTicket(jobId);
        if (cancelled || !holder.current) return;
        const { default: RFB } = await import("@novnc/novnc/lib/rfb");
        const ws = new WebSocket(liveSocketUrl());
        socket = ws;
        ws.binaryType = "arraybuffer";
        ws.onopen = () => {
          ws.send(ticket);
          if (cancelled || !holder.current) return;
          const client = new RFB(holder.current, ws);
          client.scaleViewport = true;
          client.resizeSession = false;
          client.addEventListener("connect", () => setState("live"));
          client.addEventListener("disconnect", () => setState("ended"));
          rfb = client;
        };
        ws.onerror = () => setState("ended");
      } catch {
        // 404 (feature off) or auth error: stay hidden.
        setState("idle");
      }
    })();

    return () => {
      cancelled = true;
      try {
        rfb?.disconnect();
      } catch {}
      try {
        socket?.close();
      } catch {}
    };
  }, [active, jobId]);

  if (state === "idle") return null;
  return (
    <div className="mt-4 overflow-hidden rounded-2xl border border-border bg-surface">
      <div className="flex items-center justify-between border-b border-border px-4 py-2 text-xs text-muted">
        <span className="font-semibold text-navy">Live browser view</span>
        <span>
          {state === "connecting" ? "Connecting…" : state === "live" ? "Live — click inside to interact" : "Session ended"}
        </span>
      </div>
      <div ref={holder} className="h-[560px] w-full bg-black" />
    </div>
  );
}
