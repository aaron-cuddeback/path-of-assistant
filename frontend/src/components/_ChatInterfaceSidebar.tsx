"use client";

import React, { useCallback, useState, type MouseEvent } from "react";
import {
  ChevronDown,
  ChevronRight,
  FolderKanban,
  MessageSquare,
  Plus,
  Sparkles,
  Swords,
  Trash2,
} from "lucide-react";
import type { SessionSummary } from "@/lib/api";
import {
  type EnvGroup,
  type TranslateFn,
  shownTitle,
  summarizeMemory,
} from "./_ChatInterfaceHelpers";

export interface ChatInterfaceSidebarProps {
  envGroups: EnvGroup[];
  activeEnvKey: string;
  activeSessionId: string | null;
  onNewSession: (envKey: string, envTitle: string) => void;
  onLoadSession: (sessionId: string) => void;
  onDeleteSession: (e: MouseEvent, sessionId: string) => void;
  locName: (name: string) => string;
  t: TranslateFn;
}

interface SessionRowProps {
  session: SessionSummary;
  isActive: boolean;
  onLoadSession: (sessionId: string) => void;
  onDeleteSession: (e: MouseEvent, sessionId: string) => void;
  locName: (name: string) => string;
  t: TranslateFn;
}

function sessionRowTone(isActive: boolean): string {
  return isActive
    ? "bg-[#220e11] text-[#f5e7d3] ring-1 ring-[#7a282c]/70"
    : "text-[#b8a5a6] hover:bg-[#160b0d]";
}

function SessionRow({
  session,
  isActive,
  onLoadSession,
  onDeleteSession,
  locName,
  t,
}: SessionRowProps) {
  const badge = summarizeMemory(session.character_memory, t, locName);
  const title = shownTitle(session.title, t);

  return (
    <div
      onClick={() => onLoadSession(session.id)}
      className={`group flex cursor-pointer items-start justify-between gap-1.5 rounded px-2 py-1.5 transition ${sessionRowTone(isActive)}`}
    >
      <div className="min-w-0 flex-1">
        <div className="flex items-start gap-1.5">
          <MessageSquare className="mt-0.5 h-3 w-3 shrink-0 text-[#c89b54]" />
          <span
            className="line-clamp-2 min-w-0 break-words text-[11px] font-medium"
            title={title}
          >
            {title}
          </span>
        </div>
        {badge && (
          <div className="mt-0.5 truncate pl-4 text-[10px] text-[#8c7375]">
            {badge}
          </div>
        )}
      </div>
      <button
        onClick={(e) => onDeleteSession(e, session.id)}
        className="rounded p-0.5 text-[#786062] opacity-0 hover:bg-[#2a0f12] hover:text-[#f2a7a7] group-hover:opacity-100"
        title={t("nav.delete_session")}
      >
        <Trash2 className="h-3 w-3" />
      </button>
    </div>
  );
}

interface EnvGroupHeaderProps {
  group: EnvGroup;
  isCollapsed: boolean;
  onToggleEnv: (envKey: string) => void;
  onNewSession: (envKey: string, envTitle: string) => void;
  t: TranslateFn;
}

function EnvIconBadge({ isBuildEnv }: { isBuildEnv: boolean }) {
  if (isBuildEnv) {
    return <Swords className="h-3.5 w-3.5 shrink-0 text-[#e05252]" />;
  }
  return <Sparkles className="h-3.5 w-3.5 shrink-0 text-[#e2b66d]" />;
}

function EnvGroupHeader({
  group,
  isCollapsed,
  onToggleEnv,
  onNewSession,
  t,
}: EnvGroupHeaderProps) {
  const title = shownTitle(group.envTitle, t);
  const Chevron = isCollapsed ? ChevronRight : ChevronDown;

  return (
    <div className="flex items-center justify-between gap-1 px-2 py-1.5">
      <button
        onClick={() => onToggleEnv(group.envKey)}
        className="flex min-w-0 flex-1 items-center gap-1.5 text-left"
      >
        <Chevron className="h-3.5 w-3.5 shrink-0 text-[#8c6e70]" />
        <EnvIconBadge isBuildEnv={group.isBuildEnv} />
        <span
          className="line-clamp-2 min-w-0 break-words text-[11px] font-semibold text-[#f0e5d8]"
          title={title}
        >
          {title}
        </span>
      </button>
      <button
        onClick={() => onNewSession(group.envKey, group.envTitle)}
        className="rounded p-1 text-[#9c8284] hover:bg-[#1f0e11] hover:text-[#e2b66d]"
        title={t("nav.new_chat_in", { name: title })}
      >
        <Plus className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

interface EnvGroupCardProps {
  group: EnvGroup;
  isCollapsed: boolean;
  isActiveEnv: boolean;
  activeSessionId: string | null;
  onToggleEnv: (envKey: string) => void;
  onNewSession: (envKey: string, envTitle: string) => void;
  onLoadSession: (sessionId: string) => void;
  onDeleteSession: (e: MouseEvent, sessionId: string) => void;
  locName: (name: string) => string;
  t: TranslateFn;
}

function envCardTone(isActiveEnv: boolean): string {
  return isActiveEnv
    ? "border-[#4a2023] bg-[#100809]/90"
    : "border-[#221113] bg-[#0b0708]/70";
}

function EnvGroupCard({
  group,
  isCollapsed,
  isActiveEnv,
  activeSessionId,
  onToggleEnv,
  onNewSession,
  onLoadSession,
  onDeleteSession,
  locName,
  t,
}: EnvGroupCardProps) {
  return (
    <div className={`rounded-md border ${envCardTone(isActiveEnv)}`}>
      <EnvGroupHeader
        group={group}
        isCollapsed={isCollapsed}
        onToggleEnv={onToggleEnv}
        onNewSession={onNewSession}
        t={t}
      />
      {!isCollapsed && (
        <div className="space-y-0.5 border-t border-[#1e0f11] p-1">
          {group.sessions.map((session) => (
            <SessionRow
              key={session.id}
              session={session}
              isActive={session.id === activeSessionId}
              onLoadSession={onLoadSession}
              onDeleteSession={onDeleteSession}
              locName={locName}
              t={t}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function SidebarHeader({
  onNewSession,
  t,
}: {
  onNewSession: (envKey: string, envTitle: string) => void;
  t: TranslateFn;
}) {
  return (
    <div className="flex items-center justify-between border-b border-[#2a1618] px-3 py-3">
      <div className="flex items-center gap-1.5">
        <FolderKanban className="h-3.5 w-3.5 text-[#dfba78]" />
        <span className="font-display text-xs font-semibold text-[#dfba78]">
          {t("nav.environments")}
        </span>
      </div>
      <button
        onClick={() => onNewSession("general", "General")}
        className="inline-flex items-center gap-1 rounded border border-[#4a2225] bg-[#190e10] px-2 py-1 text-[11px] font-medium text-[#f3e9dc] transition hover:border-[#9a2c2c]"
        title={t("nav.new_chat_in", { name: t("nav.general") })}
      >
        <Plus className="h-3 w-3" />
        {t("nav.new_chat")}
      </button>
    </div>
  );
}

interface SidebarContentProps extends ChatInterfaceSidebarProps {
  collapsedEnvs: Record<string, boolean>;
  onToggleEnv: (envKey: string) => void;
}

function SidebarContent(props: SidebarContentProps) {
  if (props.envGroups.length === 0) {
    return (
      <div className="px-2 py-6 text-center text-xs text-[#7c6a66]">
        {props.t("nav.no_sessions")}
      </div>
    );
  }
  return props.envGroups.map((group) => (
    <EnvGroupCard
      key={group.envKey}
      group={group}
      isCollapsed={Boolean(props.collapsedEnvs[group.envKey])}
      isActiveEnv={group.envKey === props.activeEnvKey}
      activeSessionId={props.activeSessionId}
      onToggleEnv={props.onToggleEnv}
      onNewSession={props.onNewSession}
      onLoadSession={props.onLoadSession}
      onDeleteSession={props.onDeleteSession}
      locName={props.locName}
      t={props.t}
    />
  ));
}

function ChatInterfaceSidebar(props: ChatInterfaceSidebarProps) {
  const [collapsedEnvs, setCollapsedEnvs] = useState<Record<string, boolean>>({});
  const handleToggleEnv = useCallback((envKey: string) => {
    setCollapsedEnvs((prev) => ({
      ...prev,
      [envKey]: !prev[envKey],
    }));
  }, []);

  return (
    <aside className="flex w-60 shrink-0 flex-col border-r border-[#2a1618] bg-[#080506]/95">
      <SidebarHeader onNewSession={props.onNewSession} t={props.t} />
      <div className="flex-1 space-y-2.5 overflow-y-auto p-2">
        <SidebarContent
          {...props}
          collapsedEnvs={collapsedEnvs}
          onToggleEnv={handleToggleEnv}
        />
      </div>
    </aside>
  );
}

export default React.memo(ChatInterfaceSidebar);
