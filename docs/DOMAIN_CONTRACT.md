# Missoula Pro-Am Domain Contract

This is the canonical operating contract for core tournament behavior. When this
file conflicts with older docs, this file wins and the older doc should be
updated or marked stale.

## Authority Order

1. `docs/DOMAIN_CONTRACT.md`
2. Executable workflow tests that cite this contract
3. `FlightLogic.md` for flight-builder algorithm detail not repeated here
4. Feature recon docs and `docs/solutions/**`
5. Historical chat notes and archived audits

## Core Workflow

The normal operator workflow is:

1. Import or enter competitors.
2. Configure events, Friday Night Feature, Saturday spillover, and flight sizing.
3. Run preflight and resolve blocking data problems.
4. Generate heats.
5. Build pro flights.
6. Place Pro-Am Relay in the final flight before college spillover.
7. Integrate Saturday college spillover.
8. Recompute dependent saw-block/field-prep state.
9. Score, publish standings, and settle payouts.

Any one-click or async workflow that claims to build the show must execute the
same sequence. Route shortcuts must not skip relay, spillover, or dependent
recompute steps.

## Partnered Events

Partnered events require a real pair. A competitor must not be placed solo in a
partnered heat by default.

A valid generated pair requires:

- Both competitors are active and entered in the same partnered event.
- Each side's partner name resolves to the other side.
- Self-references are invalid.
- Blank, unresolved, or nonreciprocal partner references are blocking data
  issues for heat generation.

Preflight should report partner problems, but heat generation must also enforce
them. Reporting a partner problem is not enough.

Preflight recovery may normalize reciprocal typo matches and pair only entrants
with neither an outbound declaration nor an inbound claim. Every named,
one-sided, ambiguous, self-referential, or gender-invalid declaration requires
an operator decision in the partner repair queue. Completed result records are
never rewritten during partner repair. Partner repair is locked once any result
is completed or the event is finalized; pairing declarations must not diverge
from scored history.

Allowed partner-event shapes:

- Jack and Jill: mixed-gender saw pair.
- Double Buck: same-event saw pair; gender rules come from event config.
- Partnered Axe Throw: managed by its dedicated prelim/final state machine, not
  standard heat generation. Its authoritative pairs live in `Event.event_state`;
  competitor partner fields are not a duplicate source of truth. Preflight must
  prove that every entered competitor appears in exactly one state-machine pair,
  every pair has a prelim score, and the finalists have been advanced before a
  show card is built.
- College partnered events: same enforcement standard as pro partnered events.

## Heat Generation

Heat generation owns event-level placement only. It must:

- Use active competitors who are entered in the event.
- Check each active college athlete against the six closed-event limit.
  Count the event once regardless of the saved name or ID. An open event
  counts only if the operator has changed it to closed.
- Respect event-specific capacity.
- Keep nearby pro ability ranks in the same heat. Rank 1 is fastest.
  Use the better-ranked partner to order a pair. Group marked slow Springboard
  cutters near the end. A gear or left-dummy conflict takes priority.
- With no relevant rankings, keep the existing unranked distribution.
  Judges supply ranks and slow flags. The scheduler does not infer cut times.
- Keep reciprocal partner units together as one stand unit.
- Reject generation when a partnered entrant is invalid; do not publish a
  partial event or show with that entrant omitted or placed solo.
- Separate every entry using the same declared gear. A pair on one stand is
  one entry. Expand the heat count when needed. Apply the same checks to
  late entries, manual moves and gear repairs.
- Preserve a shared item through linked loans, a lender's scratch and cleanup
  of unused registrations. Two borrowers still need separate heats when the
  owner is absent. Use distinct item groups for different school saws.
- A SHARING answer records a loan. USING records a partner confirmation for
  that event. Never infer a partner confirmation by mirroring a loan or the
  other entrant's answer. Apply matching USING declarations only to eligible
  unclaimed pairs before scoring. Partnered Axe uses its own bracket.
- Keep a checked gear box with no details visible until the judge records
  the loan, adds the athlete to a named group or confirms there is no
  additional loan. A reciprocal record alone does not clear the missing answer.
- Treat `HeatAssignment` as the authoritative roster and stand-assignment store;
  use the `Heat` roster APIs rather than writing a second representation.
- For dual-run events, assign every entrant to a different physical stand or
  course in run 2, including a one-person heat.
- College Obstacle Pole is dual-run on Pole 1 / Pole 2 and uses the best time;
  Pro Obstacle Pole is explicitly single-run.

Generation must prove that every eligible entrant can be placed without a
same-heat gear conflict before replacing an existing schedule. If event-specific
constraints make a valid placement impossible, it fails without mutating the
current heats. Direct event generation validates declarations relevant to the
event and its gear family. A blank affirmative answer has no known scope and
blocks the affected pro athlete's events with personal equipment. It does not
block an individual Stock Saw build. Preflight still checks all declarations
for the full show.

## Flight Generation

Flights are a Saturday pro-show construct. Friday college heats do not enter
flights except selected Saturday spillover.

Flight sizing modes:

- Count mode: use the operator's saved `num_flights`.
- Minutes mode: compute `ceil(total_pro_run1_heats * minutes_per_heat /
  target_minutes_per_flight)` after the relevant heats exist.
- The builder may clamp unsafe counts to preserve minimum useful flight size.

One-click generation must not resolve minutes-mode flight count before fresh
heats are generated. A saved minutes-mode config is only meaningful against the
generated heat count.

Every flight rebuild clears existing flight assignments and is forbidden once
any flighted heat is completed. Before scoring begins, every rebuild path must
immediately rerun:

1. Pro-Am Relay final-flight placement.
2. College spillover integration.
3. Saw-block/field-prep recompute.

Manual flight edits may rearrange heats only when they preserve each event's
ascending heat-number sequence across the whole Saturday show. Reorder APIs
must reject an invalid order; an audit warning after the schedule has changed
is not sufficient.

Read the saved assignments in Preflight before publishing. A pending heat with
an invalid stand, incomplete saw pair, shared item used by different entries,
or repeated course is a blocker. An out-of-order event is also a blocker.
Rebuilding can repair these errors. The post-generation check must roll back
a full build if it leaves them in place. Athlete rest and changeover spacing
are planning targets that still need a judge's review.

## College Spillover

Saturday college spillover is not an independent schedule. It is integrated into
the Saturday pro flight sequence after pro flights are built.

Mandatory rules:

- Speed Climb and Chokerman Run 2 move to Saturday. Chokerman closes the show.
- Pro-Am Relay is placed before college spillover so mandatory closing events can
  still land after it when configured.
- The flight builder plans all unplaced heats for each selected event together.
  It can retry in reverse order when an early choice would leave insufficient
  recovery or reset time. Keep the final run and heat sequence in order.
  Preserve pre-existing placements and the Chokerman closing block.

## Physical Stand Rules

Single Buck, Double Buck and Jack & Jill share eight stands. The first hand-saw
heat of each day uses stands 1–4. The next uses 5–8. Alternate in actual running
order across event, gender and flight boundaries. At most four solo entries or
four intact pairs can cut at once. Non-saw heats do not reset the rotation.

The owner confirmed on 2026-12-17 that **college and pro Stock Saw use stands
1 and 2**. Two cutters take one stand each. Single-cutter heats alternate 1, 2,
1, 2 within each run. Two-cutter heats do not advance the solo rotation.
Hot Saw uses stands 1–4. Review changeover warnings for all three saw setups.

Save the running order with its stand assignments. A failed reassignment must
roll back the reorder. Preserve completed heat records, including old numbers.

Springboard rule:

- Left-handed pro Springboard cutters use dummy 4.
- Each heat can use stand 4 for at most one left-handed cutter.
- The generator adds heats until no heat needs the left-handed dummy more than
  once. It fails before replacement if the configured stand set cannot support
  that layout.

## Preflight And Blocking

Preflight is a safety gate, not a substitute for service-layer validation.

Every synchronous and background full-show build runs a fresh pre-generation
preflight while holding the schedule-writer lock. The pre-generation phase
checks configured inputs; it must not treat not-yet-generated flights, relay,
spillover, or saw blocks as input blockers. After generation, the same build
validates the completed show before its one final commit. A failure in any phase
rolls the entire request back.

Blocking for generation:

- Partnered-event blank, unresolved, self-reference, or nonreciprocal pairs.
- Partnered Axe state that has missing/duplicate entrants, incomplete prelims,
  or no confirmed finals bracket.
- Missing details on an affirmative gear answer, unknown or ambiguous names,
  self-references, unparsed details, and unmapped gear declarations.
- Invalid event capacity.
- Missing required event configuration.
- Any placement that would put competitors sharing declared gear in the same
  heat.
- Generated-show corruption that would make printouts or scoring wrong.

Completed Partnered Axe prelim rows are qualifier evidence, not immutable finals
history. A first finals-card build may replace the preliminary show heats. Once a
final score exists, a finals heat is completed, or the state reaches `completed`,
the finals card is protected like every other scored event.

Warning-only:

- Advisory schedule quality warnings when a valid but suboptimal schedule can
  still run.
- Multiple left-handed heats in one flight or adjacent left-handed heats
  across a break. Check dummy changeover time.
  At most one left-handed pro cutter may occupy a heat.

## Handicap Marks And Scoring

For college Underhand Hard Hit and Standing Block Hard Hit, the fewest cuts
win. The faster elapsed time breaks a tie. Preserve the scoring convention
of an existing event that already has results.

Every heat entrant must have a result or an explicit non-finish before the heat
can be completed and the event finalized. A blank entrant keeps the heat open;
for dual-run events, an earlier run's score does not substitute for the current
run. DNF, DQ, and scratched results do not require an invented numeric value.
Recorded one-timer partial results retain the existing operator review path
and prevent automatic finalization.

Best-run values are derived from the entered runs using the event's scoring
order. Recalculating after a run changes or is cleared replaces the derived
value; clearing every run clears both `best_run` and `result_value`. Cumulative
events sum entered throws, including valid zero scores, and have no total when
all throws are absent. A partial aggregate does not authorize finalization.
Results reports display recorded final positions first, with unplaced rows
after them; equal positions retain stable row order without changing the tie.

For handicap time events, every active entrant must have an explicitly
reviewed start mark before their heat can be scored. A zero-second mark is a
valid intentional scratch and must be recorded as reviewed; it must never be
assumed merely because a result row has the database default of `0.0`.

T1/T2 measure raw cutting duration from the competitor's own legal start.
Following STRATHMARK's shared `Handicap-Mark-Math.md` foundation, official
handicap completion on the common count is **start mark + raw cutting duration**.
The average remains raw in storage, reports, result sync and residual export.
The owner reaffirmed this shared convention on 2026-10-13; the earlier
subtraction was an implementation error, not a different sporting policy.
This correction has no historical backfill or automatic re-finalization.
Finalized live feeds retain recorded positions. A later explicit score
correction uses the current calculation and existing correction/payout rules.

Preflight reports unreviewed handicap entrants. Heat scoring enforces the same
rule and redirects the judge to the mark-review page before any score is
written. Heat regeneration preserves scored heat history by refusing to
regenerate events with completed results, including bulk and Friday workflows.
Once a heat is completed, its roster cannot be moved, expanded, deleted, or
renumbered through heat-board scheduling controls. Its flight placement and
stand assignments are also historical record: manual reorder and saw-block
recompute must preserve them.

For events with `handicap_authority_mode = shadow`, STRATHMARK V2 output is a
separate recommendation-only record. The field is prepared and issued
atomically; per-row selection or applying the recommendation to
`EventResult.handicap_factor`, `predicted_time`, or `mark_assigned_at` is
forbidden. Missoula owns official scoring. STRATHMARK receives only stable
pseudonymous identities and eligible numeric settlement/void evidence through
the separately authenticated shadow contract.

Authoritative handicap numbers are deterministic. No LLM provider participates
in numeric prediction, mark optimization, shadow receipt authority, or official
scoring. Newer language models may assist engineering or optional reviewed
narrative work, but they must remain outside these race-day authority paths.

Every accepted score request has a durable request-ID receipt. Score undo
supersedes but does not delete that receipt. The receipt belongs to tournament
history, retains the original heat ID even if an undone heat is regenerated,
and loses replay authority without deletion if its issuing user is removed.

Prepared offline packages bind the existing lock-independent heat identity
(roster, stands and schedule placement). Acquiring an edit lock does not replace
that field. Optimistic row versions also change for locks and scores, so they
are not a schedule identity. The separate scoring-state digest still rejects
stale score writes. Exact accepted retries resolve through their durable receipt.
The existing replay endpoint authenticates its user-bound HMAC in place of an
expired form CSRF token; ordinary score entry retains normal CSRF protection.

## Production Parity

Local SQLite success does not prove Railway/PostgreSQL behavior. Local Python
success does not prove production Python behavior.

Any deploy-gating validation must either run with production-shaped dependencies
or state the mismatch plainly. Tests that only prove SQLite/Python-local behavior
must not be described as production-ready evidence.

## Stale Or Contradictory Docs To Reconcile

- Older `FlightLogic.md` revisions and historical notes allowed unpaired
  partnered entrants to be placed solo. That rule is stale under this contract.
- The 2026-12-17 owner clarification supersedes the 2026-04-27 stand ruling.
  The old Stock Saw numbers 7 and 8 belong only to historical records.
- Any route or doc that presents preflight as optional for blocking partner data
  is incomplete. Generation must enforce the same invariant.
