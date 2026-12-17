"""Chromium, real service worker, persistent canonical queue and HTTP replay."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import shutil
import time

from recovery_drills.lab import ROOT, Client
from recovery_drills.ownership import process_identity, wait_until
from recovery_drills.scenarios import check, stop_app, submit, verify_values

SYNC = """async (remove) => {
  const queue = window.ProAmOfflineQueue;
  const entry = queue.read()[0];
  if (!entry) return {ok:false, code:'missing_entry'};
  try {
    const outcome = await queue.syncEntry(entry, window.ProAmOfflineContext);
    if (remove) await queue.removeVerified(outcome.entry, outcome.data.receipt);
    return {ok:true, replay:outcome.data.receipt_replayed};
  } catch (error) { return {ok:false, code:error.code || error.name}; }
}"""


def _export_pending(page, result, scratch, request_id):
    """Keep the actual queue download inside this drill's private scratch space."""
    path = scratch / 'pending.json'
    with page.expect_download() as download:
        page.locator('#exportBtn').click()
    download.value.save_as(path)
    download.value.delete()
    entries = json.loads(path.read_text())
    check(result, 'Export Queue preserves the original pending submission',
          len(entries) == 1 and entries[0]['request_id'] == request_id
          and entries == page.evaluate('() => window.ProAmOfflineQueue.read()'))
    return path


def _reimport_and_sync(page, lab, result, path, request_id, heat):
    """Verify the operator controls against PostgreSQL, including duplicate suppression."""
    page.locator('#importFile').set_input_files(path)
    status = page.locator('#opsStatus')
    status.filter(has_text='Imported queue file').wait_for()
    check(result, 'Import restores the unedited request',
          page.evaluate('() => window.ProAmOfflineQueue.read()') == json.loads(path.read_text()))
    path.unlink()
    routes = {lab.url + f'/scoring/1/heat/{heat}/enter', lab.url + '/scoring/api/replay'}
    replies = []

    def observe(response):
        if response.request.method == 'POST' and response.url in routes:
            replies.append(response)

    page.on('response', observe)
    try:
        online = page.evaluate('() => navigator.onLine')
        page.locator('#syncAllBtn').click()
        page.locator('#syncAllBtn:enabled').wait_for()
        if online:
            control = 'Sync All'
            status.filter(has_text='Synced 1 queued heat').wait_for()
        else:
            # A private loopback-only network may report offline even after
            # authenticated HTTP has resumed. Do not override navigator.onLine.
            check(result, 'offline Sync All leaves the imported request untouched',
                  not replies and 'Offline.' in status.inner_text()
                  and page.evaluate('() => window.ProAmOfflineQueue.read().map(e => e.request_id)') == [request_id])
            control = 'per-heat Sync'
            page.locator('#queueBody .sync-one').click()
            status.filter(has_text='Heat synced.').wait_for()
    finally:
        page.remove_listener('response', observe)
    result['browser']['reconciliation_control'] = control
    check(result, f'{control} gets a single successful score response',
          len([r for r in replies if r.ok]), 1)
    data = next(r for r in replies if r.ok).json()
    receipt = data.get('receipt', {})
    check(result, f'{control} receives a verified duplicate of the exported score',
          data.get('receipt_replayed') is True and receipt.get('accepted') is True
          and receipt.get('request_id') == request_id)
    check(result, f'{control} removes the accepted entry from this device',
          page.evaluate('() => window.ProAmOfflineQueue.read().length'), 0)
    check(result, 'reimport leaves one committed receipt and one saved-heat audit', lab.query(
        "SELECT (SELECT count(*) FROM score_submission_receipts WHERE request_id=%s) AS receipts, "
        "(SELECT count(*) FROM audit_logs WHERE action='heat_results_saved' "
        "AND entity_type='heat' AND entity_id=%s) AS audits", (request_id, heat)),
        [{'receipts': 1, 'audits': 1}])


def run_browser(lab, result):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise FileNotFoundError('Playwright is required for the browser drill.') from error
    executable = shutil.which('chromium', path=lab.env['PATH'])
    if not executable:
        raise FileNotFoundError('A local Chromium executable is required; runtime downloads are prohibited.')
    scratch = lab.owner.scratch()
    browser_env = dict(lab.env, TMPDIR=str(scratch),
                       XDG_CONFIG_HOME=str(scratch / 'config'),
                       XDG_CACHE_HOME=str(scratch / 'cache'),
                       XDG_RUNTIME_DIR=str(scratch / 'runtime'),
                       PULSE_SERVER='unix:' + str(scratch / 'disabled-pulse'),
                       DBUS_SESSION_BUS_ADDRESS='unix:path=' + str(scratch / 'disabled-dbus'))
    (scratch / 'runtime').mkdir(mode=0o700)
    with sync_playwright() as playwright:
        def launch(*, offline):
            browser = playwright.chromium.launch_persistent_context(
                str(scratch / 'profile'), executable_path=executable,
                headless=True, env=browser_env, viewport={'width': 1280, 'height': 900},
                offline=offline, service_workers='allow',
                args=['--disable-background-networking', '--disable-component-update', '--no-first-run'])
            lab.owner.reconcile_intents()
            browser.set_default_timeout(10000)
            return browser

        context = launch(offline=False)
        try:
            page = context.new_page()
            def wait(expression, timeout=10):
                return wait_until(lambda: page.evaluate('() => (' + expression + ')'),
                                  timeout, 'browser observation')
            def login(user):
                page.goto(lab.url + '/auth/login')
                page.locator('[name="username"]').fill(user)
                page.locator('[name="password"]').fill('synthetic-lab-password')
                page.locator('button[type="submit"]').click()
                page.wait_for_url(lambda url: '/auth/login' not in url)
            def prepare():
                page.goto(lab.url + '/scoring/1/offline-ops')
                wait('navigator.serviceWorker.controller !== null')
                page.locator('#prepareOfflineBtn').click()
                wait("document.querySelector('#preparedStatus').textContent === 'Ready'", timeout=25)
                detail = page.locator('#preparedDetail').inner_text().split()
                check(result, 'real service worker verifies every package item',
                      len(detail) == 6 and detail[1] == 'of' and detail[3:] == ['package', 'items', 'verified']
                      and int(detail[0]) == int(detail[2]) > len(lab.fixture['heats']))
                return int(detail[0])

            login('judge')
            items = prepare()
            result['browser'] = {'version': context.browser.version if context.browser else 'persistent Chromium',
                                  'verified_package_items': items,
                                  'service_worker_sha256': hashlib.sha256((ROOT / 'static/sw.js').read_bytes()).hexdigest()}
            ids, heats = lab.fixture['competitors'], lab.fixture['heats']

            def queue_offline(heat, competitors, values):
                page.goto(lab.url + f'/scoring/1/heat/{heat}/enter')
                wait('window.ProAmOfflineQueue && window.ProAmOfflineContext')
                context.set_offline(True)
                page.reload()
                check(result, 'prepared scoring page reloads under actual offline emulation',
                      page.locator('#savePrimaryBtn').is_visible() and page.evaluate('() => navigator.onLine') is False)
                for competitor, value in zip(competitors, values):
                    page.locator(f'[name="t1_run1_{competitor}"]').fill(str(value - .1))
                    page.locator(f'[name="t2_run1_{competitor}"]').fill(str(value + .1))
                page.locator('#savePrimaryBtn').click()
                wait('window.ProAmOfflineQueue.read().length === 1')
                request_id = page.evaluate('() => window.ProAmOfflineQueue.read()[0].request_id')
                page.reload()
                wait('window.ProAmOfflineQueue')
                check(result, 'canonical browser queue survives cold page reload',
                      page.evaluate('() => window.ProAmOfflineQueue.read()[0].request_id'), request_id)
                return request_id

            request_id = queue_offline(heats[0], ids[:2], (11.1, 12.1))
            check(result, 'offline queue is not yet server acceptance', lab.query(
                'SELECT request_id FROM score_submission_receipts WHERE request_id=%s', (request_id,)), [])

            # A reload still has the old process and possibly a warm page.
            # Reopen the same private profile while the entire origin is down.
            stop_app(lab)
            previous_browser = context.browser
            context.close()
            check(result, 'original Chromium instance disconnected before reopening',
                  previous_browser is not None and not previous_browser.is_connected())
            context = launch(offline=True)
            page = context.new_page()
            for heat in heats:
                response = page.goto(lab.url + f'/scoring/1/heat/{heat}/enter')
                check(result, f'cold offline heat {heat} supplied by the service worker',
                      response is not None and response.ok and response.from_service_worker
                      and page.evaluate('() => !navigator.onLine && !!window.ProAmOfflineQueue')
                      and page.locator('#savePrimaryBtn').is_visible()
                      and page.locator('[name="heat_id"]').input_value() == str(heat))
            result['browser']['cold_offline_heats'] = len(heats)
            check(result, 'the same request survives a browser process restart',
                  page.evaluate('() => window.ProAmOfflineQueue.read().map(e => e.request_id)'), [request_id])
            fallback = page.goto(lab.url + f'/scoring/1/heat/{max(heats) + 1}/enter')
            check(result, 'an uncached heat returns the local fallback without score controls',
                  fallback is not None and fallback.from_service_worker
                  and page.title() == 'Score page unavailable offline'
                  and page.locator('#savePrimaryBtn').count() == 0)
            # Offline Ops is the supported manual reconciliation surface. Move
            # away before reconnecting so the heat page's automatic sync is
            # not raced by a second explicitly submitted request.
            page.goto('about:blank')
            lab.start_app()
            context.set_offline(False)
            context.clear_cookies()
            login('judge')
            page.goto(lab.url + '/scoring/1/offline-ops')
            wait('window.ProAmOfflineQueue && window.ProAmOfflineContext')
            check(result, 'original judge can reconcile the cold-start queue',
                  page.evaluate('() => window.ProAmOfflineQueue.read().map(e => e.request_id)'), [request_id])
            exported = _export_pending(page, result, scratch, request_id)
            lab.arm('score-postcommit', request_id)
            def lose_ack():
                reached = lab.reached()
                check(result, 'browser replay accepted before acknowledgment loss', bool(lab.query(
                    'SELECT request_id FROM score_submission_receipts WHERE request_id=%s', (request_id,))))
                # Chromium may transparently retry a closed connection. Keep
                # the owned origin down until the browser observes the loss,
                # then explicitly restart it; do not race an automatic respawn.
                master = next(item['identity'] for item in reversed(lab.owner.record['processes'])
                              if item['kind'] == 'gunicorn')
                lab.owner.signal(master, __import__('signal').SIGKILL)
                lab.owner.signal(reached['process'], __import__('signal').SIGKILL)
                wait_until(lambda: process_identity(master['pid']) is None
                           and process_identity(reached['process']['pid']) is None,
                           5, 'owned origin termination')
                for name in ('fault.json', 'reached.json', 'release'):
                    (lab.private / name).unlink(missing_ok=True)
                return reached
            started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fault = pool.submit(lose_ack)
                ambiguous = page.evaluate(SYNC, False)
                fault.result(timeout=25)
            check(result, 'lost browser acknowledgment cannot verify synchronization', ambiguous['ok'], False)
            check(result, 'ambiguous browser entry remains inspectable',
                  page.evaluate('() => window.ProAmOfflineQueue.read().length'), 1)
            lab.start_app()
            replay = page.evaluate(SYNC, False)
            check(result, 'browser exact retry recovers durable receipt', replay, {'ok': True, 'replay': True})
            # Invalid/expired transport authority is renewed by the original user.
            page.evaluate("""async () => {
                const entry = window.ProAmOfflineQueue.read()[0];
                entry.payload.csrf_token='expired-synthetic-csrf';
                entry.payload.replay_token='0.invalid';
                await window.ProAmOfflineQueue.upsert(entry);
            }""")
            renewed = page.evaluate(SYNC, True)
            check(result, 'expired CSRF and replay authority renew without a duplicate score', renewed,
                  {'ok': True, 'replay': True})
            check(result, 'queue clears only after verified receipt',
                  page.evaluate('() => window.ProAmOfflineQueue.read().length'), 0)
            _reimport_and_sync(page, lab, result, exported, request_id, heats[0])
            verify_values(lab, result, [11.1, 12.1, None, None])
            # A second offline entry conflicts with a newer legitimate server save.
            prepare()
            queued = queue_offline(heats[1], ids[2:], (13.1, 14.1))
            client = Client(lab)
            client.login()
            submit(lab, result, client, heats[1], ids[2:], (20.1, 21.1))
            page.goto('about:blank')
            context.set_offline(False)
            page.goto(lab.url + '/scoring/1/offline-ops')
            wait('window.ProAmOfflineQueue && window.ProAmOfflineContext')
            conflict = page.evaluate(SYNC, True)
            check(result, 'newer server score rejects stale browser payload', conflict.get('code'), 'scoring_state_changed')
            check(result, 'conflicted entry remains in persistent browser queue',
                  page.evaluate('() => window.ProAmOfflineQueue.read()[0].request_id'), queued)
            # Preserve a digest and the binding fields only. Never pass the
            # first judge's payload or replay credentials to a second account.
            fingerprint = page.evaluate('() => window.ProAmOfflineQueue.read()[0].payload_sha256')
            check(result, 'queued payload has a SHA-256 fingerprint',
                  isinstance(fingerprint, str) and len(fingerprint) == 64)
            binding = page.evaluate("""() => {
                const {issuer_user_id,issuer_role,tournament_id,schedule_fingerprint,queued_at}
                    = window.ProAmOfflineQueue.read()[0];
                return {issuer_user_id,issuer_role,tournament_id,schedule_fingerprint,queued_at};
            }""")
            context.clear_cookies()
            expired = page.evaluate(SYNC, True)
            check(result, 'expired authenticated session cannot drain queued scores', expired.get('code'), 'session_required')
            login('otherjudge')
            page.goto(lab.url + f'/scoring/1/heat/{heats[1]}/enter')
            check(result, 'another judge sees no entries belonging to the issuer',
                  page.evaluate('() => window.ProAmOfflineQueue.read().length'), 0)
            wrong = page.evaluate("""async (binding) => {
                try {
                    await window.ProAmOfflineQueue.syncEntry(binding, window.ProAmOfflineContext);
                    return 'accepted';
                } catch(error) { return error.code || error.name; }
            }""", binding)
            check(result, 'wrong logged-in browser user cannot replay', wrong, 'issuer_mismatch')
            context.clear_cookies()
            login('judge')
            page.goto(lab.url + '/scoring/1/offline-ops')
            wait('window.ProAmOfflineQueue && window.ProAmOfflineContext')
            check(result, 'original judge recovers the same pending request and payload',
                  page.evaluate("""() => {
                      const q = window.ProAmOfflineQueue;
                      return Promise.all(q.read().map(async e => [
                          e.request_id, await q.payloadFingerprint(e.payload, e.tournament_id, e.heat_id)
                      ]));
                  }"""),
                  [[queued, fingerprint]])
            stale = page.evaluate("""async () => {
                try {
                    const entry=window.ProAmOfflineQueue.read()[0];
                    await window.ProAmOfflineQueue.syncEntry(entry, {...window.ProAmOfflineContext,
                        schedule_fingerprint:'stale-synthetic-package'});
                    return 'accepted';
                } catch(error) { return error.code; }
            }""")
            check(result, 'stale schedule package cannot be automatically replayed', stale, 'stale_manifest')
            verify_values(lab, result, [11.1, 12.1, 20.1, 21.1])
            check(result, 'only two legitimate score requests were accepted',
                  lab.query('SELECT count(*) AS count FROM score_submission_receipts')[0]['count'], 2)
            page.screenshot(path=str(lab.owner.path / 'synthetic-queue-reconciliation.png'))
            result['fault'] = {'point': 'browser replay postcommit', 'mechanism': 'SIGKILL owned origin master and worker',
                                'reached': True, 'observed': True}
            result['timings_seconds']['ambiguous_replay_to_verified_reconciliation'] = time.monotonic() - started
            result['limitations'].append('Local Chromium restart with the origin stopped and offline emulation. '
                                          'No physical phone, radio, OS reboot, iOS background '
                                          'or cross-browser qualification. Conflicted queue is inspected, then '
                                          'its synthetic profile is removed during cleanup.')
        finally:
            context.close()
