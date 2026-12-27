"use client";

import { CircleAlert, CircleCheck, Info, TriangleAlert } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";

const TONES = {
  info: { look: "bg-info-soft text-info", icon: Info },
  success: { look: "bg-success-soft text-success", icon: CircleCheck },
  warning: { look: "bg-warning-soft text-warning", icon: TriangleAlert },
  error: { look: "bg-danger-soft text-danger", icon: CircleAlert },
};

export function Notice({
  tone = "info",
  role = tone === "error" ? "alert" : "status",
  children,
}: {
  tone?: keyof typeof TONES;
  role?: "alert" | "status" | "note";
  children: ReactNode;
}) {
  const { look, icon: Icon } = TONES[tone];
  return (
    <div role={role} className={`flex gap-2 rounded-sm px-3 py-2 text-sm ${look}`}>
      <Icon aria-hidden className="mt-0.5 size-4 shrink-0" strokeWidth={1.5} />
      <div className="min-w-0 flex-1 break-words">{children}</div>
    </div>
  );
}

export type Message = { tone: "info" | "error"; text: string };

const SAVED_MS = 4_000;

/** The outcome of a form: an error stays beside the form, a success shows briefly in the corner. */
export function FormMessage({ message }: { message: Message | null }) {
  const [dismissed, setDismissed] = useState<Message | null>(null);
  const isSuccess = message?.tone === "info";

  useEffect(() => {
    if (!isSuccess) {
      return;
    }
    const timer = window.setTimeout(() => setDismissed(message), SAVED_MS);
    return () => window.clearTimeout(timer);
  }, [isSuccess, message]);

  if (!message || message === dismissed) {
    return null;
  }
  if (!isSuccess) {
    return <Notice tone="error">{message.text}</Notice>;
  }
  return (
    <div
      role="status"
      className="fixed right-3 bottom-3 z-10 flex max-w-sm items-center gap-2 rounded-md border border-line bg-surface px-3 py-2 text-sm shadow-menu"
    >
      <CircleCheck aria-hidden className="size-4 shrink-0 text-success" strokeWidth={1.5} />
      {message.text}
    </div>
  );
}

export function AnalyticsUnavailable() {
  return (
    <Notice tone="warning">
      The trace store (ClickHouse) is not reachable, or <code>TOMATO_CLICKHOUSE_URL</code> is not
      set on the control plane. Everything else keeps working; this view comes back by itself.
    </Notice>
  );
}
