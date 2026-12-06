"use client";

import { ChartPie, ListChecks, Network } from "lucide-react";
import type { ReactNode } from "react";
import { useI18n } from "@/lib/i18n";

const TABS = [
  { id: "issues", icon: ListChecks },
  { id: "charts", icon: ChartPie },
  { id: "graph", icon: Network },
] as const;

export type AnalysisTab = typeof TABS[number]["id"];

type Props = {
  tab: AnalysisTab;
  onTab: (tab: AnalysisTab) => void;
  children: ReactNode;
};

export function AnalysisView({ tab, onTab, children }: Props) {
  const { t } = useI18n();
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div role="tablist" aria-label={t.nav.analysis} className="flex shrink-0 flex-wrap gap-1 border-b border-white/[0.07] px-3 pt-2 md:px-6">
        {TABS.map(({ id, icon: Icon }, index) => (
          <button
            key={id}
            id={`analysis-tab-${id}`}
            type="button"
            role="tab"
            aria-selected={tab === id}
            aria-controls={`analysis-panel-${id}`}
            tabIndex={tab === id ? 0 : -1}
            onClick={() => onTab(id)}
            onKeyDown={(event) => {
              const target = {
                ArrowLeft: (index + TABS.length - 1) % TABS.length,
                ArrowRight: (index + 1) % TABS.length,
                Home: 0,
                End: TABS.length - 1,
              }[event.key];
              if (target === undefined) return;
              event.preventDefault();
              const next = TABS[target].id;
              onTab(next);
              document.getElementById(`analysis-tab-${next}`)?.focus();
            }}
            className={`-mb-px flex items-center gap-1.5 rounded-t-md border-b-2 px-3 py-2 text-sm transition focus-visible:outline-2 focus-visible:outline-blue-400 ${tab === id ? "border-blue-400 text-white" : "border-transparent text-zinc-400 hover:text-zinc-200"}`}
          >
            <Icon className="size-4" />{t.nav[id]}
          </button>
        ))}
      </div>
      {TABS.map(({ id }) => (
        <div
          key={id}
          id={`analysis-panel-${id}`}
          role="tabpanel"
          aria-labelledby={`analysis-tab-${id}`}
          hidden={tab !== id}
          className={tab === id ? "flex min-h-0 flex-1 flex-col" : undefined}
        >
          {tab === id && children}
        </div>
      ))}
    </div>
  );
}
