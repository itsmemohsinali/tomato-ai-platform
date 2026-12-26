"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

const LINKS = [
  { href: "/", label: "Dashboard" },
  { href: "/traces", label: "Traces" },
  { href: "/prompts", label: "Prompts" },
  { href: "/evals", label: "Evals" },
  { href: "/shadow", label: "Shadow traffic" },
  { href: "/teams", label: "Teams & keys" },
  { href: "/agent", label: "Agent chat" },
  { href: "/audit", label: "Audit log" },
];

export function Nav() {
  const pathname = usePathname();
  const router = useRouter();

  async function signOut() {
    await fetch("/bff/session", { method: "DELETE" });
    router.replace("/login");
    router.refresh();
  }

  return (
    <nav
      aria-label="Main"
      className="flex w-56 shrink-0 flex-col border-r border-stone-200 bg-white"
    >
      <div className="flex items-center gap-2 px-5 py-5">
        <span aria-hidden className="size-3 rounded-full bg-tomato-500" />
        <span className="font-semibold tracking-tight">Tomato Admin</span>
      </div>
      <ul className="flex-1 space-y-0.5 px-3">
        {LINKS.map((link) => {
          const active = link.href === "/" ? pathname === "/" : pathname.startsWith(link.href);
          return (
            <li key={link.href}>
              <Link
                href={link.href}
                aria-current={active ? "page" : undefined}
                className={`block rounded-md px-3 py-2 text-sm ${
                  active
                    ? "bg-tomato-50 font-medium text-tomato-700"
                    : "text-stone-600 hover:bg-stone-100 hover:text-stone-900"
                }`}
              >
                {link.label}
              </Link>
            </li>
          );
        })}
      </ul>
      <button
        type="button"
        onClick={signOut}
        className="m-3 rounded-md px-3 py-2 text-left text-sm text-stone-500 hover:bg-stone-100"
      >
        Sign out
      </button>
    </nav>
  );
}
