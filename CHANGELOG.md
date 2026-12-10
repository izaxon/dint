# Changelog

## 0.3.0

- **Job policy.** `dint serve` checks every `#job` before it starts an engine, and answers a refused job with a `#job-rejected` reply that carries the reason and the sender. `#job-run` now records sender and access mode too.
  - `DINT_JOB_ROOTS` limits the folders jobs may run in. A job's `cwd` must be an absolute path to an existing folder.
  - `DINT_JOB_SENDERS` and `DINT_JOB_PROJECTS` limit who may post jobs and to which project.
  - A job can ask for an access mode (`"policy"`: `read-only`, `workspace-write`, `full-access`; `dint job --policy`). `DINT_JOB_POLICY` is the mode for jobs that name none and `DINT_JOB_MAX_POLICY` the highest one a job may get.
  - With a Logbook that is not on this machine, nothing runs until senders and roots are set, and both modes default to `read-only`.
- **Kill switch.** `dint stop` cancels the turns `dint serve` is running and refuses new jobs until `dint resume` (`DINT_JOBS_STOPPED=1` does the same from the environment).
- **Breaking:** a job without `cwd` is rejected unless `DINT_JOB_CWD` names a folder. It used to run in whatever folder `dint serve` was started from. A relative `cwd` is rejected as well.
- **Continue a chat from Logbook.** A `#job` with `chatId` (or `dint job <engine> --chat <chat>`) runs the next turn of that chat in the same engine session, folder and access mode. A job for a chat that is still working is rejected.
- **Cancel across processes.** `@project #cancel {"chatId":"…"}` stops a turn that `dint serve` is running; `dint cancel` now posts it, so it works from another terminal. Serve answers with `#cancel-run`.
- `dint show` reports `status` (`idle`, `working`, `done`, `error`), derived from the chat's rows, and the chat's access mode.
- **Jobs from a hosted Codicent project.** With `DINT_INTAKE_URL`, `DINT_INTAKE_PROJECT` and `DINT_INTAKE_TOKEN`, `dint serve` polls that project for `#job` and `#cancel` over HTTPS and answers there with `#job-run`, `#job-rejected`, `#cancel-run` and, when the turn ends, `#job-done` or `#job-failed` with the reply text. No inbound port; the chat stays in the local Logbook. The intake always gets the remote job policy, and dint does not poll until `DINT_JOB_SENDERS` and `DINT_JOB_ROOTS` are set.
- An `https://` `LOGBOOK_URL` with the MCP transport now connects over TLS.
- **Turn timeout.** A turn is killed after `DINT_TURN_TIMEOUT` seconds (default 3600, `0` for none) and ends in an `error` row, so a hung CLI no longer holds its chat forever. A job may ask for less with `"timeout"` in its JSON.
- A failing CLI's last stderr lines are part of the error (`claude exited 1: Error: not logged in`), and a CLI that cannot be started is reported as such instead of raising.
- On Linux and macOS the engine runs in its own process group, so cancel and timeout also stop the helpers it started.
- `dint job` reports a rejected job and its reason instead of waiting; `dint status` shows the job policy.
- Long chats are read in full: `dint list`, `dint last` and resuming a chat no longer stop at the first 100 rows.
- `dint chats` lists every chat. Chat headers get a `#chat-header` tag so they are found however many turns have been posted since; chats started before this are listed while they are among the most recent rows.
- Turns are ordered by their `parentId` chain instead of by timestamp, so rows posted within the same instant no longer swap places. New rows carry millisecond timestamps.
- A changed engine session id is written to Logbook when it changes, not only the first time, so the next turn resumes the right session after a restart.
- A message with text after its JSON object (`{"prompt":"…"} thanks`) is parsed instead of ignored.

## 0.2.0

- **Security:** `dint serve` only runs `#job` webhooks signed with `LOGBOOK_WEBHOOK_SECRET`, which dint now generates on first run and hands to the logbook-server it starts and to `register_webhook`. The job is always read back from Logbook by message id; a body in the request is ignored. Requests with an `Origin` header, a non-JSON content type, or a non-loopback `Host` are refused, so a web page or another local process can no longer start an engine with `--always-approve`. Stop a running 0.1.x `dint serve` after upgrading; `dint` warns while it is up.
- `dint last [chat]` prints the latest reply in full; `dint list --full` and `--json` show whole turns; `dint chats --json`.
- `dint job --wait [--timeout S]` follows the job, prints tool calls to stderr and the reply to stdout.
- Chat ids accept a unique prefix or `last` (default for `last`, `list`, `show`).
- REPL: a pasted multi-line block is one prompt instead of one turn per line; a typed line ending in `\` continues.
- Every turn ends in a `bot` or `error` row (`no reply` / `interrupted`), so readers can tell it is over.
- `~/.dint/.env` updates keep other keys and comments.
- Output piped to a file on Windows is UTF-8.
