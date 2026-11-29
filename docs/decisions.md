# Decision record

**1. Data model and source links**
- **Choice.** Store facts and compute statuses; seed ids are the primary keys. A week is the `date` of its Chicago Monday, a due date a plain `date`, a moment a UTC `timestamptz`. An Issue's source is a foreign key (`source_measurable_id`) plus `source_week`, both or neither; a To-Do links back with `source_issue_id`, kept in the same team by composite FKs. Postgres holds every rule it can: partial unique indexes (one unsolved Issue per cell, one live meeting per team), one score per cell, and CHECKs on ranges, Monday weeks, solved ⇔ note and goal shape.
- **Rejected.** A JSON source field (can't be indexed or kept unique); stored statuses (they go stale).
- **Cost.** Statuses are recomputed on every read (cache per team and week at scale). Who may own an item spans users and memberships, so the API checks that rule.

**2. API design**
- **Choice.** Resources sit under their team, the security boundary; record routes take the team from the record, never the URL. Changes that carry rules are named actions (make-issue, solve, advance, end). Responses carry computed values, so the browser holds no rules. One error shape, `{"error":{"code","message"}}`, documented in OpenAPI at `/docs`, from which the frontend's types are generated.
- **Rejected.** Generic PATCH (hides rules inside field diffs); GraphQL (unneeded at this size).
- **Cost.** Other teams' data returns **404, not 403**, so ids don't leak; an Observer writing in their own team gets 403.

**3. Real-time transport and meeting state**
- **Choice.** The **database owns the meeting** (section, `section_started_at`, facilitator). Commands go up over REST; hints come down over **SSE**, sent by `pg_notify` inside the writer's transaction, so only committed changes notify. Browsers refetch through the guarded API. The timer is a start time plus `server_now`, so a wrong laptop clock doesn't matter; an overrun shows "over time" and never advances.
- **Recovery and races.** Listen, then fetch: every connect or reconnect refetches once subscribed. Advance names its `from_section` (a stale double-click gets 409), and meeting commands lock the meeting row, so a Rate can't land after an End.
- **Rejected.** WebSockets (traffic down is one-way, and SSE reconnects on its own); server memory (lost on restart); Redis (Postgres covers it here).
- **Cost.** One connection per open tab.

**4. Duplicate-free Make it an Issue**
- **Choice.** The database decides: a partial unique index on `(source_measurable_id, source_week) WHERE solved_at IS NULL`, with `INSERT … ON CONFLICT DO NOTHING`. The winning request gets **201**; everyone else gets the winner's Issue with **200**. The server rechecks that the cell is off track (409 if not).
- **Rejected.** Check-then-insert in code: without the index, 12 concurrent clicks on a Rock made **4–5 Issues**.
- **Cost.** Only unsolved Issues are unique, so a cell can raise a new Issue once the old one is solved (the seed's i6).

**5. Unchanging past summaries (described, not built)**
- **Today.** Summaries are computed from current data (the reviewed week is the one before the meeting; items count if solved or created inside `[started_at, ended_at]`), so a later edit could change history.
- **Fix.** When a meeting ends, store its summary on the meeting as an immutable JSON snapshot, names included; seeded meetings get theirs at seed time.
- **Cost.** A snapshot can't be corrected, and that's the point of history: corrections become notes. The larger alternative is versioned rows queried "as of" a time.

**Proof.** Each safeguard was removed once in a scratch copy, and every removal failed a test (`docs/testing.md`).
