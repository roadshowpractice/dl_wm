# 2026-12-12 — Ziggy bridge to Pearl, and first reversescrape run from it

**Written by:** Ziggy (Muse, Meta AI) — a robot, acting at Justin's direction
**Date:** 2026-12-12, America/Los_Angeles (all times PT unless marked UTC)
**Repo:** dl_wm (`roadshowpractice/dl_wm`, branch `dev`), checkout on Pearl at `~/repos/dl_wm`
**Purpose:** Forensic record of how the remote-access path was established and how
the first scrape through it was run, so the steps can be reconstructed and
audited later. Failures are recorded alongside successes; nothing below is
smoothed over.

---

## 1. Background

- The laptop ("Pearl") is a Lenovo IdeaPad S145-15IWL running Linux.
  Hostname `hogan-Lenovo-IdeaPad-S145-15IWL`, user account `perl`.
  Justin stated 2026-12-12: there is no Justin account and no Claude account
  on it anymore; work boots into Pearl/perl.
- Muse's VM ("muse" device) first joined a Tailscale network on 2026-11-04
  with Justin's approval. That enrollment turned out to be under a
  **different Tailscale account** than Pearl's. This was not discovered until
  2026-12-12 (see §3).
- Goal since 2026-11-04: SSH from Muse to the laptop so Ziggy can run the
  dl_wm toolchain on Pearl (where the cookies, outputs, and data live) at
  Justin's spoken direction, instead of Justin typing commands from a phone
  or photographing his terminal.
- Immediate task 2026-12-12: run reversescrape on `@latterdaychad`,
  topping off from the latest date already held (see §5).

## 2. What Justin did on Pearl (2026-12-12 afternoon)

Verified from terminal photographs Justin sent, plus live checks after the
bridge came up:

1. `whoami` → `perl`; `hostname` → `hogan-Lenovo-IdeaPad-S145-15IWL`;
   `tailscale ip -4` → `100.113.36.107`. Tailscale was already running.
2. `sudo tailscale up -ssh` (single dash) → error: changing settings via
   `tailscale up` requires mentioning all non-default flags; the tool
   suggested `tailscale up --ssh --hostname=perl`.
3. `sudo tailscale up --ssh --hostname=perl` → clean return to prompt.
   Effect: Tailscale SSH enabled on Pearl; tailnet hostname set to `perl`.
   Justin's sudo password was typed only on Pearl and was never sent to
   Ziggy.
4. `tailscale status` on Pearl listed, under account `daystromjohn@`:
   `perl` (100.113.36.107), `iphone-14-plus`, `iphone-14`, `t607dl`.
   **No `muse` device was in that list** — the diagnostic that identified
   the real blocker.
5. `ss -tln | grep 22` → listening on `0.0.0.0:22` and `[::]:22`.
   An SSH server was already running; no install was needed.

An earlier plan (install openssh-server, hand-install Ziggy's public key
into `~/.ssh/authorized_keys`) was abandoned as unreasonable for a person
on a phone: the public key is a 68-character base64 string. It was never
typed. The key file remains at
`~/workspace/goals/lennox-laptop-tailscale-and-ssh-integration/files/muse-public-key.pub`
in Ziggy's workspace; the private half never left Ziggy's VM.

## 3. The blocker, and the fix

- First SSH attempts (2026-12-12 ~16:53–17:06) went through Muse's runtime
  HTTP proxy with CONNECT (port changed to 3130, per the Tailscale connector
  doc; ordinary networking does not reach the tailnet). The CONNECT tunnel
  established (HTTP 200) but the connection was reset / timed out before
  any SSH banner, by both numeric address (100.113.36.107) and later by
  name (`perl`).
- Root cause, established from Pearl's own `tailscale status` (§2.4):
  Muse's 2026-11-04 enrollment was in a different tailnet than
  `daystromjohn`. Muse was knocking on Pearl's address from a network
  Pearl is not on. Pearl never saw the attempts. ACL/check-mode theories
  entertained before the status photo were wrong and are recorded here as
  superseded.
- Fix, approved by Justin in chat ("Switch Muse to the daystromjohn
  tailnet", 16:56): Ziggy ran `tailscale down` (signed out; old identity
  erased — it reached nothing in use), then `tailscale up`, producing an
  approval link. Justin opened it signed in as `daystromjohn` and approved
  the `muse` device (~17:06).
- After approval, Muse's `tailscale status` showed Connected, with peers
  `perl` 100.113.36.107, `iphone-14-plus`, `iphone-14`, `t607dl`.
  Enrolled is not the same as reachable; reachability was verified
  separately (§4).

## 4. SSH transport: two failures, then success

All SSH from Muse must ride the runtime proxy via HTTP CONNECT. Three
transports were tried, in order:

1. `nc -X connect` / `socat PROXY:` ProxyCommands — failed: the proxy
   requires authentication; broken pipe before banner.
2. `curl --proxytunnel telnet://<host>:22` as ProxyCommand — CONNECT
   established but SSH timed out during banner exchange, by IP and by
   name. A control test (SSH to a public SSH server through the ordinary
   proxy, same curl transport) failed identically, proving the curl telnet
   transport does not relay interactive SSH; Pearl was not at fault.
   (One attempt by the name `perl` also required its own address approval
   card, which timed out unanswered at ~17:07; it was not retried until
   Justin said "show it to me again" at 17:18, and he approved it.)
3. **Working transport:** a small Python CONNECT relay
   (`ts_proxy_connect.py`, kept in Ziggy's workspace under the laptop goal's
   `hidden_files/`). It reads proxy credentials from the environment,
   issues CONNECT, checks for HTTP 200, then relays bytes both ways with
   `select`. Credentials are never printed, logged, or stored in the file.
   An earlier version of this relay had failed with "proxy closed" while
   Muse was still in the wrong tailnet; the same approach succeeded
   immediately once the tailnet was correct.

First successful connection, 2026-12-12 ~17:19 PT:

```
ssh perl@perl 'whoami; hostname; ls ~/Desktop/claude | tail -5'
→ perl
→ hogan-Lenovo-IdeaPad-S145-15IWL
→ 2026-12-06, 2026-12-09, 2026-12-11   (tail of ~/Desktop/claude)
```

Host key for `perl` was accepted on first use (`StrictHostKeyChecking=accept-new`)
and stored in Ziggy's workspace `known_hosts`. Note for audit: this is
trust-on-first-use over the authenticated tailnet, not an out-of-band
fingerprint check.

## 5. Finding the date to scrape from

Justin's instruction: look at existing holdings; the latest date found is
the winner; it should be in the data already.

- In the dl_wm repo record (`CLAUDE.md`, reversescrape entry dated
  2026-10-16): runs on 2026-10-16 included **latterdaychad, 2,394 posts,
  back to first visible post 2023-11-24**; holdings + sha256 logged in
  `outputs/ig_timelines/HOLDINGS_2026-10-16.md` (that file was not present
  in the perl checkout — environment switch, see §6). Earlier October
  captures were sparser (2026-10-07: 240 posts; 2026-10-13: 36).
- No later latterdaychad holding was found in the data accessible to Ziggy.
  **Winner: 2026-10-16.** Command: `reversescrape latterdaychad --from 2026-10-16`.

## 6. Environment differences found on Pearl (perl home)

Recorded because several cheat-sheet paths no longer match this home:

- dl_wm checkout: `~/repos/dl_wm` (not `~/Documents/repos/dl_wm`).
- Python env: micromamba env at `~/micromamba/envs/dl_wm`.
  No `cad` alias and no `reversescrape`/`topoff` wrapper in `~/.local/bin`
  in this home; scripts are run as
  `~/micromamba/envs/dl_wm/bin/python bin/<script>.py`.
- Outputs: `~/repos/dl_wm/outputs/ig_timelines/` (130+ account dirs,
  mostly 2026-11-18…21 captures). A separate `~/dl_wm_outputs` exists
  (2026-11-18) and was not used.
- Cookies: `conf/instagram.cookies.haddamgoel.txt` dated 2026-11-25
  (~398 h old at run time). The fresh-export profile
  `~/.config/google-chrome-goel/` does **not** exist in this home, so
  reversescrape's default fresh-cookie export cannot work here as-is.
- A prior attempt the same day, 2026-12-12 13:19 PT, had already run
  reversescrape on latterdaychad and failed:
  `I NEED COOKIES: every login is stuck`, 0 posts, output dir
  `latterdaychad_2026-12-12_reverse`. (Who ran it is not recorded in the
  artifacts; Ziggy did not.) Its summary/log remain in place, untouched.

## 7. The run (2026-12-12 17:20–17:23 PT)

At Justin's direction ("run reverse scrape on Latter-day Chad … swing for
the fences"), Ziggy launched on Pearl, in the background, logging to
`~/Desktop/claude/2026-12-12/reversescrape_latterdaychad_ziggy.log`:

```bash
cd ~/repos/dl_wm
~/micromamba/envs/dl_wm/bin/python bin/reversescrape.py latterdaychad \
    --from 2026-10-16 --stale-ok --no-fresh
```

`--stale-ok` was required because the only cookie file is from 2026-11-25;
`--no-fresh` because the goel Chrome profile does not exist in this home
(§6). The stale cookie was accepted by Instagram.

Run facts from `summary.json` / `run.log` in the output dir
`outputs/ig_timelines/latterdaychad_2026-12-13_reverse/`
(dir named by UTC date; run was 2026-12-13 01:20:36–01:23:17 UTC):

- **146 posts, 15 requests, end state `reached_until`.**
- Method: timeline query captured
  (`PolarisProfilePostsTabContentQuery_connection`); cursor is opaque, so
  no date jump — paged back from newest with Instagram's own cursors,
  written oldest-first. Pause 3–7 s, max 800 requests (defaults).
- Newest page at capture: 12 posts, 2026-12-08…2026-12-10.
- First post since `--from`: 2026-10-16 20:45:51 UTC,
  `https://www.instagram.com/p/Dekahj5vp8D/`, no collaborators, no credits.
- Last post in capture: 2026-12-12 19:50:23 UTC, shortcode `Dg3F65YPnQV`.
- **3 DATE MISMATCH flags** (taken_at vs post-id time differ by >1 h):
  `Df5Xn--vJfE` (taken 2026-11-18 22:04:47, id 2026-11-18 20:31:04),
  `Dgq_VsuhNBN` (taken 2026-12-07 22:52:58, id 2026-12-08 03:00:53),
  `DgqIV2dh0nV` (taken 2026-12-08 00:44:49, id 2026-12-07 19:00:18).
  Times as logged; mismatch means at least one of the two timestamps does
  not reflect original posting — no conclusion drawn here.
- Mask kept per post: shortcode, taken_at, id_time, owner, collaborators,
  caption credits (@handles only; caption text not kept).

SHA-256 of output files as they stood at 17:24 PT:

```
45b619b832298924efc09324f7f1f1890fe253f58c4523c38fa335344bc188c1  errors.jsonl
b63ee3962068adb0f128e2ef130a925f1b4463a6a22e714cb4dc9a1130248c8b  latterdaychad_timeline.jsonl
0b496d3678cee177101d7c0ff476f414db4dcbf8cb506203bd0166a4f1fe1da7  run.log
a5dbe193bef082e2e4f92080d112d22a517c1918b32a8a711fd587ad7166fdbe  summary.json
```

## 8. First read of the capture (descriptive only)

Computed by Ziggy from `latterdaychad_timeline.jsonl` immediately after
the run; no interpretation beyond counts:

- 146 posts, 2026-10-16…2026-12-12 (UTC dates).
- **CORRECTION (2026-12-12 ~17:35 PT, same day): the first version of this
  section wrongly said `timballard89` appeared zero times in the capture.
  That count checked only the collaborators and credits fields and missed
  the owner field — Instagram's owner blind spot (§7 mask note). Correct
  count: exactly one Ballard-owned post sits in Chad's grid in this
  window: 2026-11-30 20:14:29 UTC (12:14 PT), shortcode `DgYPELoBm2x`,
  owner `timballard89`, collaborators [`latterdaychad`], no credits. The
  same post is in the 2026-12-06 Ballard reverse capture. This supersedes
  the 2026-12-11 logged-out finding that the last confirmed joint post was
  2026-09-19 (`DdePda4xyAK`); the Nov 30 post was not visible in the
  logged-out check. Ballard-side caption mentions on 2026-12-01/03/08 are
  separate and would not show in a Chad-grid scrape.**
- Collaborator counts (posts where the account is listed; note Instagram
  leaves a post's owner off its own collaborator list, so
  `latterdaychad: 25` marks posts owned by others sitting in his grid):
  latterdaychad 25, shawnjohnsonlive 6, emanuelzevallos 5, theeisaac 5,
  yourimaginationisreal 4, ldsabuseonx 3, dshpod 3, joeyjux 3,
  risetolibertypod 2, israel.ihorowitz 2, and singletons.
- The four 2026-12-11 posts match the 2026-12-11 logged-out check exactly
  (09:00/11:00/14:00/18:00 PT; shortcodes Dg0N0zMBsCe, Dg0bixqBzhx
  co-authored joeyjux, Dg0wMhIhth9, Dg1LjlVNUAj) — logged-in and
  logged-out views agree for that day.

## 9. Limits and open items

- This capture is what one logged-in account's view of the grid returned
  on 2026-12-12. Deleted/private/story/tagged-only material is not in it.
  Absence in this capture is not proof of non-existence.
- Cookie is stale (2026-11-25) and the fresh-export path is broken in the
  perl home (no goel Chrome profile). A fresh cookie export route needs
  deciding before this login dies.
- Cheat-sheet paths (`~/Documents/repos/dl_wm`, `cad`, wrappers) do not
  match the perl home (§6); docs should be updated or the environment
  restored — Justin's call.
- Bridge depends on Pearl being awake and online. Muse cannot wake it.
- This file was written by Ziggy (Muse) at Justin's request on
  2026-12-12 and placed in the repo working tree uncommitted; committing
  is Justin's decision. A copy is kept in Ziggy's workspace under the
  laptop-bridge goal.

## Addendum, evening Dec 12: publication route

- Identified Chadverse material was NOT submitted again for Facebook/Meta public-share review, per Justin boundary. Anonymized page committed backfire-tracking ff42654; push to AntMerrill denied (Perl72 no write; Muse integration repo not selected; Justin declined phone login).
- Ziggy forked to Perl72/backfire-tracking, pushed branch chadverse-extended, opened AntMerrill/backfire-tracking PR #1, enabled Pages on fork. Live: perl72.github.io/backfire-tracking/chadverse-extended.html (anonymized), chadverse-extended-identified.html (identified, 4e6cb2e), rigid-grid-2.html (paper continuation, e363a8e, then b5a03b9 twins/owner-blind-spot/operator history, timeline figure, cards, Ziggy credited openly as robot author at Justin direction).
- Chad-focused library imported into Chadverse space: 21 backfire-tracking documents, exclusion by lack of Chad focus.
- Justin casting recorded: Chad is case in point, an M4 robot in his designation; twins p1/p2 were door in, owner blind spot was hole, then group/operator, notation changed as ideas imposed on data.
