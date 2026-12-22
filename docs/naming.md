# Session naming convention

Every session gets a name of this shape, and Marshal always says sessions this way (never "session 6"):

    [PROJECT] what it is for -where

Example: `[PROJECTA] scoring changes on the test server -srv`

No intent word: one session plans, builds, reviews and deploys, so a PLAN, BUILD or DEPLOY label soon goes
wrong. Exception: a session that really is research keeps `RESEARCH:` (example:
`[PROJECTB] RESEARCH: which queue library to use -local`).

The project codes and location tags below are EXAMPLES. Edit the tables to fit your projects,
then keep them stable: Marshal and every session use them.

## Project codes (the bracket)

| Code | Project | Repos |
|---|---|---|
| PROJECTA | ProjectA (the web app) | project-a-api, project-a-web |
| PROJECTB | ProjectB (the data pipeline) | project-b |
| PROJECTC | ProjectC (a side project) | project-c |
| MSL | Marshal itself | marshal |

The part after the bracket is plain words, under about 8 words, no codes.

## Location tag (the part after the last hyphen)

| Tag | Where the session runs |
|---|---|
| -cloud | Anthropic's cloud container (survives your laptop being off; no access to your machines) |
| -local | On your own computer |
| -wsl | On your computer, in WSL (the Linux side of Windows) |
| -srv | On a server you own (use a more specific tag, for example `-buildbox`, when you have several) |

Add your own tags (one per machine) to this table.

**Why a hyphen, not an at sign:** the session messaging tool treats `name@something` as a team address and
rejects it ("must be a bare teammate name"), so a session titled `... @srv` could not be messaged. Write the
tag with a hyphen.

## Rules

- Name a session in its first minute. Rename it when what it is for changes.
- Marshal puts the full session id in `state/sessions.md` only, never in what it tells the owner.
- Marshal may rename sessions to match this convention (reversible; titles only).
