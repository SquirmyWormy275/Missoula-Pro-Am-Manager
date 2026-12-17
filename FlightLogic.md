# Flight Logic — Missoula Pro Am Manager

`docs/DOMAIN_CONTRACT.md` is the canonical operating contract for core tournament behavior.
This document is the detailed reference for flight-builder and heat-generation algorithms.
Update both files when flight or heat rules change. If this document conflicts with
`docs/DOMAIN_CONTRACT.md`, the domain contract wins.

---

## Table of Contents

1. [What a Flight Is](#1-what-a-flight-is)
2. [Competition Format Overview](#2-competition-format-overview)
3. [Pro Day Flight Rules](#3-pro-day-flight-rules)
   - 3.1 [Default Flight Size](#31-default-flight-size)
   - 3.2 [Competitor Spacing](#32-competitor-spacing)
   - 3.3 [Stand Conflict Rules](#33-stand-conflict-rules)
   - 3.4 [Event Order and Variety](#34-event-order-and-variety)
   - 3.5 [Partnered Axe Throw](#35-partnered-axe-throw)
   - 3.6 [Gear Sharing](#36-gear-sharing)
   - 3.7 [Dual-Run Pro Events](#37-dual-run-pro-events)
   - 3.8 [Springboard Flight Opener](#38-springboard-flight-opener)
4. [College Saturday Overflow Rules](#4-college-saturday-overflow-rules)
   - 4.1 [Chokerman's Race (Mandatory Saturday)](#41-chokermans-race-mandatory-saturday)
   - 4.2 [Other College Spillover Events](#42-other-college-spillover-events)
   - 4.3 [Priority Order for Saturday Overflow](#43-priority-order-for-saturday-overflow)
5. [Heat Generation Rules](#5-heat-generation-rules)
   - 5.1 [Ability groups](#51-ability-groups)
   - 5.2 [Dual-Run Event Heat Generation](#52-dual-run-event-heat-generation)
   - 5.3 [Springboard Left-Hand Dummy](#53-springboard-left-hand-dummy-stand-4)
   - 5.4 [Saw Stand Groups](#54-saw-stand-groups)
   - 5.5 [Partner Unit Placement](#55-partner-unit-placement)
   - 5.6 [Springboard Slow Heat Flag](#56-springboard-slow-heat-flag)
6. [Stand Configurations](#6-stand-configurations)
7. [Algorithm Details](#7-algorithm-details)
   - 7.1 [Greedy Heat Ordering](#71-greedy-heat-ordering)
   - 7.2 [Heat Scoring Formula](#72-heat-scoring-formula)
   - 7.3 [Constants](#73-constants)
8. [Operating limits](#8-operating-limits)
9. [Build Order and Execution Sequence](#9-build-order-and-execution-sequence)
10. [Edge Cases and Special Handling](#10-edge-cases-and-special-handling)

---

## 1. What a Flight Is

A **flight** is a named group of heats that run sequentially during the pro competition show.
Flights are the primary unit of crowd management — the director calls each flight, the heats within
it run back-to-back, and then there is a break before the next flight.

- A flight contains heats from **multiple different events** to maintain crowd variety.
- A flight has a **status**: `pending`, `in_progress`, or `completed`.
- Flights are numbered sequentially starting at 1.
- Each heat belongs to exactly one flight (via `Heat.flight_id`).

Heats from the college day (Friday) do **not** get assigned to flights — flights are a Saturday
pro-day construct, except for Saturday college overflow heats (see Section 4).

---

## 2. Competition Format Overview

| Day | Division | Format |
|-----|----------|--------|
| Friday | College | Each event runs as a batch of heats. List-only events have no heats. |
| Friday evening | Selected events | The Friday Night Feature has its own running order. |
| Saturday | Pro and selected college | Flights interleave events. Chokerman Run 2 closes the final flight. |

## 3. Pro Day Flight Rules

### 3.1 Default Flight Size

The default is eight regular pro heats per flight, with a shorter last flight
if needed. An explicit count or minutes-based target balances the regular
heats across the chosen number of flights. Nine heats in four flights give
3, 2, 2 and 2. A small field can reduce the requested number. Partnered Axe,
Relay and Saturday college heats are added separately, so final sizes vary.

### 3.2 Competitor Spacing

The flight audit measures the difference between positions in the full
Saturday order. Two adjacent slots have a gap of one, even across flights.
It uses assignment identities so a college and a pro athlete with the same
registration number remain distinct. Rest is a preference. Judges must
review short gaps before publishing.

| Next event | Minimum gap | Target gap |
|---|---:|---:|
| Springboard | 6 | 8 |
| Hand saw | 5 | 7 |
| Other events | 4 | 5 |

### 3.3 Stand Conflict Rules

The following event pairs share physical equipment and need reset space in the global Saturday
order:

- Cookie Stack / Standing Block
- Hot Saw / Stock Saw
- hand-saw events / Stock Saw
- hand-saw events / Hot Saw
- Obstacle Pole / Speed Climb

The minimum position gap is eight, which leaves seven intervening heats.
The builder first considers compatible setups. When no compatible option
remains it can still build a conflicted order. Preflight shows the affected
heats, and the heat-sheet preview warns about changes across flights.
A warning requires a field-crew decision before the show.

### 3.4 Event Order and Variety

Aim for variety in each flight. Multiple heats from a quick event such as
Obstacle Pole can fit in one flight. The target for a particular event is
the event's heat count divided by the number of flights, rounded up.

For example, an event with 11 heats across four flights has a target of
three heats per flight. The builder penalizes a fourth. Shared fields,
athlete rest and the required closing events can still make flights uneven.
Keep each event's heats in order throughout the show.

### 3.5 Partnered Axe Throw

All registered pairs throw in the preliminary competition before the show.
The top four qualify. The [Partnered Axe service](services/partnered_axe.py)
tracks the results. The flight builder creates one show heat per qualifying pair.

- Use the qualifying order. Assign one pair per flight while enough flights exist.
- With fewer flights, keep consecutive pairs together in sequence. Four finals
  in two flights give 1 and 2 in the first, then 3 and 4 in the second.
- Read the dedicated Partnered Axe state. Preserve an active or completed final.

### 3.6 Gear Sharing

The heat generator separates distinct entries that use the same equipment.
One entrant and two borrowers of that item need three heats. Two saw partners
are one entry. If either partner shares a saw with another pair, those pairs
need separate heats. Use different item groups for two different school saws.
SHARING identifies an equipment loan. USING identifies a partner confirmation.
A reciprocal gear entry never supplies the other person's confirmation.
Only two matching USING declarations can fill an eligible, unclaimed team
through **Apply Confirmed Partners**. Check any older imported confirmations
with both people before using that action.

A checked sharing box without details needs a judge's decision. Use the
[gear checklist](docs/SCHEDULING_VERIFICATION.md#2-reconcile-equipment)
to record the item or confirm a correction. Scratching the lender keeps the
remaining users of that item separate.

Allocate more heats when needed. Invalid declarations block generation.
Check saved stands after edits. Gear Sync moves a confirmed pro pair together
or leaves a conflict for the judge. Flight spacing is an additional preference.

### 3.7 Dual-Run Pro Events

Pro Obstacle Pole runs once. College Obstacle Pole, Speed Climb and
Chokerman's Race run twice. The ordinary pro flight builder collects Run 1.
A new dual-run pro event would need additional scheduling support.

### 3.8 Springboard Flight Opener

The builder favors Springboard at a flight's start and Hot Saw at its end.
These are preferences. Field setup, rest and heat order may prevent them.
The saved `flight_position` determines the printed running order.

---

## 4. College Saturday Overflow Rules

The second runs of Speed Climb and Chokerman's Race are automatic.
Judges select any additional events. The builder looks for clearance on
Pole 2 before it adds Speed Climb. If the pro plan leaves no room for the
climb, it tries a plan with extra space after the last Obstacle Pole heat.
It then places the fixed Chokerman closing block so the optional college
heats can take those competitors' rest into account.

### 4.1 Chokerman's Race (Mandatory Saturday)

Run 1 stays on Friday. Place every Run 2 heat in sequence at the end of
the last Saturday flight. Keep the entrants together and switch courses.
The closing block follows the relay when the relay is present.

### 4.2 Other College Spillover Events

The judge can select a placement preference for additional college events.

- **Round-robin** cycles through flights in order.
- **Cluster** prefers an early flight with fewer than eight heats. Once every
  flight is full it prefers a flight with the smallest workload.

The planner tests the end of each eligible flight, including the slot before
the Chokerman closing block. It checks the full Saturday order using division
and competitor ID. It favors recovery first, then the fewest and mildest
new stand conflicts. It also tries interior positions for a clean field
change when the flight ends create problems.

Before saving any of that event's positions, the planner checks the proposed
sequence as a whole. When conflicts remain, it can try placing the last
heat first and working backward. It keeps the second plan only when recovery
or setup improves and the other measure does not worsen. The final event
order still runs from first to last. Check any remaining warnings in Preflight.

- Selected IDs are accepted only for college events in the current tournament.
- Only heats without an existing `flight_id` are assigned (previously integrated heats are not moved).
- Heats are ordered by `run_number` then `heat_number` within each event.
- Existing flight positions must be present, positive, and unique within each flight; integration
  rejects malformed schedules instead of guessing their order.
- Chokerman's Race is not affected by these choices; Run 2 remains the sealed show closer, and later
  integrations insert ahead of an existing pending Chokerman closing block.
- Once any flight has started, or any flighted heat is completed, new spillover cannot be integrated
  because the running order is already operational or historical record.
- Manual reorder controls must preserve the Chokerman Run 2 closing suffix and heat-number order.
  They reject rather than commit an invalid closer, and all manual flight/roster editing freezes once
  any flight starts. Dependent saw-block reassignment and gear-sharing heat synchronization freeze at
  the same boundary. Event setup, Friday Feature selection, and Saturday priority also freeze there,
  because they are inputs to the published running order. Scratches remain available through the
  dedicated cascade workflow.
- Primary schedule generation is one transaction: heat/flight generation, Pro-Am Relay placement,
  college spillover, and saw-block assignment either all commit or all roll back. Saw-block assignment
  is not deferred housekeeping because its stand decisions are part of the published running order.

### 4.3 Priority Order for Saturday Overflow

When Friday scheduling is tight and additional events must move to Saturday, the preferred order
for which events are candidates (beyond Chokerman's Race Run 2) is:

1. Men's Standing Block Speed
2. Men's Standing Block Hard Hit
3. Women's Standing Block Speed
4. Women's Standing Block Hard Hit
5. Men's Obstacle Pole

This order is a guideline for the judge, not automatically enforced.

---

## 5. Heat Generation Rules

The [heat generator](services/heat_generator.py) runs before flight building. Heats must exist
before flights can be built. The heat generator determines who is in each heat and what stand
they are assigned. The flight builder then orders and groups those heats into flights.

### 5.1 Ability groups

Rank 1 is fastest. With twelve ranked cutters, four stands and no conflicting
gear, expect ranks 1–4, 5–8 and 9–12 together. With five entrants and four
stands, prefer ranks 1–3 and 4–5. Rank a partnership by its better-ranked
member. Place unknown ranks after ranked entries.

A compatible earlier stand can take a later entrant when shared equipment
or handedness would prevent a consecutive group. Without relevant rankings,
use the existing unranked distribution. Slow flags still apply to Springboard.

### 5.2 Dual-Run Event Heat Generation

Generate two sets of heats with matching rosters. Keep the same people
together and switch their courses. For a solo entrant, course 1 on the
first run means course 2 on the next. Both courses must be available.
The faster time counts.

College Obstacle Pole runs twice on the selected day. Speed Climb and
Chokerman's Race move only Run 2 to Saturday. Speed Climb course numbers
1 and 2 correspond to physical poles 2 and 4, respectively.

### 5.3 Springboard Left-Hand Dummy (Stand 4)

At most one left-handed cutter can use a given heat. Reserve dummy 4 for
that cutter, expand the schedule when necessary, and block generation if
dummy 4 is unavailable. Spread these heats across flights when possible.
Check any flight with several left-handed heats and two consecutive uses
across a flight break. The field crew confirms actual dummy replacement.

### 5.4 Saw Stand Groups

Hand saw events (Single Buck, Double Buck, Jack & Jill) use stands in two groups of 4:

- Stands 1–4 run while Stands 5–8 reset, then they swap.
- Each heat can take four singles or four pairs. Each pair shares one stand.
- Start every day on stands 1–4. The next hand-saw heat uses 5–8, even if
  another event, flight boundary or gender change intervenes.
- Save roster, order and stand changes together. Keep completed stands intact.

### 5.5 Partner Unit Placement

Reciprocal partner declarations determine a saw pair. Resolve incomplete or
invalid partnerships before generation. The flight editor moves the pair as
one unit. Each member's shared gear must be compatible with the destination.

### 5.6 Springboard Slow Heat Flag

Use `ProCompetitor.springboard_slow_heat` for known slow cutters. Group them
toward the end. Gear or left-dummy conflicts can require more than one such
heat. A numerical ability rank alone does not identify a four-minute cut.

---

## 6. Stand Configurations

The [stand configuration](config.py) defines the following field layout.
An event can request a smaller capacity. A two-course event must retain
both positions. A hand-saw heat always uses at most four stands.

| Stand type | Positions | Field use |
|---|---:|---|
| Springboard | 4 | Left-handed pro cutters use dummy 4 |
| Underhand | 5 | Check the annual field plan |
| Standing Block and Cookie Stack | 5 | Both events use the same stands |
| Single Buck, Double Buck, Jack & Jill | 8 | Alternate 1–4 with 5–8 in running order |
| Stock Saw | 2 | Stands 1 and 2 in both divisions |
| Hot Saw | 4 | Stands 1–4 |
| Obstacle Pole | 2 | Poles 1 and 2 |
| Speed Climb | 2 | Poles 2 and 4 |
| Chokerman's Race | 2 | Courses 1 and 2 |
| Partnered Axe finals | 1 | One target for one pair |
| Birling | 1 | Bracket at the pond |

The owner confirmed the Stock Saw positions on 2026-12-17. Single-cutter
heats alternate 1 and 2 within each event and run. A two-cutter heat uses
both positions and leaves the next solo assignment unchanged.

## 7. Algorithm Details

### 7.1 Greedy Heat Ordering

1. Queue heats by event. Work from the start and from the end of the show,
   taking the next eligible heat in that direction. Reverse a backward plan
   before evaluating it.
2. Reserve room for the mandatory climb. When possible, leave seven intervening
   heats between conflicting setups. Compare plans that favor variety with
   plans that favor recovery when athletes have several starts.
3. Try nearby swaps without crossing another heat of the same event. Protect
   the field resets, left-handed dummy availability and event distribution.
4. Compare the complete forward orders. Prioritize shared-field conflicts,
   room for the climb, consecutive starts, spread of left-handed heats and
   consecutive dummy uses. Use the weighted score to break remaining ties.
5. Run up to five ordinary passes. Unresolved problems can trigger another
   round favoring recovery, then longer field buffers up to twice the setup
   gap minus one. Each pass can test multiple orders. Stop the retries when
   the priorities in step 4 are met.
6. Save the regular pro order, integrate finals, relay and college events,
   then calculate the hand-saw block sequence. Audit the saved order.

### 7.2 Heat Scoring Formula

The per-event spacing tiers in section 3.2 drive the score. The builder
rewards a new event in a flight, a Springboard opener or a Hot Saw closer.
It penalizes immediate equipment handovers, exceeding an event's target
count and consecutive different events with the same stand type. The
implementation in `_calculate_heat_score` and `_score_ordering` defines the
weights. A legal candidate may have a negative score. The physical filter
runs separately so a negative score cannot make a blocked setup eligible.

### 7.3 Constants

These constants live in `services/flight_builder.py`. To change them, update the code **and**
this document.

| Constant | Value | Meaning |
|----------|-------|---------|
| `N_OPTIMIZATION_PASSES` | 5 | Ordinary passes before targeted retries |
| `MIN_HEAT_SPACING` | 4 | Default minimum spacing goal |
| `TARGET_HEAT_SPACING` | 5 | Preferred spacing; bonus applied at this level |
| `_STAND_CONFLICT_GAP` | 8 | Minimum position difference, leaving seven intervening heats |
| `EVENT_FLIGHT_CAP_PENALTY` | 2000 | Per-candidate penalty per heat over a flight's per-event cap |
| `EVENT_FLIGHT_CAP_SCORE_PENALTY` | 500 | Per-ordering penalty per heat over cap (multi-pass comparison) |
| `PARTNERED_AXE_SHOW_TEAM_COUNT` | 4 | Number of pairs that advance from prelims to the show |
| Default `heats_per_flight` | 8 | Target heats per flight (passed as argument to `build_pro_flights`) |

---

## 8. Operating limits

- Ability grouping and same-heat gear checks happen during heat generation.
  Building flights alone keeps existing rosters. Run Preflight after edits.
- Athlete rest and field changeover time are planning targets. The judge
  needs to resolve warnings using the actual pace and available crew.
- Friday Night Feature runs separately. Pro events currently use one run.
- A running flight freezes normal roster, order and event setup edits.
  Handle withdrawals through the scratch workflow.
- PostgreSQL uses a tournament row lock for concurrent scheduling. SQLite
  serializes scheduling within a single app process.

## 9. Build Order and Execution Sequence

Use the [show generation service](services/schedule_generation.py) for
the whole transaction.

1. Select events, Friday Night Feature, spillover and flight sizing.
2. Run Preflight. Resolve registration, partner and equipment problems.
3. Generate heats, then size and build the pro flights from the new heats.
   Distribute any confirmed Partnered Axe finalists.
4. Place the drawn relay in the final flight. Integrate the college events
   and preserve Chokerman Run 2 as the closing block.
5. Assign the hand-saw blocks from the actual order. Verify the saved
   assignments, course changes and sequence before committing.

A rebuild replaces pending flight assignments. Active flights and completed
heats have history protections. For the judge's checks before releasing
the schedule, see [Verify a schedule](docs/SCHEDULING_VERIFICATION.md).

## 10. Edge Cases and Special Handling

Without regular pro heats, a confirmed Partnered Axe final can still form
one flight. With neither, there are no pro flights to receive spillover.
Generate both runs of each mandatory day-split event before integration.

A field sharing one item needs a separate heat per entry. A pair counts as
one entry. Leave unresolved conflicts for the judge if there is no compatible
open stand. Equal scores favor the event with the most heats still to run,
then the current pass's event order.
