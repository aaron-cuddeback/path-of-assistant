import type {
  AttachedBuildElement,
  CharacterMemory,
  ChatComparison,
  MobalyticsBuild,
  PassivePlan,
  SessionDetail,
  SessionSummary,
  SourceCitation,
  StoredMessage,
  StreamEvent,
} from "./api";

export interface ChatUIMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  attachedElements?: AttachedBuildElement[];
  images?: string[];
  statuses?: string[];
  sources?: SourceCitation[];
  comparisons?: ChatComparison[];
  passivePlan?: PassivePlan | null;
  isStreaming?: boolean;
  error?: string;
}

export const EMPTY_CHARACTER_MEMORY: CharacterMemory = {
  class_name: "",
  ascendancy: "",
  level_or_stage: "",
  main_skills: [],
  equipped_items: [],
  passive_nodes: [],
  notes: "",
};

export const CHAT_MESSAGE_WINDOW_SIZE = 60;

export interface ChatWorkbenchState {
  sessions: SessionSummary[];
  activeSessionId: string | null;
  activeEnvKey: string;
  activeEnvTitle: string;
  activeTitle: string;
  activeMemory: CharacterMemory;
  loadedBuild: MobalyticsBuild | null;
  activeVariantIdx: number;
  mobaUrl: string;
  mobaLoading: boolean;
  mobaError: string | null;
  overlayLaunching: boolean;
  overlayStatus: string | null;
  undoingLocal: boolean;
  messages: ChatUIMessage[];
  visibleCount: number;
  isStreaming: boolean;
}

export const INITIAL_CHAT_WORKBENCH_STATE: ChatWorkbenchState = {
  sessions: [],
  activeSessionId: null,
  activeEnvKey: "general",
  activeEnvTitle: "General",
  activeTitle: "New Build Session",
  activeMemory: EMPTY_CHARACTER_MEMORY,
  loadedBuild: null,
  activeVariantIdx: 0,
  mobaUrl: "",
  mobaLoading: false,
  mobaError: null,
  overlayLaunching: false,
  overlayStatus: null,
  undoingLocal: false,
  messages: [],
  visibleCount: CHAT_MESSAGE_WINDOW_SIZE,
  isStreaming: false,
};

export type ChatWorkbenchFlags = Partial<
  Pick<
    ChatWorkbenchState,
    | "mobaUrl"
    | "mobaLoading"
    | "mobaError"
    | "overlayLaunching"
    | "overlayStatus"
    | "undoingLocal"
    | "activeVariantIdx"
  >
>;

export type ChatWorkbenchAction =
  | { type: "sessions_loaded"; sessions: SessionSummary[] }
  | { type: "session_prepended"; session: SessionSummary }
  | { type: "session_updated"; session: SessionSummary }
  | {
      type: "session_applied";
      detail: SessionDetail;
      fallbackEnvKey?: string;
      fallbackEnvTitle?: string;
    }
  | { type: "session_reset_empty" }
  | { type: "build_imported"; build: MobalyticsBuild }
  | { type: "build_refreshed"; build: MobalyticsBuild | null; memory?: CharacterMemory }
  | { type: "build_equipped"; build: MobalyticsBuild }
  | {
      type: "stream_started";
      userMsg: ChatUIMessage;
      assistantPlaceholder: ChatUIMessage;
    }
  | { type: "stream_event"; assistantId: string; event: StreamEvent }
  | { type: "stream_error"; assistantId: string; message: string }
  | { type: "stream_detached" }
  | { type: "stream_finished" }
  | { type: "messages_set"; updater: (prev: ChatUIMessage[]) => ChatUIMessage[] }
  | { type: "visible_count_stepped"; visibleCount: number }
  | { type: "flags_patched"; patch: ChatWorkbenchFlags };

function orEmpty<T>(items: T[] | undefined): T[] {
  return items ? items : [];
}

function orDefaultMemory(memory: CharacterMemory | undefined): CharacterMemory {
  return memory ? memory : EMPTY_CHARACTER_MEMORY;
}

function pickNonEmptyText(primary: string, fallback: string): string {
  return primary ? primary : fallback;
}

function prependUniqueSession(
  sessions: SessionSummary[],
  session: SessionSummary
): SessionSummary[] {
  return [session, ...sessions.filter((item) => item.id !== session.id)];
}

function mergeUpdatedSession(
  current: SessionSummary,
  updated: SessionSummary
): SessionSummary {
  if (current.id !== updated.id) return current;
  return {
    ...current,
    title: updated.title,
    character_memory: updated.character_memory,
    updated_at: updated.updated_at,
  };
}

function toSessionMessages(session: SessionDetail): ChatUIMessage[] {
  return orEmpty(session.messages).map(storedMessageToChatUIMessage);
}

export function normalizeChatEnvTitle(envTitle?: string): string {
  if (envTitle && envTitle !== "Genel / Serbest") return envTitle;
  return "General";
}

export function storedMessageToChatUIMessage(m: StoredMessage): ChatUIMessage {
  return {
    id: m.id,
    role: m.role,
    content: m.content,
    sources: orEmpty(m.sources),
    comparisons: orEmpty(m.comparisons),
    passivePlan: m.passive_plan,
    statuses: orEmpty(m.statuses),
  };
}

function appendStatusIfNew(msg: ChatUIMessage, label: string): ChatUIMessage {
  const existing = msg.statuses ?? [];
  if (existing[existing.length - 1] === label) return msg;
  return { ...msg, statuses: [...existing, label] };
}

function applyTerminalEvent(msg: ChatUIMessage, event: StreamEvent): ChatUIMessage {
  if (event.type === "done") return { ...msg, isStreaming: false };
  if (event.type === "error") return { ...msg, isStreaming: false, error: event.message };
  return msg;
}

function applyMetaEvent(msg: ChatUIMessage, event: StreamEvent): ChatUIMessage {
  if (event.type === "passive_plan") return { ...msg, passivePlan: event.plan };
  if (event.type === "citations") return { ...msg, sources: event.sources };
  return applyTerminalEvent(msg, event);
}

export function applyStreamEventToChatMessage(
  msg: ChatUIMessage,
  event: StreamEvent
): ChatUIMessage {
  if (event.type === "status") return appendStatusIfNew(msg, event.label);
  if (event.type === "token") return { ...msg, content: msg.content + event.text };
  if (event.type === "comparisons") return { ...msg, comparisons: event.comparisons };
  return applyMetaEvent(msg, event);
}

function applySessionUpdated(
  state: ChatWorkbenchState,
  updated: SessionSummary
): ChatWorkbenchState {
  const sessions = state.sessions.map((s) => mergeUpdatedSession(s, updated));
  if (state.activeSessionId !== updated.id) return { ...state, sessions };
  return {
    ...state,
    activeTitle: updated.title,
    activeMemory: orDefaultMemory(updated.character_memory),
    sessions,
  };
}

function applySessionLoaded(
  state: ChatWorkbenchState,
  action: Extract<ChatWorkbenchAction, { type: "session_applied" }>
): ChatWorkbenchState {
  const build = action.detail.loaded_build ?? null;
  const fallbackKey = action.fallbackEnvKey ?? "general";
  const fallbackTitle = action.fallbackEnvTitle ?? normalizeChatEnvTitle(action.detail.env_title);
  return {
    ...state,
    activeSessionId: action.detail.id,
    activeEnvKey: pickNonEmptyText(action.detail.env_key, fallbackKey),
    activeEnvTitle: fallbackTitle,
    activeTitle: action.detail.title,
    activeMemory: orDefaultMemory(action.detail.character_memory),
    loadedBuild: build,
    mobaUrl: build ? build.url : "",
    activeVariantIdx: 0,
    visibleCount: CHAT_MESSAGE_WINDOW_SIZE,
    messages: toSessionMessages(action.detail),
  };
}

function applySessionReset(state: ChatWorkbenchState): ChatWorkbenchState {
  return {
    ...state,
    activeSessionId: null,
    activeEnvKey: "general",
    activeEnvTitle: "General",
    activeTitle: "New Build Session",
    activeMemory: EMPTY_CHARACTER_MEMORY,
    loadedBuild: null,
    messages: [],
  };
}

function applyBuildImported(
  state: ChatWorkbenchState,
  build: MobalyticsBuild
): ChatWorkbenchState {
  const next: ChatWorkbenchState = {
    ...state,
    loadedBuild: build,
    activeVariantIdx: 0,
  };
  const session = build.session;
  if (!session) return next;
  return {
    ...next,
    activeSessionId: session.id,
    activeEnvKey: pickNonEmptyText(session.env_key, build.url),
    activeEnvTitle: pickNonEmptyText(session.env_title, build.title),
    activeTitle: session.title,
    activeMemory: orDefaultMemory(session.character_memory),
    messages: toSessionMessages(session),
    sessions: prependUniqueSession(state.sessions, session),
  };
}

function applyStreamEvent(
  state: ChatWorkbenchState,
  assistantId: string,
  event: StreamEvent
): ChatWorkbenchState {
  if (event.type === "build_updated") {
    if (event.session_id !== state.activeSessionId) return state;
    return {
      ...state,
      loadedBuild: event.loaded_build ?? null,
      activeMemory: orDefaultMemory(event.character_memory),
    };
  }
  if (event.type === "session_updated") {
    const s = event.session;
    return {
      ...state,
      activeTitle: s.title,
      activeMemory: orDefaultMemory(s.character_memory),
      sessions: prependUniqueSession(state.sessions, s),
    };
  }
  return {
    ...state,
    messages: state.messages.map((msg) =>
      msg.id === assistantId ? applyStreamEventToChatMessage(msg, event) : msg
    ),
  };
}

function reduceSessionList(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState | null {
  if (action.type === "sessions_loaded") return { ...state, sessions: action.sessions };
  if (action.type === "session_prepended") {
    return { ...state, sessions: prependUniqueSession(state.sessions, action.session) };
  }
  if (action.type === "session_updated") return applySessionUpdated(state, action.session);
  return null;
}

function reduceSessionSelection(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState | null {
  if (action.type === "session_applied") return applySessionLoaded(state, action);
  if (action.type === "session_reset_empty") return applySessionReset(state);
  return null;
}

function reduceBuild(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState | null {
  if (action.type === "build_imported") return applyBuildImported(state, action.build);
  if (action.type === "build_refreshed") {
    return {
      ...state,
      loadedBuild: action.build,
      activeMemory: orDefaultMemory(action.memory),
    };
  }
  if (action.type === "build_equipped") return { ...state, loadedBuild: action.build };
  return null;
}

function reduceStreamLifecycle(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState | null {
  if (action.type === "stream_started") {
    return {
      ...state,
      messages: [...state.messages, action.userMsg, action.assistantPlaceholder],
      isStreaming: true,
    };
  }
  if (action.type === "stream_detached") {
    return {
      ...state,
      isStreaming: false,
      messages: state.messages.map((m) => (m.isStreaming ? { ...m, isStreaming: false } : m)),
    };
  }
  if (action.type === "stream_finished") return { ...state, isStreaming: false };
  return null;
}

function reduceStreamData(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState | null {
  if (action.type === "stream_event") {
    return applyStreamEvent(state, action.assistantId, action.event);
  }
  if (action.type === "stream_error") {
    return {
      ...state,
      messages: state.messages.map((m) =>
        m.id === action.assistantId ? { ...m, isStreaming: false, error: action.message } : m
      ),
    };
  }
  return null;
}

function reduceUi(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState {
  if (action.type === "messages_set") {
    return { ...state, messages: action.updater(state.messages) };
  }
  if (action.type === "visible_count_stepped") {
    return { ...state, visibleCount: action.visibleCount };
  }
  if (action.type === "flags_patched") return { ...state, ...action.patch };
  return state;
}

function reduceCoreState(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState | null {
  return (
    reduceSessionList(state, action) ??
    reduceSessionSelection(state, action) ??
    reduceBuild(state, action)
  );
}

function reduceTransientState(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState {
  return (
    reduceStreamLifecycle(state, action) ??
    reduceStreamData(state, action) ??
    reduceUi(state, action)
  );
}

export function chatWorkbenchReducer(
  state: ChatWorkbenchState,
  action: ChatWorkbenchAction
): ChatWorkbenchState {
  return reduceCoreState(state, action) ?? reduceTransientState(state, action);
}
