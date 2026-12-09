"use client";

import { Loader2, MessageSquareText, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import type { ChatThread } from "@/lib/api";
import { useI18n } from "@/lib/i18n";

/** What the app gives the conversation list: the project's conversations, the one on screen (null: a new one not
 * asked anything yet), the one an answer is on its way to, and what to do. */
export type ChatControls = {
  threads: ChatThread[];
  current: string | null;
  answering: string | null;
  onNew: () => void;
  onOpen: (id: string) => void;
  onRename: (id: string, title: string) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
};

type Group = "today" | "yesterday" | "week" | "month" | "older";
const GROUPS: Group[] = ["today", "yesterday", "week", "month", "older"];
const DAY = 86_400_000;

function groupOf(iso: string, now: Date): Group {
  const t = new Date(iso).getTime();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  return t >= today ? "today" : t >= today - DAY ? "yesterday" : t >= today - 6 * DAY ? "week" : t >= today - 29 * DAY ? "month" : "older";
}

/** The project's conversations, the one written to last first, grouped by when; each can be opened, renamed (in place)
 * and deleted (asked under its row). `query` filters them by title. */
export function ChatList({ chats, query }: { chats: ChatControls; query: string }) {
  const { t } = useI18n();
  const s = t.chats;
  const [editing, setEditing] = useState<{ id: string; title: string } | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const now = new Date();
  const q = query.trim().toLowerCase();
  const shown = chats.threads.filter((x) => !q || (x.title || s.untitled).toLowerCase().includes(q));
  const unsaved = chats.current === null || !chats.threads.some((x) => x.id === chats.current);
  const when = (iso: string) => {
    const d = new Date(iso);
    return groupOf(iso, now) === "today" ? d.toLocaleTimeString(t.locale, { timeStyle: "short" }) : d.toLocaleDateString(t.locale, { dateStyle: "short" });
  };

  async function save() {
    if (!editing) return;
    const { id, title } = editing;
    setEditing(null);
    const name = title.trim();
    if (!name || name === chats.threads.find((x) => x.id === id)?.title) return;
    try { setError(null); await chats.onRename(id, name); } catch (e) { setError((e as Error).message); }
  }

  async function remove(id: string) {
    setConfirming(null);
    try { setError(null); await chats.onDelete(id); } catch (e) { setError((e as Error).message); }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="mt-3 px-3">
        <button onClick={chats.onNew} disabled={chats.current === null /* already on a new one */}
          className="flex w-full items-center gap-2 rounded-md border border-white/10 px-3 py-2 text-sm text-zinc-200 transition hover:bg-white/[0.06] disabled:opacity-50">
          <Plus className="size-4" />{s.new}
        </button>
      </div>
      {error && <p className="mx-4 mt-2 rounded-md bg-rose-500/10 px-2.5 py-1.5 text-xs text-rose-200">{error}</p>}
      <ul className="mt-2 flex-1 overflow-y-auto px-3 pb-4 pt-1.5" aria-label={s.heading}>
        {unsaved && !q && (
          <li>
            <div className="flex items-center gap-2.5 rounded-md bg-blue-500/10 px-3 py-2 text-sm text-white ring-1 ring-blue-400/30">
              {chats.answering !== null && chats.answering === chats.current ? <Loader2 className="size-4 shrink-0 animate-spin text-blue-300" />
                : <MessageSquareText className="size-4 shrink-0 text-blue-300" />}
              <span className="truncate">{s.untitled}</span>
            </div>
          </li>
        )}
        {!shown.length && !unsaved && <li className="px-3 py-6 text-center text-xs text-zinc-600">{q ? t.sidebar.noMatch : s.empty}</li>}
        {GROUPS.map((g) => {
          const rows = shown.filter((x) => groupOf(x.updated, now) === g);
          if (!rows.length) return null;
          return (
            <li key={g} className="mt-3 first:mt-1">
              <p className="px-3 pb-1 text-[11px] font-medium uppercase tracking-wider text-zinc-600">{s.groups[g]}</p>
              <ul className="space-y-0.5">
                {rows.map((x) => {
                  const active = x.id === chats.current;
                  const title = x.title || s.untitled;
                  return (
                    <li key={x.id}>
                      {editing?.id === x.id ? (
                        <input autoFocus value={editing.title} aria-label={s.rename} maxLength={80}
                          onChange={(e) => setEditing({ id: x.id, title: e.target.value })}
                          onKeyDown={(e) => { if (e.key === "Enter") save(); if (e.key === "Escape") setEditing(null); }}
                          onBlur={save}
                          className="w-full rounded-md border border-blue-400/50 bg-zinc-900 px-3 py-2 text-sm text-zinc-100 outline-none" />
                      ) : (
                        <div className={`group flex items-center rounded-md transition-colors ${active ? "bg-blue-500/10 text-white ring-1 ring-blue-400/30" : "text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200"}`}>
                          <button onClick={() => onOpen(x.id)} aria-current={active ? "true" : undefined} title={title}
                            className="flex min-w-0 flex-1 items-center gap-2.5 px-3 py-2 text-left">
                            {chats.answering === x.id ? <Loader2 className="size-4 shrink-0 animate-spin text-blue-300" />
                              : <MessageSquareText className={`size-4 shrink-0 ${active ? "text-blue-300" : ""}`} />}
                            <span className="min-w-0 flex-1 truncate text-sm">{title}</span>
                            <span className="shrink-0 text-[11px] text-zinc-600 group-hover:hidden group-focus-within:hidden">{when(x.updated)}</span>
                          </button>
                          <button onClick={() => setEditing({ id: x.id, title: x.title })} title={s.rename} aria-label={s.rename}
                            className="hidden rounded-md p-1 text-zinc-500 hover:bg-white/10 hover:text-white focus:block group-hover:block group-focus-within:block">
                            <Pencil className="size-3.5" />
                          </button>
                          <button onClick={() => setConfirming(x.id)} disabled={chats.answering === x.id} title={s.remove} aria-label={s.remove}
                            className="mr-1 hidden rounded-md p-1 text-zinc-500 hover:bg-white/10 hover:text-rose-300 focus:block group-hover:block group-focus-within:block disabled:opacity-30">
                            <Trash2 className="size-3.5" />
                          </button>
                        </div>
                      )}
                      {confirming === x.id && (
                        <div role="alertdialog" aria-label={s.removeTitle(title)} onKeyDown={(e) => { if (e.key === "Escape") setConfirming(null); }}
                          className="mx-1 mb-1 mt-1 rounded-md border border-rose-400/30 bg-rose-500/[0.06] p-3 text-xs">
                          <p className="flex items-start gap-1.5 font-medium text-zinc-100">
                            <Trash2 className="mt-px size-3.5 shrink-0 text-rose-300" /><span className="min-w-0 break-words">{s.removeTitle(title)}</span>
                          </p>
                          <p className="mt-1 leading-relaxed text-zinc-400">{s.removeBody}</p>
                          <div className="mt-2.5 flex justify-end gap-2">
                            <button autoFocus onClick={() => setConfirming(null)} className="rounded-md px-2.5 py-1 text-zinc-300 hover:bg-white/10">{t.sidebar.cancel}</button>
                            <button onClick={() => remove(x.id)} className="rounded-md bg-rose-600 px-2.5 py-1 font-medium text-snow hover:bg-rose-500">{s.removeButton}</button>
                          </div>
                        </div>
                      )}
                    </li>
                  );
                })}
              </ul>
            </li>
          );
        })}
      </ul>
    </div>
  );

  function onOpen(id: string) {
    setConfirming(null);
    if (id !== chats.current) chats.onOpen(id);
  }
}
