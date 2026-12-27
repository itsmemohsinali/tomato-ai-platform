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
              <strong className="font-medium">Demo mode.</strong> Answers come from a mock provider.
              Teams, traffic and costs are sample data, not real usage.
            </Notice>
          </div>
        )}
        {children}
      </main>
    </div>
  );
}
