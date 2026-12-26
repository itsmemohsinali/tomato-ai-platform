import { Nav } from "@/components/nav";
import { mockProviders } from "@/lib/config";

export default function ConsoleLayout({ children }: LayoutProps<"/">) {
  return (
    <div className="flex min-h-screen">
      <Nav />
      <div className="flex min-w-0 flex-1 flex-col">
        {mockProviders() && (
          <div role="note" className="bg-amber-100 px-6 py-2 text-sm text-amber-900">
            <strong>Mock providers.</strong> Every model answer, latency and cost on these screens
            comes from the mock provider: the numbers show the pipeline works, not how real models
            perform.
          </div>
        )}
        <main className="mx-auto w-full max-w-7xl flex-1 px-6 py-8">{children}</main>
      </div>
    </div>
  );
}
