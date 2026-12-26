import { LoginForm } from "./login-form";

export default async function LoginPage({ searchParams }: PageProps<"/login">) {
  const { expired } = await searchParams;
  return (
    <main className="flex min-h-screen items-center justify-center px-4">
      <div className="w-full max-w-sm rounded-xl border border-stone-200 bg-white p-8 shadow-sm">
        <div className="mb-6 flex items-center gap-2">
          <span aria-hidden className="size-3 rounded-full bg-tomato-500" />
          <h1 className="text-lg font-semibold">Tomato Admin</h1>
        </div>
        <LoginForm expired={expired === "1"} />
      </div>
    </main>
  );
}
