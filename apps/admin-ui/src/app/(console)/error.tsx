"use client";

import { Notice, secondaryButtonClass } from "@/components/ui";

export default function ConsoleError({ reset }: { error: Error; reset: () => void }) {
  return (
    <div className="space-y-4">
      <Notice tone="error">
        Something went wrong loading this page. The service behind it may be down.
      </Notice>
      <button type="button" onClick={reset} className={secondaryButtonClass}>
        Try again
      </button>
    </div>
  );
}
