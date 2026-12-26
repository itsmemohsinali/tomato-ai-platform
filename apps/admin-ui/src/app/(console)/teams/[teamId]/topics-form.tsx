"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
import { send } from "@/lib/client";

export function TopicsForm({ teamId, topics }: { teamId: string; topics: string[] }) {
  const router = useRouter();
  const [text, setText] = useState(topics.join("\n"));
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    const list = text
      .split("\n")
      .map((topic) => topic.trim())
      .filter(Boolean);
    const outcome = await send("PUT", `/bff/cp/teams/${teamId}/blocked-topics`, { topics: list });
    setBusy(false);
    setMessage(
      outcome.ok
        ? {
            tone: "info",
            text: list.length ? `${list.length} topics saved.` : "Blocked topics cleared.",
          }
        : { tone: "error", text: outcome.message },
    );
    router.refresh();
  }

  return (
    <form onSubmit={save} className="space-y-3">
      <label htmlFor="topics" className="block text-sm text-stone-500">
        One topic per line. A request mentioning one is refused with 400 <code>blocked_topic</code>.
        Matching is by keywords today; matching by meaning needs the embedding server.
      </label>
      <textarea
        id="topics"
        value={text}
        onChange={(e) => setText(e.target.value)}
        rows={6}
        className={inputClass}
        placeholder={"politics\ncrypto trading"}
      />
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <button type="submit" disabled={busy} className={buttonClass}>
        Save topics
      </button>
    </form>
  );
}
