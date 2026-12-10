# dint

One local chat API. Engine CLIs do the work. [Codicent Logbook](https://logbook.codicent.ai) is the ledger.

Site: [izaxon.github.io/dint](https://izaxon.github.io/dint/)

```
Router.start_chat / send / cancel
        │
        ├─ Engine          Claude / Codex / Grok / Copilot CLI  (resume via session id)
        └─ Logbook         post_message / get_messages / get_history
              │
              └─ ChatLog   #user vs #bot, parentId chain, GetMessageHistory
```

Coding agents already ship as official CLIs. Each one keeps its own sessions, transcripts, and resume ids. dint does not reimplement them. It starts a chat, streams a turn, and writes every message to Logbook as an append-only thread. A job is just a tagged Logbook message (`#job`); `dint serve` runs it.

v0: local, four engines, webhook jobs. Not a hosted product and not a desktop UI.

## Install

Python 3.11+ and [pipx](https://pipx.pypa.io/), at least one engine CLI on PATH (`grok`, `claude`, `codex`, or `copilot`), and [logbook-server](https://logbook.codicent.ai) on PATH.

```bash
# Windows
iwr https://logbook.codicent.ai/install.ps1 | iex
# Linux / macOS
curl -fsSL https://logbook.codicent.ai/install.sh | bash

pipx install dint-cli
```

The PyPI name is `dint-cli` (`dint` is taken). From a checkout: `pipx install .` or `pip install -e ".[dev]"`.

Then, in any folder:

```bash
dint
```

That starts logbook-server and a background `dint serve` if they are not running, then opens a chat in the current directory (same idea as running `grok` in a new folder). One logbook covers every folder on the machine — chats store `cwd`; you do not get a server per repo. Config lives in `~/.dint`. If port 5100 already has someone else's logbook, dint picks the next free port and writes it to `~/.dint/.env`. `dint grok "Summarize this repo"` is a one-shot; `dint status` checks Logbook, serve, and engine CLIs.

## Chat

```bash
dint
dint grok "Summarize this repo"
dint start grok .
dint send <chat> "Summarize this repo"
dint last                 # latest reply, in full
dint list <chat> --full   # every turn in full (--json for scripts)
dint chats
dint show <chat>
```

Bare `dint` opens a chat in this folder (starts logbook + serve). Inside: `/engine`, `/job`, `/chats`, `/new`, `/help`. Any other `/line` (say `/login`) goes to the engine; `//help` sends a literal `/help`. A pasted block is one prompt; end a typed line with `\` to continue it. `DINT_ENGINE` picks the default CLI. Logbook and `dint serve` keep running in the background.

`<chat>` is a chat id, a unique prefix of one, or `last` (the newest chat, and the default for `last`, `list`, and `show`).

Python:

```python
from dint import Router

r = Router()
chat_id = r.start_chat("claude", cwd=".")
for ev in r.send(chat_id, "Summarize this repo"):
    print(ev.type, ev.text)
```

## Jobs

`dint` and `dint job` start a background `dint serve` if it is not running. Enqueue from the CLI or by posting a `#job` in Logbook. Run `dint serve` in the foreground if you want the webhook logs.

```bash
dint serve
dint job grok "What can you do?"
# job    <logbook-id>
# chat   <chat_id>
dint last <chat_id>

dint job --wait grok "What can you do?"   # follow the job, print the reply
```

From Logbook:

```
@test #job #claude
{"engine":"claude","cwd":"/src/myproj","prompt":"Summarize this repo"}
```

or `@test #job #grok Summarize this repo` (needs `DINT_JOB_CWD`, since it names no folder).

`dint serve` listens on `http://127.0.0.1:8787/webhook`. If register fails, start logbook-server with `LOGBOOK_WEBHOOK_URL=http://127.0.0.1:8787/webhook` and `LOGBOOK_WEBHOOK_SECRET` from `~/.dint/.env`. Completed turns are stored on `#chat-<id>` like a normal `send`. Ack is `#job-run` (not `#job`, so it does not loop).

Serve only runs webhooks signed with `LOGBOOK_WEBHOOK_SECRET` (generated on first run). It reads the job back from Logbook by message id and never trusts a body sent in the request, and it turns away browser requests (an `Origin` header, a non-JSON body, or a foreign `Host`). After upgrading from 0.1.x, stop the old `dint serve`; `dint` warns while it is still running.

A job with a chat id continues that chat, in the same engine session, folder and access mode:

```
@test #job {"chatId":"3f9c2a71b0de","prompt":"And the tests?"}
```

```bash
dint job grok --chat 3f9c "And the tests?"
dint show 3f9c        # status: idle | working | done | error
dint cancel 3f9c      # stops the turn, also when dint serve is running it
```

A chat runs one turn at a time; a job for a chat that is still working is rejected. `@test #cancel {"chatId":"…"}` in Logbook does what `dint cancel` does.

### Who may run what

A `#job` is a prompt that an engine runs on this machine, so `dint serve` checks each one first. A refused job gets a `#job-rejected` reply with the reason; a job that runs gets `#job-run` with sender and access mode.

| Env | Meaning | Local Logbook | Other Logbook |
| --- | --- | --- | --- |
| `DINT_JOB_SENDERS` | sender ids that may post jobs (comma-separated) | anyone | **required** |
| `DINT_JOB_ROOTS` | folders jobs may run in (`;` on Windows, `:` elsewhere) | any folder | **required** |
| `DINT_JOB_PROJECTS` | projects a job may be addressed to | `LOGBOOK_PROJECT` | `LOGBOOK_PROJECT` |
| `DINT_JOB_CWD` | folder for a job that names none | none: job is rejected | none |
| `DINT_JOB_POLICY` | access mode for a job that names none | the engine's default | `read-only` |
| `DINT_JOB_MAX_POLICY` | highest mode a job may ask for | `full-access` | `read-only` |

"Local" means `LOGBOOK_URL` points at this machine. There the Logbook API key is the boundary, and the sender is only the `userId` the client chose to send (`dint` for jobs from the CLI).

A job asks for a mode with `"policy"` in its JSON or `dint job --policy`:

| Mode | claude | codex | grok | copilot |
| --- | --- | --- | --- | --- |
| `read-only` | `--permission-mode plan` | `-s read-only` | no `--always-approve` | no `--allow-all` |
| `workspace-write` | `acceptEdits` | `-s workspace-write` | no `--always-approve` | no `--allow-all` |
| `full-access` | `bypassPermissions` | `-s danger-full-access` | `--always-approve` | `--allow-all` |

Grok and Copilot only have the one switch here, so the two lower modes are the same for them: the CLI's own defaults, with nobody to answer an approval prompt. A chat keeps the mode it was started with. Chats you start yourself (`dint`, `dint send`) are not jobs and run as before.

`dint stop` is the kill switch: it cancels the turns `dint serve` is running and refuses new jobs until `dint resume`.

### Jobs from somewhere else (Codicent intake)

The webhook only works for a Logbook on this machine. To take jobs from an assistant that runs somewhere else, point `dint serve` at a project on a Codicent server. It asks that project for new `#job` and `#cancel` messages every few seconds over HTTPS, so nothing has to reach this machine and no port is opened.

```
DINT_INTAKE_URL=https://codicent.com
DINT_INTAKE_PROJECT=dintjobs
DINT_INTAKE_TOKEN=<API token for that project>
DINT_JOB_SENDERS=<your Codicent nickname>
DINT_JOB_ROOTS=C:\src
```

Post the job in that project, addressed to it:

```
@dintjobs #job {"engine":"claude","cwd":"C:/src/myproj","prompt":"Summarize this repo"}
```

dint answers in the same project, each row a reply to the one before:

| Row | When | Carries |
| --- | --- | --- |
| `#job-run` | the job was accepted | `chatId`, `sender`, `policy`, `cwd` |
| `#job-rejected` | it was refused | `reason` |
| `#job-done` / `#job-failed` | the turn ended | `text` (first 4000 characters of the reply), `error` |
| `#cancel-run` | a `#cancel` was handled | `status` |

Use the `chatId` from `#job-run` to continue (`{"chatId":"…","prompt":"…"}`) or cancel (`#cancel {"chatId":"…"}`). The chat itself, with tool calls and the whole reply, stays in the local Logbook (`dint list <chat>`); only these status rows leave the machine.

- The intake always counts as an "other Logbook" in the table above, whatever `LOGBOOK_URL` is: without `DINT_JOB_SENDERS` and `DINT_JOB_ROOTS` dint does not poll at all, and jobs run `read-only` until `DINT_JOB_POLICY` / `DINT_JOB_MAX_POLICY` say otherwise. Those two also apply to jobs from the local Logbook.
- The sender is the Codicent account that posted the message. A job must be addressed to `DINT_INTAKE_PROJECT` (or a project in `DINT_JOB_PROJECTS`, if you set that).
- Messages that were already in the project when dint first connected are not run. A job that is older than `DINT_INTAKE_MAX_AGE` seconds (default 900) when dint sees it, say because the machine was off, is rejected instead of run late.
- `DINT_INTAKE_INTERVAL` is the seconds between polls (default 15). `dint status` shows the intake and its policy.
- Use a project of its own. Codicent acts on some tags (`#ai`, `#chat`, …), so keep them out of prompts posted there.

Agents should use Logbook MCP (`post_message` / `get_messages`) rather than a dint MCP. The contract is in [`.grok/skills/dint-jobs/SKILL.md`](.grok/skills/dint-jobs/SKILL.md).

## Ledger

Each chat is a Codicent-style thread: the header is the root; every later message sets `parentId` to the previous one. User turns are tagged `#user`, engine replies `#bot`. `dint list` reads `#chat-<id>` (full body) and merges `GetMessageHistory` for the parent chain — history alone can truncate long bot JSON.

| Env | Default |
| --- | --- |
| `DINT_HOME` | `~/.dint` |
| `DINT_ENGINE` | first of grok, claude, copilot, codex on PATH |
| `LOGBOOK_URL` | `http://127.0.0.1:5100` |
| `LOGBOOK_API_KEY` | generated on first run |
| `LOGBOOK_PROJECT` | `dint` |
| `LOGBOOK_TRANSPORT` | `rest` |
| `DINT_JOBS_PORT` | `8787` |
| `DINT_TURN_TIMEOUT` | `3600` seconds per turn; `0` for no limit |
| `LOGBOOK_WEBHOOK_SECRET` | generated on first run (HMAC for `#job` webhooks) |

## License

MIT. See [LICENSE](LICENSE).
