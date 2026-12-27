import { Nav } from "@/components/nav";

export default function ConsoleLayout({ children }: LayoutProps<"/">) {
  return (
    <div className="flex min-h-dvh flex-col md:flex-row">
      <Nav />
      <main className="min-w-0 flex-1 p-3 md:p-5">{children}</main>
    </div>
  );
}
