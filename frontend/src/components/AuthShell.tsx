import type { ReactNode } from "react";

/** Shared frame for the signed-out pages: the form beside the brand panel. */
export function AuthShell({ title, intro, children }: { title: string; intro: string; children: ReactNode }) {
  return (
    <div className="flex min-h-full flex-col-reverse justify-end lg:flex-row lg:justify-start">
      <div className="flex w-full items-center p-6 sm:p-12 lg:w-[480px] lg:shrink-0">
        <main className="w-full max-w-sm">
          <h1 className="text-3xl font-semibold text-ink">{title}</h1>
          <p className="mt-1 text-sm text-ink-muted">{intro}</p>
          {children}
        </main>
      </div>
      <div className="flex flex-1 flex-col justify-between bg-brand-600 p-6 text-white sm:p-12">
        <p className="text-sm font-medium">Fraud investigation console</p>
        <div className="mt-10">
          <p className="text-6xl font-extrabold leading-none tracking-tight sm:text-8xl xl:text-9xl" style={{ fontStretch: "125%" }}>FinFlow</p>
          <p className="mt-6 hidden max-w-md text-lg leading-snug sm:block">Agents gather the evidence and show where each fact came from. You decide what happened.</p>
        </div>
      </div>
    </div>
  );
}
