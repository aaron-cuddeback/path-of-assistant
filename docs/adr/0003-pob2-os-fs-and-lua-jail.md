# ADR 0003. PoB2 OS, filesystem, and post-boot Lua capability jail

## Status

Accepted.

## Context

Ablation proved stripping `os`, `io`, `os.getenv`, `loadfile`, or `loadstring` before `Launch.lua` boots crashes real Path of Building 2 calculations. Leaving LuaJIT unsandboxed grants full process, network, filesystem, and C FFI access to build XML and Lua files.

## Decision

Run the PoB2 worker inside layered OS and Lua isolation.

- On Linux, spawn inside `unshare --user --mount --net --map-root-user`, apply `PR_SET_NO_NEW_PRIVS` and `rlimits`, mask `$HOME` with empty `tmpfs`, and bind-mount only runtime directories read-only plus the throwaway user dir read-write. Fail closed to built-in weapon DPS math if sandboxing is blocked.
- On Windows, spawn with `CREATE_SUSPENDED`, assign a Job Object capped at 1 process, 1 GiB memory, 300s CPU, and kill-on-close, then resume threads.
- Refuse direct unsandboxed `worker.py` execution on all platforms.
- Apply `capability_jail.lua` after `Launch.lua` boots, clearing `package.path`, installing `_jailed_lua_loader`, nilling `io` stream handles, blocking `ffi`, `debug`, writes, traversal, symlinks, and LuaJIT bytecode (`0x1b`).
- Set `disableDevAutoSave = true` and `abortSave = true` in `headless.lua` to fix the `poa_equip` reload crash with zero disk writes.

## Consequences

Real PoB2 calculations keep bit-for-bit DPS parity while blocking network, filesystem, and FFI escapes. Default Ubuntu 24.04 desktops with `apparmor_restrict_unprivileged_userns=1` fall back to weapon DPS math until the operator enables user namespaces.
