import { Nav } from "@/components/nav";
import { Notice } from "@/components/ui";
import { mockProviders } from "@/lib/config";

export default function ConsoleLayout({ children }: LayoutProps<"/">) {
  return (
    <div className="flex min-h-dvh flex-col md:flex-row">
      <Nav />
      <main className="min-w-0 flex-1 p-3 md:p-5">
        {mockProviders() && (
          <div className="mb-3">
            <Notice tone="warning" role="note">
              <strong className="font-medium">Mock providers.</strong> Every model answer, latency
              and cost on these screens comes from the mock provider: the numbers show the pipeline
              works, not how real models perform.
            </Notice>
          </div>
        )}
        {children}
      </main>
    </div>
  );
}
