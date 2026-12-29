-------------------------- MODULE TokenSecretStore --------------------------
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS
    BugStaleShadow,     \* TRUE injects SEC-10 Bug 1 (stale keyring shadows fallback file)
    BugSilentDelete,    \* TRUE injects SEC-10 Bug 2 (silent keyring delete / resurrection)
    BugPidTmpRace       \* TRUE injects SEC-09 Bug 3 (PID-only .tmp race across 2 writers)

Secrets  == {"k1", "k2"}
Tokens   == {"t1", "t2"}
Writers  == {"w1", "w2"}
None     == "NONE"
TmpNames == {"shared", "uniq_w1", "uniq_w2"}

WriterChunk(w, idx) ==
    IF w = "w1" THEN (IF idx = 1 THEN "A1" ELSE "A2")
                ELSE (IF idx = 1 THEN "B1" ELSE "B2")

FullPayload(w) == <<WriterChunk(w, 1), WriterChunk(w, 2)>>
EmptyPayload   == <<None, None>>
ValidTargets   == {EmptyPayload, FullPayload("w1"), FullPayload("w2")}

UniqTmp(w) == IF w = "w1" THEN "uniq_w1" ELSE "uniq_w2"
PickTmp(w) == IF BugPidTmpRace THEN "shared" ELSE UniqTmp(w)

VARIABLES
    \* Secret store + OS keyring (secret_store.py + _os_keyrings.py)
    keyringHealthy,     \* BOOLEAN
    keyringVal,         \* Secrets \cup {None}
    keyringEverUsed,    \* BOOLEAN
    keyringStale,       \* BOOLEAN (fix for Bug 1)
    fallbackFile,       \* Secrets \cup {None}
    legacyJson,         \* {None, "k1"}
    expectedKey,        \* Secrets \cup {None}: latest key acknowledged as saved/deleted
    lastObservedKey,    \* Secrets \cup {None}: checked against expectedKey after LoadKey
    staleShadowSeen,    \* BOOLEAN: TRUE if LoadKey returned a stale/resurrected key
    lastSaveHealthy,    \* BOOLEAN: TRUE if last non-empty SaveKey ran while keyringHealthy

    \* Server token lifecycle (http_guard.py)
    tokenCache,         \* Tokens \cup {None}
    tokenDisk,          \* Tokens \cup {None}
    activeToken,        \* Tokens \cup {None}

    \* Concurrent intra-process file writer (write_owner_only_bytes, same PID)
    wPhase,             \* [Writers -> {"idle", "opened", "wrote1", "wrote2"}]
    wTmpPath,           \* [Writers -> TmpNames \cup {None}]
    tmpExists,          \* [TmpNames -> BOOLEAN]
    tmpContents,        \* [TmpNames -> Seq(String) of len 2]
    targetFile,         \* <<c1, c2>>
    writerError         \* BOOLEAN

vars == <<
    keyringHealthy, keyringVal, keyringEverUsed, keyringStale,
    fallbackFile, legacyJson, expectedKey, lastObservedKey,
    staleShadowSeen, lastSaveHealthy,
    tokenCache, tokenDisk, activeToken,
    wPhase, wTmpPath, tmpExists, tmpContents, targetFile, writerError
>>

SecretVars == <<
    keyringHealthy, keyringVal, keyringEverUsed, keyringStale,
    fallbackFile, legacyJson, expectedKey, lastObservedKey,
    staleShadowSeen, lastSaveHealthy
>>

TokenVars == <<tokenCache, tokenDisk, activeToken>>

WriterVars == <<wPhase, wTmpPath, tmpExists, tmpContents, targetFile, writerError>>

Init ==
    /\ keyringHealthy \in {TRUE, FALSE}
    /\ keyringVal = None
    /\ keyringEverUsed = FALSE
    /\ keyringStale = FALSE
    /\ fallbackFile = None
    /\ legacyJson \in {None, "k1"}
    /\ expectedKey = IF legacyJson = None THEN None ELSE legacyJson
    /\ lastObservedKey = None
    /\ staleShadowSeen = FALSE
    /\ lastSaveHealthy = FALSE
    /\ tokenCache = None
    /\ tokenDisk = None
    /\ activeToken = None
    /\ wPhase = [w \in Writers |-> "idle"]
    /\ wTmpPath = [w \in Writers |-> None]
    /\ tmpExists = [t \in TmpNames |-> FALSE]
    /\ tmpContents = [t \in TmpNames |-> EmptyPayload]
    /\ targetFile = EmptyPayload
    /\ writerError = FALSE

\* ---- Secret store actions ----

ToggleKeyring ==
    /\ keyringHealthy' = ~keyringHealthy
    /\ UNCHANGED <<
           keyringVal, keyringEverUsed, keyringStale,
           fallbackFile, legacyJson, expectedKey, lastObservedKey,
           staleShadowSeen, lastSaveHealthy, TokenVars, WriterVars
       >>

SaveKey(k) ==
    /\ k \in Secrets
    /\ IF keyringHealthy THEN
           /\ keyringVal' = k
           /\ keyringEverUsed' = TRUE
           /\ keyringStale' = FALSE
           /\ fallbackFile' = None
           /\ legacyJson' = None
           /\ lastSaveHealthy' = TRUE
       ELSE
           /\ fallbackFile' = k
           /\ legacyJson' = None
           /\ lastSaveHealthy' = FALSE
           /\ keyringStale' = (IF BugStaleShadow THEN keyringStale ELSE TRUE)
           /\ UNCHANGED <<keyringVal, keyringEverUsed>>
    /\ expectedKey' = k
    /\ lastObservedKey' = None
    /\ UNCHANGED <<keyringHealthy, staleShadowSeen, TokenVars, WriterVars>>

DeleteKey ==
    /\ IF keyringHealthy THEN
           /\ keyringVal' = None
           /\ keyringEverUsed' = FALSE
           /\ keyringStale' = FALSE
           /\ fallbackFile' = None
           /\ legacyJson' = None
           /\ expectedKey' = None
           /\ lastSaveHealthy' = FALSE
       ELSE IF BugSilentDelete THEN
           \* Mirrors secret_store.py:284-288 + _os_keyrings.py returning None on failure
           /\ fallbackFile' = None
           /\ legacyJson' = None
           /\ keyringStale' = FALSE
           /\ expectedKey' = None
           /\ lastSaveHealthy' = FALSE
           /\ UNCHANGED <<keyringVal, keyringEverUsed>>
       ELSE
           \* Fix: refuse silent delete when keyring may still hold a secret
           /\ ~keyringEverUsed
           /\ fallbackFile' = None
           /\ legacyJson' = None
           /\ keyringStale' = FALSE
           /\ expectedKey' = None
           /\ lastSaveHealthy' = FALSE
           /\ UNCHANGED <<keyringVal, keyringEverUsed>>
    /\ lastObservedKey' = None
    /\ UNCHANGED <<keyringHealthy, staleShadowSeen, TokenVars, WriterVars>>

ReadSecretValue ==
    IF keyringStale /\ fallbackFile /= None THEN
        fallbackFile
    ELSE IF keyringHealthy /\ keyringVal /= None THEN
        keyringVal
    ELSE IF fallbackFile /= None THEN
        fallbackFile
    ELSE
        legacyJson

LoadKey ==
    LET obs == ReadSecretValue IN
    /\ lastObservedKey' = obs
    /\ staleShadowSeen' = (
           staleShadowSeen
           \/ (obs /= None /\ obs /= expectedKey)
           \/ (keyringHealthy /\ obs /= expectedKey)
       )
    /\ IF obs /= None THEN
           /\ legacyJson' = None
           /\ IF keyringHealthy THEN
                  /\ keyringVal' = obs
                  /\ keyringEverUsed' = TRUE
                  /\ keyringStale' = FALSE
                  /\ fallbackFile' = None
              ELSE IF fallbackFile = None THEN
                  \* Migrating legacyJson while keyring is offline (secret_store.py:276)
                  /\ fallbackFile' = obs
                  /\ keyringStale' = (IF BugStaleShadow THEN keyringStale ELSE TRUE)
                  /\ UNCHANGED <<keyringVal, keyringEverUsed>>
              ELSE
                  UNCHANGED <<keyringVal, keyringEverUsed, keyringStale, fallbackFile>>
       ELSE
           UNCHANGED <<keyringVal, keyringEverUsed, keyringStale, fallbackFile, legacyJson>>
    /\ UNCHANGED <<keyringHealthy, expectedKey, lastSaveHealthy, TokenVars, WriterVars>>

\* ---- Server token actions (http_guard.py fixed disk-first ordering) ----

WriteServerToken(t) ==
    /\ t \in Tokens
    /\ tokenDisk' = t
    /\ tokenCache' = t
    /\ activeToken' = t
    /\ UNCHANGED <<SecretVars, WriterVars>>

WriteServerTokenDiskFail(t) ==
    \* Disk write fails before cache update; active/cache/disk stay aligned
    /\ t \in Tokens
    /\ UNCHANGED <<SecretVars, TokenVars, WriterVars>>

CleanupServerToken(t) ==
    /\ t \in Tokens
    /\ IF tokenDisk = t THEN
           /\ tokenDisk' = None
           /\ tokenCache' = (IF tokenCache = t THEN None ELSE tokenCache)
           /\ activeToken' = (IF activeToken = t THEN None ELSE activeToken)
       ELSE
           UNCHANGED TokenVars
    /\ UNCHANGED <<SecretVars, WriterVars>>

\* ---- Concurrent intra-process file writer actions (write_owner_only_bytes) ----

WriterOpen(w) ==
    LET p == PickTmp(w) IN
    /\ wPhase[w] = "idle"
    /\ wPhase' = [wPhase EXCEPT ![w] = "opened"]
    /\ wTmpPath' = [wTmpPath EXCEPT ![w] = p]
    /\ tmpExists' = [tmpExists EXCEPT ![p] = TRUE]
    /\ tmpContents' = [tmpContents EXCEPT ![p] = EmptyPayload]  \* O_TRUNC
    /\ UNCHANGED <<SecretVars, TokenVars, targetFile, writerError>>

WriterWrite1(w) ==
    LET p == wTmpPath[w] IN
    /\ wPhase[w] = "opened"
    /\ IF ~tmpExists[p] THEN
           /\ writerError' = TRUE
           /\ wPhase' = [wPhase EXCEPT ![w] = "idle"]
           /\ wTmpPath' = [wTmpPath EXCEPT ![w] = None]
           /\ UNCHANGED <<tmpExists, tmpContents, targetFile>>
       ELSE
           /\ wPhase' = [wPhase EXCEPT ![w] = "wrote1"]
           /\ tmpContents' = [tmpContents EXCEPT ![p][1] = WriterChunk(w, 1)]
           /\ UNCHANGED <<wTmpPath, tmpExists, targetFile, writerError>>
    /\ UNCHANGED <<SecretVars, TokenVars>>

WriterWrite2(w) ==
    LET p == wTmpPath[w] IN
    /\ wPhase[w] = "wrote1"
    /\ IF ~tmpExists[p] THEN
           /\ writerError' = TRUE
           /\ wPhase' = [wPhase EXCEPT ![w] = "idle"]
           /\ wTmpPath' = [wTmpPath EXCEPT ![w] = None]
           /\ UNCHANGED <<tmpExists, tmpContents, targetFile>>
       ELSE
           /\ wPhase' = [wPhase EXCEPT ![w] = "wrote2"]
           /\ tmpContents' = [tmpContents EXCEPT ![p][2] = WriterChunk(w, 2)]
           /\ UNCHANGED <<wTmpPath, tmpExists, targetFile, writerError>>
    /\ UNCHANGED <<SecretVars, TokenVars>>

WriterReplace(w) ==
    LET p == wTmpPath[w] IN
    /\ wPhase[w] = "wrote2"
    /\ IF ~tmpExists[p] THEN
           /\ writerError' = TRUE
           /\ UNCHANGED <<tmpExists, tmpContents, targetFile>>
       ELSE
           /\ targetFile' = tmpContents[p]
           /\ tmpExists' = [tmpExists EXCEPT ![p] = FALSE]
           /\ tmpContents' = [tmpContents EXCEPT ![p] = EmptyPayload]
           /\ UNCHANGED writerError
    /\ wPhase' = [wPhase EXCEPT ![w] = "idle"]
    /\ wTmpPath' = [wTmpPath EXCEPT ![w] = None]
    /\ UNCHANGED <<SecretVars, TokenVars>>

Next ==
    \/ ToggleKeyring
    \/ \E k \in Secrets : SaveKey(k)
    \/ DeleteKey
    \/ LoadKey
    \/ \E t \in Tokens : WriteServerToken(t)
    \/ \E t \in Tokens : WriteServerTokenDiskFail(t)
    \/ \E t \in Tokens : CleanupServerToken(t)
    \/ \E w \in Writers : WriterOpen(w)
    \/ \E w \in Writers : WriterWrite1(w)
    \/ \E w \in Writers : WriterWrite2(w)
    \/ \E w \in Writers : WriterReplace(w)

Spec == Init /\ [][Next]_vars

\* ---- Required Invariants ----

NoStaleKeyringShadowing ==
    ~staleShadowSeen

NoPlaintextLeakWhenKeyringHealthy ==
    (keyringHealthy /\ lastSaveHealthy) => (fallbackFile = None /\ legacyJson = None)

AtomicWriteNoPartial ==
    /\ ~writerError
    /\ targetFile \in ValidTargets

ActiveTokenAlwaysResolvable ==
    activeToken /= None => (tokenCache = activeToken /\ tokenDisk = activeToken)

=============================================================================
