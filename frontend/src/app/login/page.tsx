import { LoginForm } from "@/components/LoginForm";

export default function LoginPage() {
  return (
    <div className="relative flex min-h-screen items-center justify-center px-4 py-10">
      <div
        className="pointer-events-none absolute inset-0"
        aria-hidden
        style={{
          background:
            "radial-gradient(ellipse 70% 55% at 15% 20%, rgba(11,95,111,0.18), transparent 55%), radial-gradient(ellipse 50% 40% at 90% 10%, rgba(19,35,55,0.12), transparent 50%), linear-gradient(165deg, #0f1c2e 0%, #132337 42%, #0b5f6f 100%)",
        }}
      />
      <div className="relative z-10 w-full max-w-md">
        <div className="mb-8 text-center text-white">
          <p className="font-[family-name:var(--font-source-serif)] text-3xl font-semibold tracking-tight sm:text-4xl">
            AI Insurance Portal
          </p>
          <p className="mt-2 text-sm text-white/75">
            Premium document intake and quotation workspace
          </p>
        </div>
        <LoginForm />
      </div>
    </div>
  );
}
