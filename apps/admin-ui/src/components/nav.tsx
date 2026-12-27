"use client";

import {
  ChartLine,
  FileText,
  FlaskConical,
  GitCompareArrows,
  LayoutDashboard,
  ListTree,
  LoaderCircle,
  LogOut,
  Menu,
  MessageCircle,
  PanelLeftClose,
  PanelLeftOpen,
  Plug,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import Link, { useLinkStatus } from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { ThemeSwitch } from "@/components/theme-switch";
import { Brand, IconButton } from "@/components/ui";

type NavLink = { href: string; label: string; icon: LucideIcon };

const GROUPS: NavLink[][] = [
  [
    { href: "/", label: "Dashboard", icon: LayoutDashboard },
    { href: "/traces", label: "Traces", icon: ChartLine },
    { href: "/shadow", label: "Shadow traffic", icon: GitCompareArrows },
  ],
  [
    { href: "/prompts", label: "Prompts", icon: FileText },
    { href: "/evals", label: "Evals", icon: FlaskConical },
    { href: "/agent", label: "Agent chat", icon: MessageCircle },
  ],
  [
    { href: "/teams", label: "Teams & keys", icon: Users },
    { href: "/providers", label: "AI providers", icon: Plug },
    { href: "/audit", label: "Audit log", icon: ListTree },
  ],
];

const ITEM =
  "flex min-h-9 w-full items-center gap-2.5 rounded-sm px-2.5 text-left text-sm transition-colors duration-150 hover:bg-hover max-md:min-h-11";

/** The link's icon, or a spinner while the page it leads to is loading. */
function LinkIcon({ icon: Icon }: { icon: LucideIcon }) {
  const { pending } = useLinkStatus();
  return pending ? (
    <LoaderCircle aria-hidden className="size-4 shrink-0 animate-spin" strokeWidth={1.5} />
  ) : (
    <Icon aria-hidden className="size-4 shrink-0" strokeWidth={1.5} />
  );
}

function NavItems({ textClass, onNavigate }: { textClass: string; onNavigate?: () => void }) {
  const pathname = usePathname();
  const router = useRouter();

  async function signOut() {
    await fetch("/bff/session", { method: "DELETE" });
    router.replace("/login");
    router.refresh();
  }

  return (
    <>
      <div className="flex-1 divide-y divide-active overflow-y-auto">
        {GROUPS.map((links) => (
          <ul key={links[0].href} className="space-y-0.5 py-3 first:pt-0">
            {links.map(({ href, label, icon }) => {
              const active = href === "/" ? pathname === "/" : pathname.startsWith(href);
              return (
                <li key={href}>
                  <Link
                    href={href}
                    title={label}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    className={`${ITEM} ${active ? "bg-active font-medium" : ""}`}
                  >
                    <LinkIcon icon={icon} />
                    <span className={textClass}>{label}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
        ))}
      </div>
      <ThemeSwitch className={ITEM} textClass={textClass} />
      <button type="button" title="Sign out" onClick={signOut} className={ITEM}>
        <LogOut aria-hidden className="size-4 shrink-0" strokeWidth={1.5} />
        <span className={textClass}>Sign out</span>
      </button>
    </>
  );
}

/** Full width from 1200px, icons only from 768px, and a drawer behind a menu button below that. */
export function Nav() {
  const drawer = useRef<HTMLDialogElement>(null);
  const [collapsed, setCollapsed] = useState(false);
  const textClass = collapsed ? "sr-only" : "sr-only xl:not-sr-only";

  return (
    <>
      <nav
        aria-label="Main"
        className={`sticky top-0 hidden h-dvh w-16 shrink-0 flex-col border-r border-line bg-sidebar p-3 md:flex ${
          collapsed ? "" : "xl:w-60"
        }`}
      >
        <div
          className={`mb-3 flex items-center justify-between gap-2 px-2 ${collapsed ? "flex-col" : ""}`}
        >
          <Brand nameClassName={textClass} />
          <span className="hidden xl:block">
            <IconButton
              icon={collapsed ? PanelLeftOpen : PanelLeftClose}
              label={collapsed ? "Expand menu" : "Collapse menu"}
              onClick={() => setCollapsed(!collapsed)}
            />
          </span>
        </div>
        <NavItems textClass={textClass} />
      </nav>

      <div className="sticky top-0 z-10 flex items-center justify-between border-b border-line bg-sidebar px-3 py-1 md:hidden">
        <Brand />
        <IconButton icon={Menu} label="Open menu" onClick={() => drawer.current?.showModal()} />
      </div>
      <dialog
        ref={drawer}
        aria-label="Menu"
        className="m-0 h-dvh max-h-none w-64 flex-col bg-sidebar p-3 text-ink shadow-menu backdrop:bg-scrim open:flex md:hidden"
      >
        <div className="mb-3 flex items-center justify-between pl-2">
          <Brand />
          <IconButton icon={X} label="Close menu" onClick={() => drawer.current?.close()} />
        </div>
        <NavItems textClass="" onNavigate={() => drawer.current?.close()} />
      </dialog>
    </>
  );
}
