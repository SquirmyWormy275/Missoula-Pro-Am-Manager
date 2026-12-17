# Verify a schedule before releasing heat sheets

A **heat** says who competes together and where they stand. A **flight**
sets the running order for a group of Saturday heats. Check both after a
change. A legal heat can still give someone back-to-back starts.

Start with a separate rehearsal tournament. Use the planned event list,
equipment, partner declarations, ranks and field limits. Keep a copy of
the prior schedule and the signed results.

## 1. Set up the entries

- Keep college events in batches on Friday. Confirm the list-only events,
  Friday Night Feature and any college events selected for Saturday.
  Check the limit of six closed events per athlete. An event switched
  from open to closed counts even if the crew uses a signup list.
- Verify the pro rankings for each discipline. Rank 1 is fastest. Enter
  known slow Springboard cutters and left-handed pro cutters explicitly.
  The scheduler does not infer cut times or handedness.
- Verify both members of each competition pair and the event they entered.
  Use the better-ranked partner to check the pair's place in a ranked field.

## 2. Reconcile equipment

Open **Preflight** and follow **Open Gear Sharing Manager**. Work through
the declarations before generating the show.

| What you see | What to do |
|---|---|
| Two pairs entered Double Buck with one physical saw | Create one gear group and select all four people. Each pair cuts together. The pairs need separate heats. |
| One school brings two saws | Use **Create College Gear Group** once for each saw. Name the items separately and select their actual users. |
| Two athletes have similar or identical names | Select the intended people by ID in **Create Gear Group**. Verify their names and event before saving. |
| A pro checked the sharing box without giving details | Ask the athlete. Record the lender with **Add / Update Gear Entry**, or group everyone using the item. Use **Confirm no additional loan** only after the athlete confirms the correction. |
| A form says USING | Check the team. **Apply Confirmed Partners** only fills eligible vacancies from matching partner confirmations. **Complete All Pairs** mirrors equipment loans where possible. These actions serve different purposes. |
| A lender scratches | Confirm that the item is still available. Recheck the remaining borrowers even if the lender is absent. |
| Two users of one item appear in a saved heat | Check both divisions in the manager and on the printout. **Sync Heat Conflicts** can try to move whole pro entries. Review unresolved conflicts and rebuild affected pending college heats. |

Check all relevant events. A hand saw declared under Double Buck can also
matter in Single Buck. The chopping events share an equipment family too.
Correcting one name with **Quick Edit** keeps the other borrowers on the
record. Check the refreshed conflict list after the edit.

Resolve input blockers and generate the whole show. Rebuilding flights alone
keeps the existing heat rosters.

## 3. Spot-check the heats

| Field check | Expected result |
|---|---|
| Twelve ranked Springboard cutters with four available stands and no conflicts | Heats contain ranks 1–4, 5–8 and 9–12. Four compatible slow cutters can finish in one heat. |
| Two left-handed pro cutters | Separate heats, each using dummy 4. Check changeover in the same flight or across adjacent slots at a break. |
| One owner and two borrowers racing with the same item | Three different heats. Two partners cutting together count as one entry. |
| College and pro Stock Saw | A pair of competitors uses stands **1 and 2**. Solo heats alternate 1, 2, 1 within an event and run. Full heats leave the solo rotation unchanged. |
| Single Buck, Double Buck and Jack & Jill | Four entries at most. Each pair shares a stand. Alternate 1–4 and 5–8 across events, genders and flight breaks. Start each day on 1–4. |
| Hot Saw | Stands 1–4. Allow setup time around hand saws and Stock Saw. |
| College Obstacle Pole, Speed Climb and Chokerman | Each entrant runs twice and switches courses, including a solo entrant. Verify poles 1 and 2 for Obstacle Pole and poles 2 and 4 for Speed Climb. Pro Obstacle Pole runs once. |
| College Underhand Hard Hit and Standing Block Hard Hit | Nine cuts beat fourteen. Elapsed time breaks a tie for the same number of cuts. |

## 4. Walk the running order

1. Check each event's heat sequence across every flight boundary. Count
   each athlete once per required run. Confirm any Partnered Axe qualifiers
   remain in order. Review the final flight size after adding college heats.
2. Verify Run 1 of Speed Climb and Chokerman on Friday and Run 2 on Saturday.
   Check the selected additional college events. A drawn relay goes in the
   last flight before the closing Chokerman block.
3. Review **Preflight** and the flight audit. A stand error, broken pair,
   equipment conflict or reversed Saturday sequence needs correction.
   Open **Show athletes and heats** for the two rest warnings. Check
   adjacent starts first, then the remaining short gaps. Each row shows
   both flights, slots, events and heat numbers.
4. Check the crew's setup time for the shared saw field, Standing Block
   and Cookie Stack, and the two events using Pole 2. The planning target
   is eight positions apart, or seven intervening heats. The builder
   treats the hand-saw setup as active while the other block resets.
5. Compare **Heat Sheets** with the **Day Schedule** after every reorder,
   gear change, scratch or undo. Check a partner's whole stand and the
   start of the next block. Resolve warnings on screen before printing.
   Replace old copies after a change.

The flight audit flags position gaps below six before Springboard, five
before hand sawing and four before other events. These are planning targets
in heats. A judge needs to check actual recovery and setup time with the
field crew. Woodboss estimates inventory. Track dummy replacement on site.

## Existing tournaments

The owner confirmed stands **1 and 2** for both Stock Saw divisions on
December 17, 2026. The earlier ruling used 7 and 8. The updated configuration
does not migrate existing rows. Preserve completed results and their original
stands. Rebuild pending, unscored schedules in a rehearsal copy first.
For old unscored Hard Hit events, verify the scoring order during event setup
before scoring. Existing recorded results retain their prior scoring convention.

Older imports may have discarded a checked sharing box with no details or
copied a one-sided USING declaration onto the other athlete's record.
Compare those entries with the original forms and verify them with the
athletes before using automatic partner repair. The software cannot recover
an answer the previous import never saved.

A season still needs its [event and relay decisions](2027_OWNER_DECISION_PACKET.md)
and [race-day checks](2027_RACE_DAY_CERTIFICATION.md). A rehearsal should
include actual field capacity, confirmed entry data, a last-minute change,
two judges and a comparison with the printed cards.

## What the rehearsals checked

The December 17, 2026 comparison used the same 70 synthetic rosters on
revision `232ba4a` and the revised scheduler. Both placed 31,862 athlete
appearances. The revised schedule used four additional heats to separate
equipment users. Each show counts once in the table.

| Incidents in 70 shows | Earlier revision | Revised scheduler |
|---|---:|---:|
| Stock Saw heats outside stands 1 and 2 | 1,816 | 0 |
| Shared items assigned to competing entries in one heat | 4 | 0 |
| Reversals of run or heat order | 167 | 0 |
| Saturday field changes below the eight-position target | 3,626 | 0 |
| Athlete starts below the recovery target | 4,746 | 2,415 |
| Starts in consecutive heats, included in the row above | 1,302 | 0 |

An expanded rehearsal of **320 shows**, including the original 70, covered
52,077 heats. Each show was built twice on SQLite and twice on PostgreSQL.
Saved assignments and running orders matched across builds and engines.
All 8,768 Stock Saw heats used stands 1 and 2. No consecutive starts or
short field changes were observed. The audit flagged 10,334 shorter recovery
gaps. These counts describe simulated fields. An actual roster can have
fewer ways to separate events, and heat positions do not measure minutes.

## Reproduce the field checks

From a clean checkout with the [test dependencies](../README.md) and a
disposable test environment, run the focused examples first.

~~~bash
python -m pytest tests/test_owner_scheduling.py tests/test_equipment_workflow.py -q
python -m pytest tests/test_operator_workflow_rehearsal.py -q
python scripts/qa_solo_heat_placement.py
python -m pytest tests -q
~~~

The cases in [test_owner_scheduling.py](../tests/test_owner_scheduling.py)
use synthetic names and exercise judge requests, saved assignments, failed
updates and rendered cards. The [gear workflow](../tests/test_equipment_workflow.py)
checks borrower edits, cleanup and partner confirmations. The
[operator rehearsal](../tests/test_operator_workflow_rehearsal.py) exercises
authenticated spreadsheet review and form submissions. These permanent
cases cover individual rules. The aggregate counts above came from a
separate multi-roster rehearsal. For the PostgreSQL test environment see the
[database test helpers](../tests/db_test_utils.py) and
[continuous integration workflow](../.github/workflows/ci.yml).

### Rule references

- [Alex's event requirements](Alex%27s%20Docs/ProAM%20requirements) describe
  the reason for ability groups, flights and shared fields.
- [Gear sharing](Alex%27s%20Docs/GEAR_SHARING_DOMAIN.md) explains equipment
  loans and competing partners. [Relay rules](Alex%27s%20Docs/ProAmRelay.md)
  describe the separate competition.
- [Domain contract](DOMAIN_CONTRACT.md) and [flight logic](../FlightLogic.md)
  describe the supported workflow and scheduling preferences.
- The [heat and flight audit](HEAT_FLIGHT_AUDIT.md),
  [gear audit](GEAR_SHARING_AUDIT.md) and [saw stand study](recon/SAW_STAND_ALTERNATION_RECON.md)
  describe earlier versions. Check the version before relying on an example.
