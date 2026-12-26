export const title = "Path of Building 2 worker lifecycle";

export const colors = {
  idle: "blue",
  starting: "yellow",
  active: "teal",
  recovery: "orange",
  paused: "pink",
};

const WORKER_GROUPS = {
  booting: "starting",
  running: "active",
  crashed_idle: "recovery",
};

const WORKER_STATES = {
  booting: "Starting sandboxed worker",
  crashed_idle: "Crashed while idle",
};

const STEP_LABELS = {
  BootSucceeds: "worker reports ready",
  BootFailsCleanedUp: "boot fails, clean up and pause",
  KeyboardInterruptCleanedUp: "interrupt stops boot and cleans up",
  EquipBegins: "begin item equip",
  EquipOrCompareFinishes: "equip finishes and reloads build",
  WorkerDiesWhileIdle: "worker exits while idle",
  IdleCrashCleanedBeforeRestart: "clean stale temp dir and handle",
  BackoffExpires: "pause expires",
  ShutdownCleanly: "shut down cleanly",
  CallerChecksAvailable: "check engine availability",
  CallerAbortsWhenBackedOff: "abort request while paused",
  EnvironmentChanges: "sandbox availability changes",
};

function runningState(v) {
  return v.loaded_build_ok ? "Running" : "Swapping equipped item";
}

function labelSpawn(from) {
  if (from.caller_step === "retrying") return "retry sandboxed worker start";
  if (from.worker === "crashed_idle") return "clean stale resources and restart";
  return "start sandboxed worker";
}

function labelStartFailure(from) {
  return from.caller_step === "retrying"
    ? "retry start fails, pause"
    : "sandbox or startup fails, pause";
}

function labelMidRequestCrash(_from, to) {
  return to.backed_off
    ? "crash on retry, clean up and pause"
    : "crash mid-request, clean up and retry";
}

const DYNAMIC_STEP_LABELS = {
  EnsureStartedBeginsSpawn: labelSpawn,
  EnsureStartedFailsSandboxOrPopen: labelStartFailure,
  WarmUpFailsAndBacksOff: labelStartFailure,
  WorkerCrashesMidRequest: labelMidRequestCrash,
};

export function group(v) {
  if (v.backed_off) return "paused";
  if (v.worker in WORKER_GROUPS) return WORKER_GROUPS[v.worker];
  return v.caller_step === "retrying" ? "recovery" : "idle";
}

export function state(v) {
  if (v.backed_off) return "Paused after failure";
  if (v.worker === "running") return runningState(v);
  if (v.worker in WORKER_STATES) return WORKER_STATES[v.worker];
  return v.caller_step === "retrying" ? "Retrying once" : "Stopped";
}

export function step(action, from, to) {
  if (action in STEP_LABELS) return STEP_LABELS[action];
  if (action in DYNAMIC_STEP_LABELS) return DYNAMIC_STEP_LABELS[action](from, to);
  return "worker state changes";
}
