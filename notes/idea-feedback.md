# Idea feedback (August 2026)

Feedback on the dint idea from Grok, Claude and ChatGPT, collected 2026-08-21 and moved here from issue #7. The Grok and Claude sections are verbatim apart from heading levels. The ChatGPT section was pasted as HTML and is converted to Markdown; its source citations did not survive the paste.

Project names, star counts and other claims about third-party tools are the models' own and have not been checked.

Follow-ups that have their own issues: HTTP API (#17), durable jobs (#15), remote job intake (#11).

## Grok

The idea is good. The *category* already exists. Your *architecture* is the interesting part.

**dint** is a local router: official CLIs (Claude, Codex, Grok, Copilot) do the work, and Codicent Logbook is the append-only memory. Jobs are just tagged messages (`#job grok "…"`). That is a coherent bet, and it fits the rest of Codicent.

### Does this already exist?

Plenty of tools now wrap or supervise the same CLIs:

- **unified_cli** — one interface over Claude, Codex, Grok, Copilot, and many others
- **claude-command-center** — local dashboard for parallel sessions
- **many-ai-cli** — parallel PTYs + one approval UI
- **orchestrator** — launch/observe/stop existing harnesses
- **monocli / clicodelog** — normalize and browse native session logs
- **ccusage** — usage across those same CLIs

Those mostly treat each vendor’s session store as truth, then add a dashboard or wrapper on top.

What you are doing is different:

1. The ledger is the control plane, not a viewer of `~/.claude` / `~/.codex` / `~/.grok`.
2. Any process can enqueue work by posting a message. That is closer to a queue + audit log than to another chat app.
3. You refuse to reimplement model APIs and ride the official CLIs.

That combination does not show up as a finished product. It *does* look like the natural coding-agent layer on top of [Codicent Logbook](https://logbook.codicent.ai/).

### Is it a good idea?

Yes, if you stay honest about the scope.

**Why it is worth doing**
- Session fragmentation is real. People already bounce between Claude Code, Codex, Copilot CLI, and Grok.
- Official CLIs are the right substrate. Auth, tools, and resume stay with the vendor.
- “Job = message” is composable: scripts, MCP clients, other agents, and humans can all write to the same log.
- Local-first + no extra model calls is a clean story for people who already pay for those CLIs.

**Where it is weak today**
- v0 is still a prototype: no HTTP chat API, one-shot jobs, `dint serve` must stay up.
- It is harder to explain than “one dashboard for all agents.”
- You inherit every CLI’s JSONL/event format. Those will change.
- The name **dint** is already taken several times (R dates package, npm integrity tool, compression library, chemistry code). Searchability will hurt.

Best framing: *not* “yet another multi-CLI wrapper.” Frame it as **a logbook that can run work**. Codicent already sells memory; dint is the worker that writes into that memory.

### How to get other people interested

1. **One concrete demo, not a manifesto.**  
   Screen recording: post `#job grok "summarize this repo"`, show the `#job-run` ack, then `dint list` / Logbook UI with a mixed Claude + Grok thread. Thirty seconds.

2. **Say who it is for in one sentence.**  
   “You already run two or more of Claude Code / Codex / Grok / Copilot CLI, and you want one searchable log instead of four session folders.”

3. **Put it next to the alternatives.**  
   “CCC/unified_cli show sessions. dint *owns* the thread and lets anything enqueue a job.” People in this niche compare tools immediately.

4. **Ship the shareable surface.**  
   HTTP API + a tiny UI is what makes a stranger try it. CLI-only v0 is for you and a few friends.

5. **Post where those users already are.**  
   - X, as @izaxon, with the demo and the one-sentence pitch  
   - Hacker News: “Ask HN” or a Show HN once install is one command  
   - r/ClaudeAI, r/OpenAI, r/LocalLLaMA — they already mix CLIs  
   - Discord/Slack communities around Claude Code and Codex

6. **Make install boring.**  
   `pip install dint` + “requires Logbook + at least one CLI on PATH.” If they have to assemble three repos, they bounce.

7. **Give other tools a hook.**  
   Document the `#job` contract so someone can enqueue from a Makefile, a webhook, or an MCP client without importing your Python.

8. **Use Codicent as distribution, not as a requirement in the first sentence.**  
   Lead with the pain. Mention Logbook as “the store,” then “or the standalone binary.” People who do not want the full platform will still try a local ledger.

The idea is worth pursuing. The risk is being filed under “another multi-agent CLI.” Keep the story on **messages that run, and a log that remembers**, and you have something the wrappers do not.


## Claude
Good idea, but crowded space. What exists:

- awslabs/cli-agent-orchestrator — coordinates Claude Code, Codex, Copilot, Grok Build, Cursor etc. in tmux sessions, with an HTTP API and plugins
- dux — explicitly "not a wrapper around the APIs, it's a wrapper around the official CLIs", same core insight as yours
- tmuxlet, CLITrigger, CodeAgentSwarm, multi-agent-workflow-kit — a whole directory of these

So "unified layer over official engine CLIs" is done, multiple times, by teams with more stars. What's **not** done:

1. **The ledger.** Nobody has "one append-only, searchable thread store shared across all engines." Everyone else stores sessions in tmux panes or their own DB. Your inbox framing — "poor inbox: nothing to search later, nothing to enqueue from another tool" — is the actual novel claim.
2. **Jobs as messages.** Enqueue work from anything that can post; webhook triggers a turn. That's an integration primitive, not an orchestrator UI. Different category.

The problem: both differentiators depend on Codicent Logbook, which nobody outside your world runs. That's your adoption wall. People will read "requires logbook-server with API key" and close the tab. Options: make the ledger pluggable (SQLite backend as default, Logbook as the "grown-up" option), or accept that dint is a Codicent ecosystem tool and market it as such.

On reaching people:

- Don't pitch "multi-CLI router" — you'll drown in the CAO/dux comparison. Pitch the ledger angle: "your agent transcripts are trapped in per-tool session files; here's a shared append-only inbox." That's a blog post, not a README.
- Show one killer demo: post a `#job` from your phone / Slack / another agent, `dint serve` runs Codex, reply lands in the same thread. The "from anything that can PostMessage" moment is the demo.
- Ship the HTTP API before promoting — "no HTTP chat API" in the status table kills the integration story you're selling.
- Get it into bradAGI/awesome-cli-coding-agents (PR), then Show HN / lobste.rs with the ledger framing.
- Honest pressure test: if you strip Logbook, is dint just a smaller CAO? If yes, the ledger *is* the product — invest there, not in engine coverage.

## ChatGPT

Yes. **I think there is a real idea here**, but after looking at the current landscape I would sharpen what *dint* is quite aggressively.

The interesting part is **not** "one interface to Claude/Codex/Grok/Copilot." That already exists in several forms. The interesting part is:

> **A durable control plane for the coding agents you already use.
> The vendor CLIs execute; dint owns the work queue and remembers what happened.**

That is substantially more interesting.

### What already exists

| Project | What it solves | Overlap with dint |
| --- | --- | --- |
| AgentAPI | HTTP API over Claude Code, Codex, Copilot, Gemini, Amp, etc. | High on unified execution API. It already has ~1.4k stars and recently added state persistence. |
| Claude Squad | Runs multiple Claude/Codex/etc. terminal agents in tmux/worktrees | Execution/orchestration, but not really a shared durable ledger. ~7.6k stars. |
| Vibe Kanban | Planning, queues, workspaces, review, multiple agents | Much larger UI/workflow product. It reached tens of thousands of users, although the company shut down in April 2026 because it couldn't find a compelling commercial model. |
| Agent Sessions / mnemo / catchup | Search, retrieve or transfer session histories across agents | High overlap with the "remember" side, but mostly retrospective rather than work queue + execution. |
| ACP | Standard protocol between clients/editors and coding agents | Potentially the future standard transport layer. It's now a significant ecosystem backed by JetBrains/Zed with thousands of GitHub stars. |

There is also very clear evidence that the underlying problem is real. **Two days ago**, someone on r/ClaudeCode asked essentially "people using Claude Code and Codex together, what's your workflow?" People are also building searchable cross-agent histories because they cannot find old decisions, and Claude users are explicitly complaining about siloed/local session history.

So you're not inventing a problem nobody has.

### Where I think dint has an opening

Your site's best sentence is already:

> **The CLIs do the work. The ledger remembers.**

That's good.

But I would make the architectural distinction even clearer:

- **AgentAPI:** normalize how I *talk to an agent*.
- **Claude Squad:** manage *running agents*.
- **mnemo/Agent Sessions:** search what *agents did previously*.
- **dint:** make agent work a **durable stream of jobs and conversations independent of whichever agent executes it**.

That last one can become a very useful primitive.

The `#job` mechanism is actually more interesting to me than the chat API. You are treating:

```
@project #job #codex Fix issue 5037
```

as durable data first, execution request second.

That means the same thing can eventually be posted by a human, another CLI, a GitHub hook, MCP, an AI, a phone UI, a cron job, etc. The executor can disappear and restart, while the work item remains.

That's a good architecture.

### One thing I'd change immediately on the website

There is currently a contradiction.

At the top you say:

> "One local chat API over Claude, Codex, Grok, and Copilot."

But farther down you correctly say:

> "What is still rough: **no HTTP chat API**."

I'd change the first sentence now to:

> **One local interface over Claude, Codex, Grok, and Copilot.**

That's also what your current GitHub repository description says.

There is another adoption problem: **Codicent Logbook currently looks like a prerequisite for trying dint.** Your README tells users to install/run logbook-server separately.

For somebody discovering a 0-star project, that is a lot of trust to ask for.

I would preserve the ledger architecture but make this possible:

```shell
pipx install dint
dint serve
dint job codex "Review this repository"
```

Nothing else.

An embedded/local Logbook should start automatically. Then advanced users can point it at Codicent/remote Logbook.

That one change could have a surprisingly large impact.

### What I would build next

Not a UI.

Not lots more engines.

Not elaborate orchestration.

I would concentrate on five things:

1. **Zero-friction install.** One command, then it works with whichever authenticated agent CLI is already on PATH. Your repo was only created on August 20 and currently has zero stars, zero forks, no GitHub topics and Discussions disabled, so you're still at the ideal stage to optimize first impressions.

2. **An exceptionally good 30-second demo.** Terminal A runs `dint serve`. Terminal B posts jobs for Claude and Codex. Close Terminal B. Open another shell—or ideally a tiny browser/Logbook view—and show that the queue, responses and history are still there. The demonstration should visually communicate **"the agents are disposable; the history isn't."**

3. **Cross-agent handoff.** This could become the killer feature:

   ```
   dint handoff <claude-chat> codex
   ```

   Dint takes the durable conversation/project context and starts the appropriate native Codex session. Later:

   ```
   dint handoff <chat> grok
   ```

   Now you're no longer merely wrapping four CLIs. You're creating **portable work above them**.

4. **ACP compatibility.** Don't compete with ACP. Use it. ACP is becoming the standardized client↔agent interface, with local subprocess support, sessions, permissions and streaming. I would eventually make the architecture something like `dint → ACP where available → native CLI adapters otherwise → ledger`. That future-proofs the project considerably.

5. **Make the ledger replaceable but first-class.** Something like `Ledger` as a clean interface: embedded/local by default, Codicent Logbook for persistent/shared installations. The architectural idea stays intact without making prospective open-source users wonder whether they're being funnelled into another product.

### How I would get people interested

I would **not launch it as "my new AI agent framework."** There are hundreds.

Launch the *observation*.

For example:

> **Your coding agents already know how to code. The missing piece is a shared ledger.**
>
> I use Claude Code, Codex, Grok and Copilot. They all work well, but each owns its own sessions and history. I wanted the agents to remain vendor-native while the jobs and history belonged to me.
>
> So I built dint.

That makes people understand *why it exists* before seeing architecture.

Then I'd distribute it very deliberately: **first** make a Show HN post with a working 30-second demo; **second**, post to r/ClaudeCode because there is literally an active discussion this week about Claude+Codex workflows—participate in that discussion before promoting; **third**, approach AgentAPI, ACP, Claude Squad, mnemo/Agent Sessions maintainers as peers rather than competitors and say "I'm exploring the persistent work/ledger layer above these tools—what am I missing?"; **fourth**, add GitHub topics such as `coding-agents`, `claude-code`, `codex`, `copilot`, `agent-orchestration`, `local-first`, and `developer-tools`; **fifth**, enable GitHub Discussions and publish a small v0.1 release with an executable installation path.

I wouldn't spend money marketing it.

I also wouldn't try to attract "AI people" generally. **Your first 20 users should be developers who actively use two or more of Claude Code, Codex, Copilot and Grok every day.** They will immediately know whether this solves something.

And there is an interesting historical datapoint in Vibe Kanban: they say thousands of engineers used it daily, yet the company couldn't find a business model they liked. So for now I would optimize dint for becoming a **useful open-source primitive**, not a standalone SaaS.

### My current verdict

- **Idea:** 8/10.
- **Novelty as currently described:** maybe 5/10.
- **Novelty if framed around durable jobs + shared ledger + native executors:** **8/10**.
- **Timing:** excellent.

The competitive projects actually make me **more** positive about dint, not less. They prove that developers are struggling with multi-agent workflow, session fragmentation and orchestration. But none of the things I found quite has the exact philosophy of **"agents are execution engines; the durable conversation/job ledger is the system of record."**

That's the part I'd bet on.

If I were working on it now, **I would spend the next iteration on the positioning + zero-install experience + cross-agent handoff rather than adding features to the router.**
