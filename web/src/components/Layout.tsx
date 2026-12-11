import { Activity, GitCompareArrows, Layers3, ListChecks } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { getHealth } from "../lib/api";
import type { HealthResponse } from "../types/api";

export function Layout() {
  const [health, setHealth] = useState<HealthResponse | "offline" | null>(null);
  const { pathname } = useLocation();

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function check() {
      try {
        const result = await getHealth(controller.signal);
        if (!controller.signal.aborted) setHealth(result);
      } catch {
        if (!controller.signal.aborted) setHealth("offline");
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(check, 30_000);
      }
    }
    void check();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);

  const healthy = health !== null && health !== "offline" && health.status === "ok";
  const label = health === null ? "Checking backend"
    : health === "offline" ? "Backend offline"
      : healthy ? "Backend healthy" : "Backend degraded";
  const details = health && health !== "offline" ? `PostgreSQL: ${health.postgres} · Redis: ${health.redis}` : label;
  const navClass = (active: boolean) => `inline-flex items-center gap-2 border-b-2 px-2.5 py-4 font-medium sm:px-4 ${
    active ? "border-emerald-400 text-white" : "border-transparent text-stone-300 hover:text-white"
  }`;

  return (
    <>
      <header className="bg-ink text-white">
        <div className="mx-auto flex max-w-[1480px] flex-wrap items-center gap-x-4 px-4 sm:gap-x-8 sm:px-8">
          <Link to="/runs" className="flex items-center gap-2.5 py-3.5 text-base font-semibold tracking-tight">
            <span className="grid size-8 place-items-center rounded-lg bg-emerald-300 text-ink">
              <Layers3 aria-hidden size={18} />
            </span>
            PrismEval
          </Link>
          <nav aria-label="Main" className="order-last flex w-full gap-1 sm:order-none sm:w-auto">
            <NavLink to="/runs" className={({ isActive }) => navClass(isActive || pathname.startsWith("/trials/"))}>
              <ListChecks aria-hidden size={16} /> Runs
            </NavLink>
            <NavLink to="/compare" className={({ isActive }) => navClass(isActive)}>
              <GitCompareArrows aria-hidden size={16} /> Compare
            </NavLink>
          </nav>
          <div role="status" title={details} className="ml-auto flex items-center gap-2 text-xs text-stone-200">
            <span className={`size-2 rounded-full ${healthy ? "bg-emerald-400" : health === null ? "bg-stone-400" : health === "offline" ? "bg-red-400" : "bg-amber-400"}`} />
            <Activity aria-hidden size={14} className="hidden sm:block" />
            {label}
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-[1480px] px-4 pb-12 pt-7 sm:px-8 sm:pt-9">
        <Outlet />
      </main>
    </>
  );
}
