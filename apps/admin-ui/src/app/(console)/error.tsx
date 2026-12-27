"use client";

import { Button, Notice, Stack } from "@/components/ui";

export default function ConsoleError({ reset }: { error: Error; reset: () => void }) {
  return (
    <Stack>
      <Notice tone="error">
        Something went wrong loading this page. The service behind it may be down.
      </Notice>
      <div>
        <Button variant="secondary" onClick={reset}>
          Try again
        </Button>
      </div>
    </Stack>
  );
}
