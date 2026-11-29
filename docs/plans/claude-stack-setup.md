# Claude-based engineering stack: setup plan and budget

Drafted 2026-11-28. Status: for Jack's review, nothing below has been done yet.

Prompted by Eric's use-of-funds note: set up a full Claude-based stack so software
engineering can scale from the outset, with everything in shared systems Claude can reach.

## Where we are

The repo already runs the right loop: ticket row in `ROADMAP.md`, plan saved to
`docs/plans/`, review, implementation, CI, findings written back. The problem is
ownership and reach, not process:

- `stingray-core` and the demo sit under the personal GitHub account `Trigger-nav`.
- Commits carry a personal email address.
- Claude runs only on Jack's laptop, in Jack's personal Claude account.
- `CLAUDE.md` is 104 KB and loads in full every session. `.claude/` is empty.
- Business documents are loose Word files in the code folder.
- Hetzner, DNS and the weather-data credentials are assumed to be in Jack's name (to confirm).

## Target state

Company-owned accounts, a shared tracker and document home, and Claude installed where
the work happens, so a second engineer or an intern gets the same context and the same
process on day one. Claude proposes, a human merges.

## Phase 1: ownership (do first, about a day)

1. Create a GitHub organisation owned by Stingray Marine Technology, with a company-domain
   owner email and a second owner as backup.
2. Transfer `stingray-core` and the demo repo into it. Git remotes redirect automatically.
3. **Before the transfer**, put the demo on a custom domain (for example
   `demo.stingraymarinetechnology.com`). GitHub Pages URLs do not redirect, and the Hetzner
   API only allows `https://trigger-nav.github.io` in `STINGRAY_CORS_ORIGINS`. Update that
   value in the VM's `.env`, restart, and check the demo still gets a plan. Then update
   `deploy/.env.example`, the README and `CLAUDE.md` references.
4. Org settings: require two-factor authentication, protect `main` (pull request plus
   passing CI required), give access through teams, not personal invites.
5. Switch commit identity to a company-domain email.
6. Move Hetzner, the domain registrar and DNS, and the CMEMS, CDS and NGA/NOMADS accounts to
   a company email. Store credentials in a shared password manager, never in the tracker,
   wiki or repo.

## Phase 2: give Claude access (about a day)

1. Open a Claude Team workspace under the company domain (minimum two seats). Move this
   project and its context there.
2. Install the Claude GitHub App on the org's repos (`/install-github-app` from Claude Code).
   It asks for read and write on contents, issues and pull requests.
3. Turn on automatic code review for pull requests, and the `@claude` mention workflow so
   Claude can pick up an issue or respond to a review comment without a laptop session.
4. Put the business documents (business case, product spec, pilot programme, pitch crib,
   one-pagers, savings methodology) somewhere shared that Claude can read: the Claude
   project, or the wiki chosen in Phase 4.

## Phase 3: make the repo ready for more than one person (two to three days)

1. Slim `CLAUDE.md` to a one-to-two page index: what Stingray is, the five design
   principles, conventions, ways of working, and pointers. Move each ticket's gotcha
   paragraph into `docs/gotchas/` (one file per area: optimiser, lattice, ingest, deploy,
   api, fit). Fix the stale header lines ("Current state (July 2026)", "Phase 0 tickets are
   the active scope").
2. Add `.claude/settings.json` with shared permissions, and saved commands for the two
   repeated flows: "plan ticket N to `docs/plans/`" and "close ticket N (update ROADMAP row
   and gotchas)".
3. Add a short `CONTRIBUTING.md`: branch, plan, review, CI, merge. This is what an intern
   reads first.
4. Migrate open `ROADMAP.md` rows into the tracker chosen in Phase 4, one issue per ticket,
   keeping the agreed scope and acceptance criteria. `ROADMAP.md` stays as the phase-level
   view; done tickets stay where they are.

## Phase 4: tracker and wiki (decision still open)

Both routes are free at this team size, so this is a decision about people, not money.

| | GitHub only | GitHub plus Atlassian |
|---|---|---|
| Tickets | GitHub Issues and Projects | Jira |
| Documents | Repo `docs/` plus the shared Claude project | Confluence |
| Claude access | Native, through the GitHub App | Through the Atlassian connector |
| Best when | The team is engineers | Plymouth, funders or non-engineers need to work in it |
| Cost | Included | Free up to 10 users, then per-user |

Default if nothing forces the choice: GitHub only, revisit when the first non-engineer
needs to track or write something. Phases 1 to 3 do not depend on this.

## Phase 5: guardrails

- Claude opens pull requests; a named human approves and merges. No direct pushes to `main`.
- Full test suite (`pytest -m ""`) must pass before merge, as CI does today.
- Vessel position data stays out of anything Claude can read by default (design principle 5).
- Production deploys stay a human-run runbook step.
- Review what the Claude GitHub App can reach each time a repo is added.

## Budget

List prices in US dollars per month, checked 2026-11-28, before VAT.

| Item | Unit price | Now: 2 people | Grant-funded: 4 people |
|---|---|---|---|
| Claude Team, premium seat (heavy engineering use) | $100, annual billing | 1 = $100 | 2 = $200 |
| Claude Team, standard seat | $20, annual billing | 1 = $20 | 2 = $40 |
| GitHub Team | $4 per user | $8 | $16 |
| Jira and Confluence | Free up to 10 users | $0 | $0 |
| Claude API usage for CI automation | Metered | $0 | $50 (assumption) |
| **Per month** | | **$128** | **$306** |
| **Per year** | | **$1,536** | **$3,672** |

Notes:
- Team sizes and the seat mix are assumptions; change them and the totals follow.
- The API allowance is a placeholder, not a quote. Real usage depends on how many pull
  requests Claude reviews and how many issues it implements unattended.
- Monthly billing on Claude Team is $25 standard and $125 premium.
- If Atlassian is chosen and the team passes 10 users, Jira Standard is $7.91 per user and
  Confluence Standard about $6.70 per user (the Confluence figure is from a community post,
  not Atlassian's price list).
- GitHub's free organisation tier may be enough to start; the Team tier is budgeted for
  branch protection on private repos, which should be confirmed on GitHub's plan page.
- Setup effort is about a week of internal time across Phases 1 to 3, not a hire.

## Draft use-of-funds line

> **AI-assisted engineering environment (12 months): about $3,700.** Company-owned source
> control, issue tracking and documentation with Claude integrated for planning,
> implementation and code review under human sign-off. Lets a small team deliver the
> software scope at the pace of a larger one, and keeps all project IP and process in
> company-controlled systems from the start. Covers four seats and automation usage;
> setup is done in-house.

Convert to pounds at the rate the application uses.

## Open decisions

1. GitHub only, or Atlassian alongside (Phase 4).
2. Team size and seat mix to budget for.
3. Custom domain name for the demo.
4. Who the second org owner is.
