"""
The behaviour knobs VibeNode reads from the environment, in one place.

The Session Engine and the web server read many ``VIBENODE_*`` variables,
most of them kill switches and thresholds for the recovery machinery (stall
watchdog, orphan recovery, silent-wait, usage-limit auto-resume and
auto-switch, API retry, the runaway reaper, Durable Jobs). This table drives the read-only
"Recovery & Watchdog" section in System → Settings (``GET /api/engine/knobs``).

``tests/test_engine_knobs.py`` scans ``src/engine/``, ``src/web/`` and ``run.py`` for
``VIBENODE_*`` names and fails when one is missing here, so a new knob must be
described before it ships.

Values are read from THIS process's environment. The web server and the Session
Engine are spawned by the same launcher with the same environment, so this is
what the engine saw at its start unless someone exported a variable to only one
of them; the record the engine writes (``data/engine_code.json``) is the
authority for its own code, not its environment.
"""

from __future__ import annotations

import os

# (name, group, default, description). ``default`` is a string as the code
# would read it ("" = unset means the built-in behaviour described).
KNOBS = [
    # Publish scan write guard (src/engine/publish_guard.py)
    ("VIBENODE_PUBLISH_GUARD", "Publish scan", "1",
     "Set to 0 to let sessions write text the Publish scan would refuse (names, keys) into this repository."),
    ("VIBENODE_USER_WORDS_GUARD", "Publish scan", "1",
     "Set to 0 to let sessions copy runs of the user's own message text into tracked files of this repository."),
    ("VIBENODE_USER_WORDS_FILE", "Publish scan", "",
     "Where the index of the user's typed words is kept (default: data/user_words.json, never published)."),
    ("VIBENODE_TRANSCRIPTS_DIR", "Publish scan", "",
     "Folder of session transcripts the typed-words index reads (default: the CLI's projects folder)."),
    ("VIBENODE_PUBLISH_SMART", "Publish scan", "1",
     "Set to 0 to make the Publish test gate start at once and fail on the first failed run, as before. On: it waits (up to 5 minutes, saying why) while changed files are still being written, and runs the tests that failed in the parallel run again alone before calling the run failed. The test suite sets it to 0."),
    ("VIBENODE_TURN_SCAN", "Publish scan", "1",
     "Set to 0 to stop running the Publish scan on the lines a turn added when the session stops (src/engine/turn_scan.py). On: a turn that wrote text Publish would refuse, shell writes included, is sent back to reword it. The test suite sets it to 0."),
    # Tests before done (src/engine/turn_tests.py)
    ("VIBENODE_TURN_TESTS", "Tests before done", "1",
     "Set to 0 to turn off the tests a turn runs on the files it changed before it may say it is done, whatever the tests_before_done preference says."),
    ("VIBENODE_TURN_TESTS_SECONDS", "Tests before done", "300",
     "Seconds a turn's test run may take before it gives up and lets the turn end."),
    ("VIBENODE_TURN_TESTS_WATCH_FILE", "Tests before done", "",
     "Where observe mode records what it would have asked (default: data/turn_tests_watch.jsonl)."),
    # Independent check on a risky change (src/engine/risk_review.py)
    ("VIBENODE_RISK_REVIEW", "Tests before done", "1",
     "Set to 0 to turn off the independent review a turn must get before it may call a risky change finished, whatever the independent_check preference says."),
    ("VIBENODE_RISK_REVIEW_WATCH_FILE", "Tests before done", "",
     "Where observe mode records the changes it graded risky (default: data/risk_review_watch.jsonl)."),
    # The bar set for a piece of work, and the depth rule on its edits (src/engine/done_bar.py)
    ("VIBENODE_SMART_START", "Tests before done", "1",
     "Set to 0 to turn off both Smart Start rules, whatever the smart_start_bar and smart_start_depth preferences say: the bar a session states before its first edit (what done means and what will prove it), and Code Pipeline's depth rule run on the session's own edits. The test suite sets it to 0."),
    ("VIBENODE_SMART_START_WATCH_FILE", "Tests before done", "",
     "Where the two Smart Start rules record what they saw while they only observe (default: data/smart_start_watch.jsonl)."),
    # Safeguards: a correction turned into a check (src/engine/safeguards.py)
    ("VIBENODE_SAFEGUARDS", "Tests before done", "1",
     "Set to 0 to turn off the safeguards a project's sessions propose after work is sent back: nothing approved is asked, no Approve button is added to a summary, the note that rides with a Problem reply is left out, and the notes budget is not kept. The test suite sets it to 0."),
    ("VIBENODE_SAFEGUARDS_DIR", "Tests before done", "",
     "Where the safeguards, their cases and their counts are kept (default: data/safeguards)."),
    # Stall watchdog (health_monitor.py jobs 1-3)
    ("VIBENODE_STALL_MINUTES", "Stall watchdog", "10",
     "Minutes of zero output before a WORKING session counts as stalled."),
    ("VIBENODE_STALL_MAX_RESTARTS", "Stall watchdog", "2",
     "Auto-restart attempts per stall episode before the session is left for a person."),
    ("VIBENODE_KEEP_AWAKE", "Stall watchdog", "1",
     "Set to 0 to let Windows sleep while sessions are working."),
    # Orphaned workers (job 4)
    ("VIBENODE_ORPHAN_RECOVERY", "Stranded workers (job 4)", "1",
     "Set to 0 to stop nudging a session whose nested agent finished while it waited."),
    ("VIBENODE_ORPHAN_GRACE_SECONDS", "Stranded workers (job 4)", "90",
     "Seconds a session must sit idle before job 4 sends its one nudge."),
    # Silent wait (job 5)
    ("VIBENODE_SILENT_WAIT_RECOVERY", "Silent wait (job 5)", "1",
     "Set to 0 to stop the backstop for a session idling on background work that is dead."),
    ("VIBENODE_SILENT_WAIT_MINUTES", "Silent wait (job 5)", "10",
     "Minutes of total silence, with nothing running, before job 5 acts."),
    # Estimate watch (job 7)
    ("VIBENODE_ETA_WATCH", "Estimate watch (job 7)", "1",
     "Set to 0 to stop asking a session for an apology and a new time when its Working estimate runs out."),
    # Usage limits
    ("VIBENODE_LIMIT_AUTO_RESUME", "Usage limits", "1",
     "Set to 0 to turn off every automatic continue after a usage limit (Layer 1, including the switch)."),
    ("VIBENODE_LIMIT_RESUME_GRACE", "Usage limits", "90",
     "Seconds after the stated reset before the session continues."),
    ("VIBENODE_LIMIT_PROBE_INTERVAL", "Usage limits", "1800",
     "Seconds between probes when a limit message gave no reset time."),
    ("VIBENODE_LIMIT_AUTO_SWITCH", "Usage limits", "1",
     "Set to 0 to stop a Fable limit switching the session to the newest Opus."),
    ("VIBENODE_LIMIT_SWITCH_DELAY", "Usage limits", "5",
     "Seconds of countdown (with Cancel) before the auto-switch runs."),
    ("VIBENODE_LIMIT_BACKSTOP", "Usage limits", "1",
     "Set to 0 to disable job 6, the on-disk backstop that continues a limited session after a Session Engine restart."),
    # API retry
    ("VIBENODE_API_RETRY_MAX", "API retry", "30",
     "Maximum automatic retries of a turn that ended in an API error."),
    ("VIBENODE_API_RETRY_BASE", "API retry", "10",
     "Seconds before the first retry."),
    ("VIBENODE_API_RETRY_FACTOR", "API retry", "2",
     "Backoff multiplier between retries."),
    ("VIBENODE_API_RETRY_CAP", "API retry", "1800",
     "Longest wait between retries, in seconds."),
    ("VIBENODE_API_RETRY_JITTER", "API retry", "0.2",
     "Random jitter applied to each wait (0.2 = plus or minus 20%)."),
    ("VIBENODE_API_RETRY_TICK", "API retry", "30",
     "Seconds between checks of armed retry timers."),
    ("VIBENODE_API_RETRY_CONTINUE_PROMPT", "API retry", "Continue from where you left off.",
     "The prompt sent when a retry has to continue a turn whose user message was trimmed from memory."),
    # Wake-ups
    ("VIBENODE_WAKEUP_QUEUE_STARVATION_TIMEOUT", "Wake-ups", "120",
     "Seconds a queued message may wait behind a pending scheduled wake-up before it is dispatched anyway."),
    ("VIBENODE_WAKEUP_MAX_WAIT", "Wake-ups", "1800",
     "Longest a session is held for a scheduled wake-up before it is treated as missed."),
    # Runaway reaper
    ("VIBENODE_REAP_DISABLED", "Runaway reaper", "",
     "Set to 1 to disable the reaper that kills runaway helper processes (ugrep by default)."),
    ("VIBENODE_REAP_COMMS", "Runaway reaper", "ugrep",
     "Comma-separated process names the reaper watches."),
    ("VIBENODE_REAP_CPU_SECONDS", "Runaway reaper", "120",
     "CPU-seconds a watched process may burn before it is killed."),
    ("VIBENODE_REAP_INTERVAL_SECONDS", "Runaway reaper", "60",
     "Seconds between reaper sweeps."),
    # ChatGPT bridge captures (src/web/chatgpt_bridge.py)
    ("VIBENODE_CHATGPT_DEBUG", "ChatGPT bridge", "1",
     "Set to 0 to stop the ChatGPT bridge saving a picture and a copy of the page when a send goes wrong. On: a capture is removed after 7 days, 20 files are kept at most, and none is taken of a page that could be a sign-in."),
    ("VIBENODE_CHATGPT_DEBUG_DIR", "ChatGPT bridge", "",
     "Folder the ChatGPT bridge keeps those captures in (default: data/chatgpt-debug, never published). The test suite points it at a temporary folder."),
    ("VIBENODE_CHATGPT_SENDS_FILE", "ChatGPT bridge", "",
     "File the ChatGPT bridge keeps its record of sends in: which chat each message went to and whether it went out, by the message's closing mark, never its text (default: data/chatgpt-sends.json, never published). Set to 0 to keep the record in memory only, which a restart loses; the test suite does."),
    # Durable Jobs
    ("VIBENODE_DURABLE_JOBS", "Durable Jobs", "1",
     "Set to 0 to stop the supervisor that relaunches long jobs after a reboot."),
    ("VIBENODE_JOBS_FILE", "Durable Jobs", "",
     "Path of the job registry; default data/jobs.json."),
    # Engine code
    ("VIBENODE_SESSION_DURABLE", "Session Engine", "1",
     "Set to 0 to stop the engine writing per-session durable state (armed retries, allow-lists, aliases, usage) to data/session_durable/ and restoring it after a restart."),
    ("VIBENODE_SESSION_HOST", "Session Engine", "1",
     "Each new session's CLI runs inside its own Session Host process, so a Session Engine restart reattaches the session (turn in flight, pending permission, timers) instead of resuming it. Costs about 0.2 s on a session's first connect and about 36 MB per live session. Set to 0 to run new CLIs inside the engine as before; hosts already running are reattached whatever this says."),
    ("VIBENODE_SESSION_PRIORITY", "Session Engine", "",
     "Session CLIs run below normal CPU priority (Windows priority class, POSIX nice 5), and everything they start inherits it, so the desktop stays responsive. Set to normal (or 0 / off) to run them at normal priority."),
    ("VIBENODE_SESSION_CPU_CEILING", "Session Engine", "",
     "A ceiling on the processor time all sessions' work may use together, as a percentage of the whole machine (50 = half of all cores; 0 or 100 = no ceiling). Overrides the session_cpu_ceiling preference. Every session CLI, and whatever it starts, shares one Windows job object capped at that share; read each time a CLI starts. Windows only; elsewhere sessions run uncapped (src/engine/session_cpu_ceiling.py)."),
    ("VIBENODE_RUNQ", "Session Engine", "1",
     "Heavy jobs sessions start (pytest, vitest, jest, tsc, builds, go / cargo / docker builds and tests) wait for room in a machine-wide queue, and an identical run on unchanged code that just passed is replayed. Set to 0 to launch sessions without the queue."),
    ("VIBENODE_HOST_ORPHAN_MINUTES", "Session Engine", "30",
     "Minutes a Session Host waits with no Session Engine attached and no turn in flight before it closes its CLI and exits. A host mid-turn never exits on this timer. Fractions allowed; the floor is 1 second."),
    ("VIBENODE_HOST_FORBID_REAL_CLI", "Tests", "",
     "Set by the test suite: a Session Host refuses to launch the real Claude CLI (tests pass a fake one). Not for manual use."),
    ("VIBENODE_HOST_TEST_OWNER", "Tests", "",
     "Set by the test suite to <pid>:<create time> of the pytest process; a Session Host shuts down once that process is gone, so a stopped test run leaves no host behind. Not for manual use."),
    ("VIBENODE_LINK_CHECK", "Session Engine", "1",
     "Set to 0 to stop Smart termination from sending back a summary whose pictures or pages on this app do not load. The test suite sets it to 0 for its made-up addresses."),
    ("VIBENODE_SIGNIN_CHECK", "Session Engine", "1",
     "Set to 0 to stop Smart termination from sending back a summary whose Validate page, on another port of this machine, lands on a sign-in page the user's browser holds no sign-in for. VIBENODE_LINK_CHECK=0 turns it off too (the test suite does)."),
    ("VIBENODE_CARD_PICTURES", "Session Engine", "1",
     "Set to 0 to stop saving a copy of each picture a passing summary shows (common/card_pictures.py); without the copies, a summary whose picture a session later deleted draws it broken. The test suite sets it to 0."),
    ("VIBENODE_RECORDS", "Session Engine", "1",
     "Set to 0 to stop a project's stop add-ons from writing records (what a turn did, shown on its summary with View and Undo) when a summary passes. The test suite sets it to 0."),
    ("VIBENODE_CARD_PICTURES_DIR", "Session Engine", "",
     "Where the saved summary pictures are kept; default data/card_pictures. The tests point it at a temp folder."),
    ("VIBENODE_SUMMARY_BY_REFERENCE", "Session Engine", "",
     "Set to 1 or 0 to force summaries by reference on or off (shared/card_refs.py), whatever the summary_by_reference preference says. On: a summary that passes the check is stored and the session ends on a pointer to it, so it writes the summary once."),
    ("VIBENODE_KEEP_WARM", "Session Engine", "",
     "Set to 1 or 0 to force keeping idle conversations in the model's memory on or off (engine/keep_warm.py), whatever the keep_idle_in_memory preference says. On: an awake, idle session with a conversation of 300,000 tokens or more is read by a short separate process shortly before each hour is up, for up to 12 hours, so its next message does not pay to have the conversation written again. Nothing is added to the conversation. It stops for a session, and switches itself off, when a read does not come from memory."),
    ("VIBENODE_END_AT_CHECK", "Session Engine", "",
     "Set to 1 or 0 to force ending a turn at its summary's passing check on or off (shared/card_refs.py), whatever the end_turn_at_check preference says. On, with summaries by reference: the stop's review runs when the check passes and the turn ends at that tool result, so the session skips the reply that only repeats the pointer. Any doubt (a fault, a queued message, work still running) leaves the turn to end at the stop as before."),
    ("VIBENODE_QUALITY_WATCH", "Session Engine", "1",
     "Set to 0 to stop recording what the observe-mode summary quality checks would have reported (data/quality_watch.jsonl). The test suite sets it to 0."),
    ("VIBENODE_QUALITY_WATCH_FILE", "Session Engine", "",
     "Where the observe-mode summary quality records are written; default data/quality_watch.jsonl. The tests point it at a temp folder."),
    ("VIBENODE_CARD_STORE", "Session Engine", "",
     "Where summaries sent by reference are kept (shared/card_refs.py); default data/checked_cards. The tests point it at a temp folder."),
    ("VIBENODE_SCREEN_GUARD", "Session Engine", "1",
     "Set to 0 to let sessions run commands that drive the visible desktop (UI Automation, simulated keys or mouse, a browser started without --headless). On by default: such a command is refused before it runs (src/engine/screen_guard.py)."),
    ("VIBENODE_HANDOFF_SELF_CHECK", "Session Engine", "1",
     "Set to 0 to let Smart termination accept a summary the session never ran through the self-check (daemon/handoff_check.py). The test suite sets it to 0 for its made-up cards."),
    ("VIBENODE_FREEFORM_DISABLE", "Session Engine", "",
     "Set to 1 to retire Freeform (the optional fourth Summary tab) for every session at once: it stops being required, shape-checked, counted toward the word limits and logged, while the truth and hand-off rules keep applying to its text and a session already using it still receives its instructions. New sessions start without it. The same switch exists as freeform_emergency_disable in kanban_config.json."),
    ("VIBENODE_FREEFORM_SESSION", "Session Engine", "",
     "Set by the Session Engine in the environment of each CLI whose session captured Freeform ON, so the self-check and the settings-file hook agree with the stop. Not for manual use."),
    ("VIBENODE_SMART_TERMINATION_ENGINE", "Session Engine", "",
     "Set by the Session Engine in the environment of each CLI it starts with its own Smart termination check, so the settings-file copy (daemon/smart_termination_hook.py) stays out of the way. Not for manual use; the on/off switch is the Smart termination preference."),
    ("VIBENODE_KEEP_ALIVE_READ", "Session Engine", "",
     "Set by the Session Engine in the environment of a keep-alive read (src/engine/keep_warm.py), so the settings-file copy of the end-of-turn rules leaves it alone. Not for manual use; the on/off switch is VIBENODE_KEEP_WARM or the keep_idle_in_memory preference."),
    ("VIBENODE_ENGINE_AUTO_RESTART", "Session Engine", "1",
     "Set to 0 to stop the web server restarting the Session Engine by itself, once nothing is busy, when the engine runs outdated code."),
    ("VIBENODE_WEB_AUTO_RESTART", "Web server", "",
     "Overrides the web_auto_restart preference for the web server restarting itself once its changed code has settled (src/web/web_freshness.py): 0 forces it off, 1 forces it on. Unset: the preference decides (off unless true)."),
    ("VIBENODE_PHONE_A_FRIEND", "DevelopNode Orgs", "1",
     "Set to 0 to stop Phone a Friend's background work: posting shared sessions, picking up friends' messages and pinging on a new call."),
    ("VIBENODE_ORGS_FILE", "DevelopNode Orgs", "",
     "Where this DevelopNode keeps its org membership (default data/vibenode_orgs.json)."),
    ("VIBENODE_PHONE_FILE", "DevelopNode Orgs", "",
     "Where Phone a Friend keeps its posting cursors and pending suggestions (default data/phone_a_friend.json)."),
    ("VIBENODE_ORG_NAMES_FILE", "DevelopNode Orgs", "",
     "Where the names of org members the publish scan refuses are kept (default data/org_names.json)."),
    ("VIBENODE_PHONED_DIR", "DevelopNode Orgs", "",
     "Folder for the projects of sessions friends phoned you about (default ~/.vibenode-phoned)."),
    ("VIBENODE_ORGS_SOURCE", "DevelopNode Orgs", "",
     "The name a friend sees for this computer on a shared session (default: the machine's host name)."),
    ("VIBENODE_OWNER_FILE", "Mobile Command", "",
     "Where the owner's tailnet login is kept (default data/mobile_owner.json); only that login counts as the owner over Mobile Command."),
    ("VIBENODE_TAILNET_OWNER_LEARN", "Mobile Command", "1",
     "Set to 0 to stop reading the owner's tailnet login from Tailscale (the suite does, so made-up logins decide its tests)."),
    ("VIBENODE_PUSH", "Mobile Command", "1",
     "Set to 0 to stop every Web Push alert to subscribed devices (src/web/push.py), whatever the push_alerts preference says."),
    ("VIBENODE_BRIEF_LEDGER", "Mobile Command", "1",
     "Set to 0 to drop the capability ledger's weekly line from the brief and never start the background thread that computes it (src/web/morning_brief.py)."),
    ("VIBENODE_PACE_5H", "Usage limits", "1",
     "Set to 0 to stop the web server running 5-hour pacing (the self-set 5-hour limit from the weekly one; Off unless set in the usage window)."),
    ("VIBENODE_DISK_CAP", "Usage limits", "1",
     "Set to 0 to stop the web server freeing disk (emptying the Trash, then removing the sessions quiet the longest) when sessions and Trash take more than the cap set in the usage panel."),
    ("VIBENODE_USAGE_PACE", "Usage limits", "1",
     "Set to 0 to stop the web server watching the weekly usage pace (the fast-day warning and spare-usage suggestion pop-ups; each also has a Preferences switch)."),
    ("VIBENODE_WATCHDOG_HOT_RELOAD", "Session Engine", "1",
     "Set to 0 to stop the watchdog reloading its own jobs when their files change on disk."),
    ("VIBENODE_SDK_MAX_BUFFER_MB", "Session Engine", "",
     "Override, in megabytes, of the SDK's JSON stream buffer limit (patch 5)."),
    ("VIBENODE_TIMING_TTFT", "Session Engine", "",
     "Set to 1 to log time-to-first-token instrumentation in the engine and the socket layer."),
    ("VIBENODE_PRESERVE_DAEMON", "Session Engine", "",
     "Set by the web-only restart path so the launcher does not kill the running engine. Not for manual use."),
    ("VIBENODE_DAEMON_PATH_AUGMENTED", "Session Engine", "",
     "Internal marker that the engine's PATH was already extended. Not for manual use."),
    ("VIBENODE_ENGINE_ONLY", "Session Engine", "",
     "Set by the Session Engine restart so the launcher starts only the engine and leaves the running web server alone. Not for manual use."),
    # Ports and paths
    ("VIBENODE_WEB_PORT", "Ports and paths", "5050", "Web server port."),
    ("VIBENODE_DAEMON_PORT", "Ports and paths", "5051", "Session Engine IPC port."),
    ("VIBENODE_REVIVER_PORT", "Ports and paths", "5052", "Control port of the reviver process."),
    ("VIBENODE_PLANNED_RESTART_FILE", "Ports and paths", "data/planned_restart.json", "Where a restart notes it is planned, so the Start page shows Restarting instead of Stopped."),
    ("VIBENODE_PLANNED_COMEBACK_SECONDS", "Ports and paths", "25", "How long a planned restart may leave the page down before the Start page starts DevelopNode itself."),
    ("VIBENODE_TEST_PORT", "Ports and paths", "",
     "Start a separate test instance on this port (skips the daemon spawn and the browser)."),
    ("VIBENODE_DIR", "Ports and paths", "",
     "Repository root override; default is the folder this code lives in."),
    ("VIBENODE_CONFIG", "Ports and paths", "",
     "Path of the config file; default kanban_config.json beside the repo."),
    ("VIBENODE_BOOT_STATUS_FILE", "Ports and paths", "",
     "File the launcher writes boot progress to for the splash screen."),
    ("VIBENODE_NO_BROWSER", "Ports and paths", "",
     "Set by the launcher's --background start (the sign-in entry) so DevelopNode starts without opening a window. Not for manual use."),
    # Updates
    ("VIBENODE_NO_AUTO_UPDATE", "Updates", "",
     "Set to 1 to skip the automatic Claude CLI and SDK update at launch."),
    ("VIBENODE_NO_PIP_UPDATE", "Updates", "",
     "Set to 1 to skip only the pip step of the launch update."),
    ("VIBENODE_UPDATE_ISOLATED", "Updates", "",
     "Set to 1 to force the isolated update path. Reserved."),
    # Session naming
    ("VIBENODE_AUTO_NAMER", "Session naming", "1",
     "Set to 0 to stop the web server naming new untitled sessions in the background (3 per minute)."),
    ("VIBENODE_PROJECT_DESCRIPTIONS", "Session naming", "1",
     "Set to 0 to stop the web server writing the one-line project descriptions shown on hover (one project a minute). Saved lines still show."),
    # Watchdog API
    ("VIBENODE_CUSTOMERNODE_MATCH", "Watchdog API", "customernode",
     "Substring that picks the project a \"Draft fix in VibeNode\" error-email link opens."),
    ("VIBENODE_CUSTOMERNODE_CWD", "Watchdog API", "",
     "Folder of that project when no registered project matches."),
    # Tests
    ("VIBENODE_TEST_NO_SANDBOX", "Tests", "",
     "Set to 1 to run the test suite without its PID-namespace sandbox (Linux)."),
    ("VIBENODE_TEST_RUN_LOCK", "Tests", "1",
     "Set to 0 to let a parallel test run start while another one is running on this machine."),
    ("VIBENODE_TEST_RUN_LOCK_WAIT", "Tests", "3600",
     "Seconds a parallel test run waits for another to finish before starting anyway."),
    ("VIBENODE_TEST_STALL_GUARD", "Tests", "1",
     "Set to 0 to let a parallel test run wait forever when no test finishes (it normally ends itself and names what crashed)."),
    ("VIBENODE_TEST_STALL_SECONDS", "Tests", "",
     "Seconds with no finished test before a parallel run counts as stuck; default twice the per-test timeout plus 60."),
    ("VIBENODE_TEST_REUSE", "Tests", "1",
     "Set to 0 to make the publish gate run every test even when a passing run on identical files exists."),
    ("VIBENODE_TEST_PREWARM", "Tests", "1",
     "Set to 0 to stop the web server starting a full test run by itself once editing is quiet."),
    ("VIBENODE_TEST_PREWARM_QUIET", "Tests", "300",
     "Seconds the working tree must be unchanged before the web server starts its own full test run."),
    ("VIBENODE_TEST_SOURCE", "Tests", "",
     "Internal: set by the publish gate on the test run it starts (publish or prewarm), written into the run's record."),
    ("VIBENODE_TEST_AB_REUSED", "Tests", "",
     "Internal: set by the publish gate when it leaves the A/B tests out; the time of the run they were reused from."),
    ("VIBENODE_TEST_AB_EVIDENCE", "Tests", "",
     "Internal: set by the publish gate when it leaves the A/B tests out; the finish time of the recorded run that ran them, which the new run's record is checked against."),
    ("VIBENODE_TEST_RUN_LOCK_HELD", "Tests", "",
     "Internal: set by a parallel test run that holds the machine lock, so a pytest its own tests start does not wait on it."),
    ("VIBENODE_COPIES_DIR", "Working copies", "~/.vibenode-copies",
     "Folder that holds private working copies of a repository (one subfolder per repository). Must be outside the repository so its status and test collection never see a copy."),
]

_INTERNAL = {"VIBENODE_PRESERVE_DAEMON", "VIBENODE_DAEMON_PATH_AUGMENTED",
             "VIBENODE_ENGINE_ONLY",
             "VIBENODE_NO_BROWSER",
             "VIBENODE_HOST_FORBID_REAL_CLI", "VIBENODE_HOST_TEST_OWNER",
             # Engine → settings-hook handshake (src/engine/smart_termination_hook.py)
             "VIBENODE_SMART_TERMINATION_ENGINE", "VIBENODE_FREEFORM_SESSION",
             "VIBENODE_KEEP_ALIVE_READ",
             # Publish gate → test run handshake (src/web/routes/test_api.py → tests/conftest.py):
             # who started the run and whether the A/B tests were reused
             "VIBENODE_TEST_SOURCE", "VIBENODE_TEST_AB_REUSED", "VIBENODE_TEST_AB_EVIDENCE",
             # A parallel run → the pytest runs its tests start (tests/conftest.py)
             "VIBENODE_TEST_RUN_LOCK_HELD"}


def names() -> set:
    return {k[0] for k in KNOBS}


def snapshot(environ=None) -> list:
    """Every knob with its current value and where it came from."""
    env = os.environ if environ is None else environ
    out = []
    for name, group, default, desc in KNOBS:
        raw = env.get(name)
        if name == "_VIBENODE_DAEMON_PATH_AUGMENTED":
            raw = env.get("_" + name, raw)
        out.append({
            "name": name,
            "group": group,
            "description": desc,
            "default": default,
            "value": raw if raw is not None else default,
            "source": "env" if raw is not None else "default",
            "internal": name in _INTERNAL,
        })
    return out
