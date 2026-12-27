import Image from "next/image";

import { Brand, Muted } from "@/components/ui";
import { testLogin } from "@/lib/config";

import { LoginForm } from "./login-form";
import silk from "./silk.webp";

export default async function LoginPage({ searchParams }: PageProps<"/login">) {
  const { expired } = await searchParams;
  return (
    <main className="grid min-h-dvh bg-surface lg:grid-cols-2">
      <aside className="relative m-3 hidden flex-col justify-between overflow-hidden rounded-lg bg-night p-10 text-on-night lg:flex xl:p-12">
        <Image
          src={silk}
          alt=""
          fill
          preload
          unoptimized
          sizes="50vw"
          className="object-cover object-right"
        />
        <div className="absolute inset-x-0 bottom-0 h-3/5 bg-linear-to-t from-night to-transparent" />
        <div className="relative flex items-center gap-5 text-xs font-medium tracking-widest uppercase">
          Tomato AI Platform
          <span aria-hidden className="h-px w-28 bg-on-night opacity-60" />
        </div>
        <div className="relative">
          <h2 className="font-display text-display">
            Every Model
            <br />
            Your Teams Need,
            <br />
            One Gateway
          </h2>
          <p className="mt-5 max-w-sm text-base">
            Budgets, fallbacks and a full trace for every request your teams send.
          </p>
        </div>
      </aside>
      <div className="flex flex-col items-center p-5 lg:p-8">
        <Brand />
        <div className="m-auto w-full max-w-sm py-8">
          <div className="mb-6 text-center">
            <h1 className="font-display text-headline">Welcome Back</h1>
            <Muted>Enter your username and password to sign in.</Muted>
          </div>
          <LoginForm expired={expired === "1"} testLogin={testLogin()} />
        </div>
      </div>
    </main>
  );
}
