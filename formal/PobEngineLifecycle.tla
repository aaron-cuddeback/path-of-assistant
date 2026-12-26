---- MODULE PobEngineLifecycle ----
(*
  Every invariant reads only structural state variables primed in Next.
*)

EXTENDS Integers, Sequences

VARIABLES
    worker,
    proc_alive,
    user_dir_exists,
    job_handle_open,
    sandbox_ok,
    sandbox_wrapped,
    backed_off,
    caller_step,
    spawn_count,
    loaded_build_ok

vars == <<
    worker,
    proc_alive,
    user_dir_exists,
    job_handle_open,
    sandbox_ok,
    sandbox_wrapped,
    backed_off,
    caller_step,
    spawn_count,
    loaded_build_ok
>>

Init ==
    /\ worker = "stopped"
    /\ proc_alive = FALSE
    /\ user_dir_exists = FALSE
    /\ job_handle_open = FALSE
    /\ sandbox_ok \in BOOLEAN
    /\ sandbox_wrapped = FALSE
    /\ backed_off = FALSE
    /\ caller_step = "idle"
    /\ spawn_count = 0
    /\ loaded_build_ok = TRUE

EnvironmentChanges ==
    /\ worker = "stopped"
    /\ caller_step = "idle"
    /\ ~proc_alive
    /\ sandbox_ok' \in BOOLEAN
    /\ UNCHANGED <<worker, proc_alive, user_dir_exists, job_handle_open, sandbox_wrapped, backed_off, caller_step, spawn_count, loaded_build_ok>>

CallerChecksAvailable ==
    /\ caller_step = "idle"
    /\ ~backed_off
    /\ caller_step' = "checked_avail"
    /\ spawn_count' = 0
    /\ UNCHANGED <<worker, proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, backed_off, loaded_build_ok>>

CallerAbortsWhenBackedOff ==
    /\ caller_step \in {"checked_avail", "retrying"}
    /\ backed_off
    /\ caller_step' = "idle"
    /\ UNCHANGED <<worker, proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, backed_off, spawn_count, loaded_build_ok>>

EnsureStartedBeginsSpawn ==
    /\ caller_step \in {"checked_avail", "retrying"}
    /\ ~backed_off
    /\ sandbox_ok
    /\ worker \in {"stopped", "boot_failed", "crashed_idle"}
    /\ spawn_count < 2
    /\ worker' = "booting"
    /\ proc_alive' = TRUE
    /\ user_dir_exists' = TRUE
    /\ job_handle_open' = TRUE
    /\ sandbox_wrapped' = TRUE
    /\ spawn_count' = spawn_count + 1
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, backed_off, caller_step>>

BootSucceeds ==
    /\ worker = "booting"
    /\ proc_alive
    /\ sandbox_wrapped
    /\ worker' = "running"
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, backed_off, caller_step, spawn_count>>

BootFailsCleanedUp ==
    /\ worker = "booting"
    /\ worker' = "boot_failed"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ backed_off' = TRUE
    /\ caller_step' = "idle"
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, spawn_count>>

KeyboardInterruptCleanedUp ==
    /\ worker = "booting"
    /\ worker' = "boot_failed"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ caller_step' = "idle"
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, backed_off, spawn_count>>

EnsureStartedFailsSandboxOrPopen ==
    /\ caller_step \in {"checked_avail", "retrying"}
    /\ ~backed_off
    /\ worker \in {"stopped", "boot_failed", "crashed_idle"}
    /\ worker' = IF sandbox_ok THEN "stopped" ELSE "boot_failed"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ backed_off' = TRUE
    /\ caller_step' = "idle"
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, spawn_count>>

WarmUpFailsAndBacksOff ==
    /\ worker \in {"stopped", "boot_failed", "crashed_idle"}
    /\ caller_step = "idle"
    /\ ~backed_off
    /\ worker' = "boot_failed"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ backed_off' = TRUE
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, caller_step, spawn_count>>

EquipBegins ==
    /\ caller_step \in {"checked_avail", "retrying"}
    /\ ~backed_off
    /\ worker = "running"
    /\ loaded_build_ok' = FALSE
    /\ UNCHANGED <<worker, proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, backed_off, caller_step, spawn_count>>

EquipOrCompareFinishes ==
    /\ caller_step \in {"checked_avail", "retrying"}
    /\ ~backed_off
    /\ worker = "running"
    /\ caller_step' = "idle"
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<worker, proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, backed_off, spawn_count>>

WorkerCrashesMidRequest ==
    /\ caller_step \in {"checked_avail", "retrying"}
    /\ ~backed_off
    /\ worker = "running"
    /\ worker' = "stopped"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ loaded_build_ok' = TRUE
    /\ caller_step' = IF caller_step = "checked_avail" THEN "retrying" ELSE "idle"
    /\ backed_off' = IF caller_step = "checked_avail" THEN backed_off ELSE TRUE
    /\ UNCHANGED <<sandbox_ok, spawn_count>>

WorkerDiesWhileIdle ==
    /\ worker = "running"
    /\ caller_step = "idle"
    /\ worker' = "crashed_idle"
    /\ proc_alive' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<user_dir_exists, job_handle_open, sandbox_ok, backed_off, caller_step, spawn_count>>

IdleCrashCleanedBeforeRestart ==
    /\ worker = "crashed_idle"
    /\ caller_step \in {"idle", "checked_avail", "retrying"}
    /\ worker' = "stopped"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, backed_off, caller_step, spawn_count>>

BackoffExpires ==
    /\ backed_off
    /\ caller_step = "idle"
    /\ backed_off' = FALSE
    /\ spawn_count' = 0
    /\ worker' = IF worker = "boot_failed" THEN "stopped" ELSE worker
    /\ UNCHANGED <<proc_alive, user_dir_exists, job_handle_open, sandbox_ok, sandbox_wrapped, caller_step, loaded_build_ok>>

ShutdownCleanly ==
    /\ worker \in {"running", "crashed_idle", "boot_failed"}
    /\ caller_step = "idle"
    /\ worker' = "stopped"
    /\ proc_alive' = FALSE
    /\ user_dir_exists' = FALSE
    /\ job_handle_open' = FALSE
    /\ sandbox_wrapped' = FALSE
    /\ loaded_build_ok' = TRUE
    /\ UNCHANGED <<sandbox_ok, backed_off, caller_step, spawn_count>>

Next ==
    \/ EnvironmentChanges
    \/ CallerChecksAvailable
    \/ CallerAbortsWhenBackedOff
    \/ EnsureStartedBeginsSpawn
    \/ BootSucceeds
    \/ BootFailsCleanedUp
    \/ KeyboardInterruptCleanedUp
    \/ EnsureStartedFailsSandboxOrPopen
    \/ WarmUpFailsAndBacksOff
    \/ EquipBegins
    \/ EquipOrCompareFinishes
    \/ WorkerCrashesMidRequest
    \/ WorkerDiesWhileIdle
    \/ IdleCrashCleanedBeforeRestart
    \/ BackoffExpires
    \/ ShutdownCleanly

Spec == Init /\ [][Next]_vars

TypeOK ==
    /\ worker \in {"stopped", "booting", "running", "boot_failed", "crashed_idle"}
    /\ proc_alive \in BOOLEAN
    /\ user_dir_exists \in BOOLEAN
    /\ job_handle_open \in BOOLEAN
    /\ sandbox_ok \in BOOLEAN
    /\ sandbox_wrapped \in BOOLEAN
    /\ backed_off \in BOOLEAN
    /\ caller_step \in {"idle", "checked_avail", "retrying"}
    /\ spawn_count \in 0..2
    /\ loaded_build_ok \in BOOLEAN

NeverRunsUnsandboxed ==
    /\ (proc_alive => sandbox_wrapped)
    /\ (worker = "running" => (proc_alive /\ sandbox_wrapped /\ sandbox_ok))

NoLeakedTempDirOrJobHandle ==
    worker \in {"stopped", "boot_failed"} => (~proc_alive /\ ~user_dir_exists /\ ~job_handle_open)

NoSpawnWhileBackedOff ==
    /\ (backed_off => worker # "booting")
    /\ (spawn_count <= 2)

LoadedBuildAlwaysConsistent ==
    /\ (worker = "running" /\ caller_step = "idle") => loaded_build_ok

NoDead ==
    /\ (proc_alive => worker \in {"booting", "running"})
    /\ (sandbox_wrapped => proc_alive)

====
