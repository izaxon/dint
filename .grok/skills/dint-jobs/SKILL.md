---
name: dint-jobs
description: >
  Enqueue and read dint coding-agent jobs through Codicent Logbook
  (post_message #job, poll #job-run, read #chat-<id>). Use when the user
  wants Claude, Codex, Grok, or Copilot to work on a folder via Logbook,
  dint serve, webhook jobs, or Logbook MCP — not a dint MCP. Use when
  asked to /dint-jobs, post a #job, or dispatch an engine CLI through
  the ledger.
---

# dint jobs via Logbook MCP

dint has no MCP server. Jobs are ordinary Logbook messages. `dint serve` must be running against **the same** Logbook you post to (local `logbook-server` MCP at `$LOGBOOK_URL/mcp`, not Codicent.com unless serve points there).

Engines: `claude` | `codex` | `grok` | `copilot`.
`cwd` is a filesystem path on the machine running `dint serve`.

## Enqueue

Call Logbook `post_message` (no `parentId`) with:

```
@<LOGBOOK_PROJECT> #job #<engine> {"engine":"<engine>","cwd":"<absolute-cwd>","prompt":"<task>"}
```

Example:

```
@test #job #grok {"engine":"grok","cwd":"C:\\Users\\JohanIsaksson\\src\\dint","prompt":"Reply with only: pong"}
```

Plain text after the tags is also valid: `@test #job #claude Summarize this repo`. It names no folder, so it only runs when serve has `DINT_JOB_CWD` set.

`cwd` must be an absolute path. Add `"policy":"read-only"` (or `workspace-write`, `full-access`) to ask for an access mode; serve refuses a mode above its `DINT_JOB_MAX_POLICY`. `"timeout":600` limits the turn to that many seconds (never more than serve's own `DINT_TURN_TIMEOUT`); a turn that hits it ends in an `error` row starting with `timeout after`.

Do not post `#job-run`. That is the serve ack. Do not tag `#job` on chat turns.

## Continue a chat

Post a `#job` with the chat's id instead of a folder. Engine, folder and access mode come from the chat; naming a different one is refused.

```
@<LOGBOOK_PROJECT> #job {"chatId":"<chatId>","prompt":"<next message>"}
```

The reply is a `#job-run` with the same `chatId`. A chat runs one turn at a time: a job for a chat that is still working is rejected (`already has a running turn`), so wait for the turn to end first. A Codex chat that has an access mode cannot be continued; start a new chat.

## Status and stop

Status is read from the chat's rows (`#chat-<chatId>`), in order: no turns = `idle`; a `user` row with nothing after it = `working`; then `bot` = `done`, `error` = `error`.

To stop a running turn:

```
@<LOGBOOK_PROJECT> #cancel {"chatId":"<chatId>"}
```

Serve replies with `#cancel-run` (`"status":"cancelling"` or `"not-running"`), and the turn ends in an `error` row with the text `cancelled`.

## Wait for the chat

Poll `get_messages` with search `#job-run` (or `#job-run` plus `#chat-` if available). Find the row whose JSON has `"jobId":"<id from post_message>"` or whose `parentId` is that id. Read `chatId`.

If serve refuses the job it replies with `#job-rejected` instead (same `jobId` / `parentId`); the JSON `reason` says why (sender or folder not allowed, no cwd, mode too high, jobs stopped). Do not repost the job unchanged.

If neither appears, serve is not running or the webhook is registered on a different Logbook.

## Read the answer

`get_messages` search `#chat-<chatId>` (raise `length` on long chats). Prefer tagged search over `get_message_history`: history can truncate bodies past 1000 chars and break JSON.

Parse JSON after the first `{`. Keep `role` in `header` / `session` / `user` / `bot` / `tool` / `error`. The answer is the latest `role=bot` `text`. `#tool` rows are noisy; skip them unless debugging.

Every turn ends in a `bot` or an `error` row (`no reply`, `interrupted`, or the engine's error), so the job is finished once one of them follows the `user` row. From a shell on the serve machine, `dint job --wait <engine> "<task>"` does the polling and `dint last <chatId>` prints the reply.

## From a hosted Codicent project

When the machine is not reachable (the agent runs in the cloud), `dint serve` can poll a Codicent project instead (`DINT_INTAKE_*`, see the README). The contract is the same with three differences:

- Post the job in that project and address it to it: `@<project> #job {"engine":"claude","cwd":"C:/src/myproj","prompt":"…"}`. Leave out engine tags and `#chat-…` tags; Codicent acts on some tags.
- The answer comes to you: after `#job-run`, a `#job-done` or `#job-failed` row is posted as a reply to it, with `jobId`, `chatId`, `status`, `text` (first 4000 characters, `truncated` says if there was more) and `error`. Follow the replies of your job message (`GetChildMessages`), since a reply replaces its parent in the project feed. The full chat is only in the Logbook on the serve machine.
- Expect up to the poll interval (15 s by default) before `#job-run`. A job that waited longer than the machine allows (15 minutes by default) gets `#job-rejected`; post it again if it should still run.

## Limits (v0)

Bot text is written when the engine finishes, not streamed into Logbook. A turn whose process died leaves the chat at `working`; nothing marks it failed yet.
