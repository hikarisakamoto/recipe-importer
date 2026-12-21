# 0011 — Inbox worker on demand: the HomeLab signals the PC

- Status: Accepted (owner decision, 2026-12-21)
- Date: 2026-12-21
- Tasks: recipe-bgj
- Supersedes in part: [ADR 0010](0010-home-import-inbox.md) (the systemd user timer, and "the PC listens on no
  port and the HomeLab never connects to it")

## Context

[ADR 0010](0010-home-import-inbox.md) ran `recipe inbox` from a systemd user timer about once a minute, all day,
almost always to find nothing to do. The owner no longer wants anything of the importer running in the background
on the PC: on demand is fine, started by the HomeLab; try again every few minutes, then give up and wait for a
manual start. The signal stays on the home LAN, so the owner asked for no authentication on it.

## Decision

- **The PC runs nothing until signalled.** systemd socket activation as user units replaces the timer:
  `recipe-inbox.socket` listens on TCP 9927 with `Accept=yes`, and each connection starts one
  `recipe-inbox@.service`, which runs the unchanged one-shot `recipe inbox`. Between signals no process of the
  importer exists; systemd holds the port.
- **The connection is the whole signal.** It carries no data and gets no reply; the worker neither reads from it
  nor writes to it. All work still flows the other way: the worker pulls jobs from the inbox with its token, as in
  ADR 0010.
- **The inbox sends it.** While the inbox is not paused, a queued job is due and no job is running, the inbox
  opens a TCP connection to `INBOX_WORKER_START` (`<pc-address>:9927`, 3-second timeout) and closes it. A round
  is at most `INBOX_WORKER_START_TRIES` signals (default 6), `INBOX_WORKER_START_INTERVAL` seconds apart
  (default 300); after the last one the inbox stops and waits. Queue video, Run now, Retry and Resume start a new
  round with one signal at once. A round also ends when the job is claimed or nothing is due any more, so a job
  that becomes due by itself (the daily retry) gets a new round; the inbox looks every 30 seconds. The count is
  kept in memory: a restart of the inbox starts a new round. `INBOX_WORKER_START` unset: the inbox never connects
  to the PC.
- **The page says where it stands** in one line, e.g. `Start signal: tried 2 of 6 (last at 08:05 UTC, no answer)`
  or `stopped after 6 tries (…). Press Run now to try again.` "Answered" means the PC accepted the connection,
  not that an import succeeded; the job list shows that.
- **Bounded on the PC.** `MaxConnections=1`: a signal during a run is dropped and the run goes on. The worker's
  own lock still prevents overlapping polls if `recipe inbox` is also started by hand. `PollLimitBurst=10` per
  30 seconds bounds how many runs a flood of connections can start; the socket then waits, it does not fail.
- **No authentication on the signal** (owner decision). A connection can only start the same `recipe inbox` run
  the owner could start by hand: it passes no input, and the run claims only what the inbox holds. The PC's
  firewall allows the port from the HomeLab's address only; the socket listens on all IPv4 addresses so that it
  is ready before the network is, which makes that firewall rule the control.

## Alternatives

- **Keep the timer:** a wake-up every minute for a queue that is empty nearly all day; the owner rejected it.
- **A token or an HTTP request on the signal:** needs a process on the PC to read it, the always-running
  listener the owner does not want, to protect an action that is harmless without it.
- **SSH from the HomeLab to the PC:** gives the always-on machine a key that can log in to the PC.
- **Wake-on-LAN:** only wakes a sleeping machine; it does not start a run. Still out of scope.
- **Retry forever:** the owner chose a bounded number of tries and a manual start after that.

## Consequences

- The PC has one inbound port, 9927, and needs one firewall rule for it. The HomeLab now connects to the PC,
  for the signal only. README "Network and firewall" lists both.
- Nothing starts a run when the PC comes back by itself. If the PC was off or asleep for the whole round (about
  25 minutes with the defaults), due jobs wait until Run now, a new link, Retry or Resume on the inbox page, or
  `recipe inbox` on the PC. The same applies to a job left `running` by an interrupted import: the next run
  puts it back in the queue, and one of those actions starts that run.
- Run now reaches the PC within seconds instead of up to a minute. It still does not wake a sleeping PC or
  preempt a running import.
- Without `INBOX_WORKER_START` the inbox behaves as before but nothing polls it: the owner runs `recipe inbox`.
- The inbox gains one thread and an outbound connection to one LAN address; no new dependency or container.
