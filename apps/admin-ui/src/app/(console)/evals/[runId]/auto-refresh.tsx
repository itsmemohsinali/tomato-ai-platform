"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

const INTERVAL_MS = 3_000;

/** Re-renders the page while a run is still working; stops once the page unmounts. */
export function AutoRefresh() {
  const router = useRouter();
  useEffect(() => {
    const timer = window.setInterval(() => router.refresh(), INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [router]);
  return null;
}
