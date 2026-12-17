# Missoula Pro Am Manager — V2.14.20

A web-based tournament management system for the Missoula Pro Am timbersports competition.

V2.14.20 groups ranked competitors by ability, separates users of shared
equipment and assigns college and pro Stock Saw to stands **1 and 2**.
Use [Preflight and the judge checklist](docs/SCHEDULING_VERIFICATION.md)
to review pending schedules. This update preserves saved tournaments and
completed results. See [Security controls and rollout](docs/SECURITY_CONTROLS.md)
before preparing offline devices.

## Rehearse a show

The judge needs to know **who competes together**, **where each person
stands** and **when they return to the field**. Start with the
[judge's checklist](docs/SCHEDULING_VERIFICATION.md). It walks through
ranked heats, shared saws, course changes and a check against the printed cards.

The [heat generator](services/heat_generator.py) keeps compatible ability
groups and partner pairs together. The [flight builder](services/flight_builder.py)
compares Saturday running orders for field resets and athlete rest. See the
[rehearsal results](docs/SCHEDULING_VERIFICATION.md#what-the-rehearsals-checked)
and [executable examples](tests/test_owner_scheduling.py) before making changes.

## Quick Start

The application and its CI jobs use Python 3.11.18. Create a fresh virtual
environment when upgrading from 3.10. See the [runtime change](docs/SECURITY_CONTROLS.md#application-runtime) for the dependency and deployment checks.
Run these commands from the repository directory in an activated virtual
environment. See [local development](#local-development)
for developer tooling and [DEVELOPMENT.md](DEVELOPMENT.md) for configuration.

```bash
# Install dependencies
python -m pip install -r requirements.txt

# Initialize or migrate your local database
python -m flask --app app db upgrade

# Run the application
python app.py
```

Then open your browser to `http://localhost:5000`

If your terminal is opened one folder above the repo, run:

```bash
python Missoula-Pro-Am-Manager/app.py
```

---

## User Guide

Welcome! This guide will help you use the Missoula Pro Am Tournament Manager software to run your competition smoothly.

---

## Table of Contents

1. [Getting Started](#getting-started)
2. [Creating a Tournament](#creating-a-tournament)
3. [Friday: College Competition](#friday-college-competition)
4. [Saturday: Pro Competition](#saturday-pro-competition)
5. [Entering Scores](#entering-scores)
6. [STRATHMARK Shadow Recommendations](#strathmark-shadow-recommendations)
7. [Viewing Results & Reports](#viewing-results--reports)
8. [Special Events](#special-events)
9. [Troubleshooting](#troubleshooting)

---

## Getting Started

### Starting the Program

1. Open a Command Prompt or Terminal window
2. Navigate to the `Missoula-Pro-Am-Manager` folder
3. Type: `python app.py` and press Enter
4. Open your web browser (Chrome, Firefox, or Edge recommended)
5. Go to: `http://localhost:5000`

You should see the role entry page. Choose Judge/Admin to open the management
workflow; an authenticated judge or admin goes directly to the dashboard.

If you keep your terminal one folder above the repo, use `python Missoula-Pro-Am-Manager/app.py` instead.

### Main Dashboard

The dashboard shows:
- **Active Tournament** - If you have one in progress, you'll see a quick link to it
- **All Tournaments** - List of past and current tournaments
- **New Tournament** button - Create a new tournament

---

## Creating a Tournament

1. Click **"New Tournament"** on the dashboard
2. Enter the tournament name (default: "Missoula Pro Am")
3. Enter the year (e.g., 2026)
4. Click **"Create Tournament"**

You'll be taken to the tournament detail page where you can:
- Set up college teams
- Register pro competitors
- Configure events

---

## Friday: College Competition

### Step 1: Import Teams

College teams submit Excel entry forms. To import them:

1. From the tournament page, click **"Import Teams"** under College Competition
2. Click **"Choose File"** and select the Excel file (.xlsx or .xls)
3. Click **"Upload"**
4. The system will import the team and all competitors

Repeat for each team's entry form.

**What gets imported:**
- Team name and school
- All competitor names and genders
- Events each person is entered in
- Partner assignments for partnered events

### Step 2: Configure Events

1. Click **"Configure Events"** from Quick Actions
2. Choose which events to run
3. For OPEN events, decide if they should be treated as CLOSED
4. Click **"Save Configuration"**

**OPEN vs CLOSED Events:**
- **OPEN Events**: Anyone can compete, even against other teams
- **CLOSED Events**: Each athlete can only enter up to 6 closed events

### Step 3: Generate Heats

For each event:

1. Go to **"View All Events"**
2. Click on an event name
3. Click **"Generate Heats"**

Check the entrants, stand capacity, loan records and partner assignments.
A saw pair shares one stand. Separate pairs borrowing the same saw need
different heats. Stock Saw uses stands **1 and 2** in both divisions.

### Step 4: Run the Competition

1. Go to the **College Dashboard**
2. Select an event
3. View the heat list to know who competes when
4. After each heat finishes, enter the results (see [Entering Scores](#entering-scores))

### Step 5: View Standings

The College Dashboard shows:
- **Bull of the Woods** - Top male competitors by points
- **Belle of the Woods** - Top female competitors by points
- **Team Standings** - Teams ranked by total points

---

## Saturday: Pro Competition

### Step 1: Register Competitors

1. From the tournament page, click **"Register Competitors"** under Pro Competition
2. Click **"Add New Competitor"**
3. Fill in:
   - Name, gender, contact info
   - Shirt size
   - ALA membership status
   - Pro-Am Relay lottery opt-in
   - Left-handed (for springboard)
4. Click **"Save"**

Repeat for each pro competitor.

### Step 2: Enter Event Sign-Ups

For each competitor:

1. Click on their name in the competitor list
2. Check the events they want to enter
3. Enter their partner info for partnered events
4. Note any gear sharing (who they share equipment with)
5. Click **"Save"**

### Step 3: Configure Payouts

For each pro event:

1. Go to the event from the Events list
2. Click **"Configure Payouts"**
3. Enter the payout amount for each place (1st, 2nd, 3rd, etc.)
4. Click **"Save"**

### Step 4: Generate Heats

Check the rankings by discipline, slow Springboard flags and left-handed
cutters. Resolve missing loan details in **Gear Sharing Manager** and check
**Preflight**. Generate the full schedule to calculate heat rosters, flights
and saw stands together.

### Step 5: Build Flights

Use **Build Flights** on the Pro Dashboard to reorder existing heats.
The default target is eight regular pro heats per flight. College heats
and special events change the final counts.

Inspect the saved Saturday order in **Preflight**. A competitor may need a
longer break, especially before Springboard or hand sawing. Check the field
crew's reset time, then compare Heat Sheets and Day Schedule before printing.

### Step 6: Run the Show

1. Go to the **Pro Dashboard**
2. View flights in order
3. Run each heat within the flight
4. Enter results as heats complete

---

## Entering Scores

### For Regular Events

1. Click on the event
2. Click on the heat you want to score
3. Click **"Enter Results"**
4. For each competitor:
   - Enter their time, score, distance, or hits
   - Mark as "DNF" or "Scratched" if applicable
5. Click **"Save Results"**

### For Two-Run Events (Speed Climb, Chokerman's Race)

These events give each competitor two runs:

1. Enter Run 1 results for all competitors
2. Enter Run 2 results for all competitors
3. The system automatically uses their **best run** as their final result

### For Birling (Bracket Events)

1. Go to the Birling event
2. The bracket shows matchups
3. Click on a matchup to enter the winner
4. Winners advance through the bracket

### Finalizing Results

After all heats are complete:

1. Go to the event
2. Click **"Finalize Results"**
3. The system will:
   - Calculate final positions
   - Award points (college) or payouts (pro)
   - Update standings

---

## STRATHMARK Shadow Recommendations

An event explicitly configured with **Shadow** handicap authority has a separate
judge/admin workflow under **Scheduling → Event → Shadow marks**. It prepares an
exact field, looks up or calculates one STRATHMARK V2 receipt, requires review
of the entire recommendation sheet, and produces a checksummed non-importable
export.

Shadow recommendations never populate official mark fields and never change
championship results. Official scoring remains in the normal scoring pages.
After results are final, the app separately records append-only outcome evidence
and eligible numeric settlement/void revisions for model monitoring.

See [Handicap Marks and STRATHMARK Shadow Recommendations](docs/MARK_ASSIGNMENT_WORKFLOW.md)
for the operator procedure and [STRATHMARK Shadow Operations](docs/STRATHMARK_SHADOW_OPERATIONS.md)
for release and recovery gates.

---

## Viewing Results & Reports

### College Standings

1. Go to **College Dashboard**
2. Click **"View Full Standings"**
3. See Bull/Belle of the Woods and Team Standings
4. Click **"Print Version"** for a clean printable page

### Event Results

1. Go to **"View All Results"**
2. Click on any event to see detailed results
3. Click **"Print"** for a printable version

### Pro Payout Summary

1. Go to **Pro Dashboard**
2. Click **"Payout Summary"**
3. See each competitor's total earnings
4. Click **"Print"** for check-writing

### Exporting to Excel

From the tournament page:
1. Click **"Export Results"**
2. An Excel file will download with all results

---

## Special Events

### Pro-Am Relay

The Pro-Am Relay pairs professional athletes with college competitors:

1. Go to the **Pro-Am Relay** section
2. Click **"Run Lottery"**
3. The system randomly pairs:
   - Pro men with college women
   - Pro women with college men
4. View and print team assignments

### Virtual Woodboss

The Virtual Woodboss (accessible to judges and admins from any tournament page) calculates how many chopping blocks and how much saw log material to prepare for block prep day:

1. Go to the tournament page and click **Virtual Woodboss**
2. Click **Configure Wood Specs** — enter species and diameter for each event group
3. For relay events, enter team count after the lottery
4. Click **View Wood Count Report** — see counts by event and by species; use the share link to give the block prep crew read-only access
5. Click **Block Lottery View** — printable list of competitor names grouped by block type for drawing numbers
6. Click **History** to compare wood needs across past tournaments

**Formulas used:**
- Crosscut (Single Buck, Double Buck, Jack & Jill): 2" per cut; Double Buck / Jack & Jill are partnered — 1 cut per pair
- Stock Saw: 5" per cut
- Hot Saw: 6.5" per cut
- Obstacle Pole: 2" per competitor + 5" per every 10 competitors (timber lags)
- Cookie Stack: 1 log per 3 competitors (no linear footage)
- Pro-Am Relay double buck: manually entered team count × 2" per cut

### Partnered Axe Throw

This event has preliminary rounds, then finals:

1. **Prelims**: All teams throw, scores recorded
2. **Top 4 Advance**: System identifies top 4 teams
3. **Finals**: Top 4 throw again (one per flight)
4. Final rankings determined

---

## Troubleshooting

### The program won't start

**Problem:** You see an error when running `python app.py`

**Solutions:**
1. Make sure Python is installed: Open Command Prompt, type `python --version`
2. Make sure you're in the right folder: Use `cd` to navigate to the program folder
3. Install requirements: Run `pip install -r requirements.txt`
4. If your terminal is one folder above the repo, start it with `python Missoula-Pro-Am-Manager/app.py`

### Excel file won't import

**Problem:** Error when uploading college entry form

**Solutions:**
1. Make sure the file is .xlsx or .xls format
2. Make sure the file isn't open in Excel (close it first)
3. Check that the file has the expected columns (Name, Gender, School, etc.)
4. Try saving the Excel file as a new file and uploading the new one

### Scores aren't saving

**Problem:** You enter scores but they disappear

**Solutions:**
1. Make sure you click **"Save"** after entering scores
2. Check that you entered valid numbers (no letters or special characters)
3. Refresh the page and try again

### Standings don't look right

**Problem:** Points or standings seem incorrect

**Solutions:**
1. Make sure all heats for the event are marked complete
2. Click **"Finalize Results"** on the event
3. If a result was entered wrong, edit it and re-finalize

### Can't access the program

**Problem:** Browser shows "can't connect" or "page not found"

**Solutions:**
1. Make sure the program is running (you should see messages in the Command Prompt)
2. Make sure you're going to `http://localhost:5000` (not https)
3. Try a different browser
4. Restart the program (Ctrl+C in Command Prompt, then `python app.py` again)
5. If you launched it from the parent folder, use `python Missoula-Pro-Am-Manager/app.py`

### Competitor is in wrong heat

**Problem:** Someone was assigned to the wrong heat

**Solutions:**
1. Go to the event's heat list
2. Click on the heat
3. Click **"Edit Heat"**
4. Move the competitor to the correct heat
5. Save changes

### Need to scratch a competitor

**Problem:** Someone can't compete anymore

**Solutions:**
1. Find the competitor in the registration list
2. Click on their name
3. Click **"Scratch Competitor"**
4. They'll be marked as scratched and won't appear in future heats

### Data looks corrupted

**Problem:** Strange data or the program behaves oddly

**Solutions:**
1. Close the program (Ctrl+C)
2. Make a backup copy of `proam.db` (this is your database)
3. Restart the program
4. If problems persist, you may need to restore from a backup or start fresh

### Making a backup

Before each competition day, back up your data:

1. Close the program
2. Find the file called `instance/proam.db` in the program folder
3. Copy it somewhere safe (USB drive, cloud storage, etc.)
4. Restart the program

---

## Quick Reference

### College Competition Workflow

1. Import team Excel files
2. Configure events (OPEN/CLOSED)
3. Generate heats for each event
4. Enter scores as heats complete
5. Finalize events to calculate positions
6. View/print standings

### Pro Competition Workflow

1. Register all competitors
2. Enter event sign-ups and partners
3. Configure payouts for each event
4. Generate heats
5. Build flights
6. Run show by flight order
7. Enter scores
8. View/print payout summary

### Keyboard Shortcuts

- **Tab**: Move to next field when entering scores
- **Enter**: Submit/save forms
- **Ctrl+P**: Print current page

---

## Getting Help

If you run into problems not covered here:

1. Check that the program is running (messages appear in Command Prompt)
2. Try refreshing your browser
3. Restart the program if needed
4. Contact the system administrator

---

## In-App User Guide

A comprehensive user guide is available inside the app at `/portal/guide`. It covers all six roles (Judge/Admin, Scorer, Registrar, Spectator, Pro Competitor, School Captain) with step-by-step instructions. First-time visitors to the spectator portal, pro competitor portal, and school captain portal will also see a brief onboarding walkthrough automatically.

## For Developers

See [DEVELOPMENT.md](DEVELOPMENT.md) for technical documentation including:
- Architecture and project structure
- Data models
- API routes
- Configuration reference
- Changelog and future development considerations

See [CLAUDE.md](CLAUDE.md) for the in-repo project context: domain knowledge,
data model summary, current state, known gaps, and development rules.

### Local development

```bash
# Production deps (Railway also reads requirements.txt)
pip install -r requirements.txt

# Dev tooling — pytest, ruff, coverage
pip install -e ".[dev]"

# Initialize the local SQLite DB
flask db upgrade

# Start the dev server (http://localhost:5000)
python app.py
```

### Initial administrator and portal access

After initializing a new database, provision the first administrator from the
trusted server console with `flask auth create-admin`. The command prompts for
the password without echoing it and refuses to run once any user exists.
The public `/auth/bootstrap` endpoint cannot create accounts.

In **Manage Users**, choose a tournament and open **Provision competitor or
school PIN**. Verify the person's identity, select the exact profile, then hand
them the generated PIN in person. Competitors and school captains cannot claim
an unconfigured profile by name alone. Replacing a PIN revokes prior portal
sessions; existing configured PINs remain usable.

See [Security controls and rollout](docs/SECURITY_CONTROLS.md) for operational
limits and the Security Cloud finding dispositions.

### Tests

```bash
pytest                       # full suite
pytest -m smoke              # quick sanity checks
pytest tests/test_scoring.py # one file
```

`pytest.ini` defines the markers (`smoke`, `integration`, `slow`). The test
factory uses disposable file-backed SQLite or isolated PostgreSQL clones.
See [Synthetic recovery drills](docs/RECOVERY_DRILLS.md) for the owned-process
crash, backup restoration and offline replay reproduction route.

### Linting

```bash
ruff check .          # lint
ruff check . --fix    # lint + apply safe autofixes
```

Ruff config lives in [pyproject.toml](pyproject.toml). The ignore list
intentionally excludes several pre-existing violation classes
(F401/F811/F841/E702/E722/E711/E741) so the lint gate is meaningful but
achievable. Tighten the list incrementally after the live deploy.

### CI / CD

GitHub Actions defines the following jobs for pushes and PRs to `main` (see
[.github/workflows/ci.yml](.github/workflows/ci.yml)):

1. **lint** — compiles `app.py`, routes, services and models, then runs `ruff check .`
2. **test** — the isolated SQLite fast lane; migration integrity runs separately
3. **postgres-smoke** — spins up PostgreSQL 15, applies migrations via
   `flask db upgrade`, runs `tests/test_postgres_runtime_smoke.py`
4. **migration-safety** — runs migration integrity and PostgreSQL migration
   safety checks that guard release-time schema failures
5. **unit-postgres** — exercises the unit suite and concurrent shadow delivery
   against disposable PostgreSQL
6. **tournament-audit** — reads tournament workflow state without applying repairs
7. **pip-audit** — checks installed third-party dependencies for known advisories
8. **recovery-core** — restores a synthetic PostgreSQL 16 backup and executes
   both score-commit crash windows with owned processes and sanitized evidence

Production deploy is handled by Railway, which auto-deploys from `main`
on push. There is no GitHub Actions deploy step. The Railway release
command is `flask db upgrade` via Railway `preDeployCommand`
(configured in `railway.toml`).

Operational docs:

- [Verify heats, stand assignments and Saturday flights](docs/SCHEDULING_VERIFICATION.md)
- [Release Checklist](docs/RELEASE_CHECKLIST.md)
- [Rollback SOP](docs/ROLLBACK_SOP.md)
- [GitHub Required Settings](docs/GITHUB_REQUIRED_SETTINGS.md)

---

*Application version [2.14.20](pyproject.toml) · December 17, 2026*
