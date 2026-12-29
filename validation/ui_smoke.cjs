/*
 * Drives the real interface against a running server.
 *
 * This exists for one reported bug that could not be reproduced by hand:
 * "could not switch between the ligands". Selecting a compound is React
 * state, so the label can change while the thing the user came to see --
 * the 2D contact diagram for that compound -- does not. Checking the
 * label alone would pass against a broken app.
 *
 * The assertions are: the diagram endpoint is requested once per ligand
 * carrying that ligand's name, each request returns 200, and the two
 * drawings differ. The last matters most: a cached or stale response
 * satisfies the first two and still shows the wrong molecule.
 *
 * Ligand names come from the API rather than from the table, because the
 * table's column order is presentation and has already caused one wrong
 * test here -- the first column is the rank, not the name.
 *
 * Usage: node validation/ui_smoke.cjs <base-url> <run-id>
 */

const { chromium } = require('playwright');

const BASE = process.argv[2] || 'http://127.0.0.1:8765';
const RUN = process.argv[3];

const problems = [];
const fail = (message) => problems.push(message);

(async () => {
  // What the run actually contains, before any UI is involved.
  const response = await fetch(`${BASE}/api/runs/${encodeURIComponent(RUN)}/results`);
  if (!response.ok) throw new Error(`results endpoint returned ${response.status}`);
  const results = await response.json();
  const ligands = [...new Set((results.rows || []).map((r) => r.ligand))];
  console.log(`run ${RUN} holds ${ligands.length} ligand(s): ${ligands.join(', ')}`);
  if (ligands.length < 2) throw new Error('need two ligands to test switching');

  const browser = await chromium.launch();
  const page = await (await browser.newContext({
    viewport: { width: 1600, height: 1000 },
  })).newPage();

  const scriptErrors = [];
  const badResponses = [];
  const diagramCalls = [];

  // Only genuine script faults. A failed fetch also logs a console error
  // with no URL in its text, so HTTP problems are judged from the
  // response listener below, which knows what was requested.
  page.on('pageerror', (e) => scriptErrors.push(e.message));
  page.on('console', (m) => {
    const text = m.text();
    if (m.type() === 'error' && !/Failed to load resource/i.test(text)) {
      scriptErrors.push(text);
    }
  });
  page.on('response', (r) => {
    const url = r.url();
    // ADMET is an optional analysis: a run without one answers 404, and
    // that is a correct answer rather than a fault.
    const optional = r.status() === 404 && /\/admet\b/.test(url);
    if (r.status() >= 400 && !optional) {
      badResponses.push(`${r.status()} ${url.replace(BASE, '')}`);
    }
    if (url.includes('/diagram')) diagramCalls.push({ status: r.status(), url });
  });

  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForTimeout(1500);

  await page.getByRole('button', { name: /Open a run/ }).first().click();
  await page.waitForTimeout(800);
  // Anchored, and the id escaped. An unanchored /run/ also matches the
  // picker's own "Open a run" button, so a run called "run" re-clicked
  // the toggle, closed the menu, and left the Results tab disabled --
  // which then failed thirty seconds later pointing at the wrong thing.
  const escaped = RUN.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const runButton = page
    .getByRole('button', { name: new RegExp('^' + escaped + '\\b') })
    .first();
  if ((await runButton.count()) === 0) throw new Error(`run ${RUN} not in the picker`);
  await runButton.click();
  await page.waitForTimeout(2500);

  // "Compounds" in the sidebar: the page the ranked table, the poses,
  // the diagram and the properties all now live on. It was called
  // Results when properties and the receptor check were pages of their
  // own, and this check went on waiting thirty seconds for that name.
  await page.getByRole('button', { name: /^Compounds/ }).first().click();
  await page.waitForTimeout(3500);

  // Opening the 2D tab is what causes a diagram to be requested at all;
  // it also takes the binding-modes table off the page, which otherwise
  // shares a selector with the ranked table.
  const tab = page.getByRole('button', { name: '2D contacts', exact: true }).first();
  if ((await tab.count()) === 0) throw new Error('the "2D contacts" tab is missing');
  await tab.click();
  await page.waitForTimeout(4000);

  const markup = async () => {
    // Named, not positional. `svg` also matches the chevrons and glyphs in
    // the chrome, which sort ahead of the figure in document order, so
    // .first() silently compared an icon with itself.
    const svg = page.locator('[data-testid="interaction-diagram"] svg').first();
    return (await svg.count()) ? svg.innerHTML() : '';
  };

  const drawings = {};
  for (const ligand of ligands.slice(0, 2)) {
    const row = page.locator('tbody tr', { hasText: ligand }).first();
    if ((await row.count()) === 0) {
      fail(`no row for ${ligand}`);
      continue;
    }
    await row.click();
    await page.waitForTimeout(4500);
    const drawn = await markup();
    drawings[ligand] = drawn;
    console.log(`  ${ligand}: ${drawn.length} chars of SVG`);
    if (drawn.length === 0) fail(`no diagram rendered for ${ligand}`);
  }

  const drawn = Object.values(drawings);
  if (drawn.length === 2 && drawn[0] === drawn[1]) {
    fail('the diagram was identical for two different compounds');
  }

  const requested = [...new Set(
    diagramCalls.map((c) => (c.url.match(/ligand=([^&]+)/) || [])[1]).filter(Boolean),
  )];
  console.log(`  diagram requests: ${diagramCalls.map((c) => c.status).join(',')}` +
              ` for ${requested.join(', ')}`);
  if (requested.length < 2) {
    fail(`the diagram endpoint saw only: ${JSON.stringify(requested)}`);
  }
  if (diagramCalls.some((c) => c.status !== 200)) fail('a diagram request was not 200');

  // Properties joined the diagram and the modes as a tab. Check it opens
  // and draws a descriptor, because moving a page into a narrow column
  // is exactly the change that can leave an empty panel behind.
  const profile = page.getByRole('button', { name: 'Properties', exact: true }).first();
  if ((await profile.count()) === 0) {
    fail('the "Properties" tab is missing');
  } else {
    await profile.click();
    await page.waitForTimeout(2500);
    const shown = await page.getByText(/Molecular weight|Calculated descriptors/).count();
    if (shown === 0) fail('the Properties tab drew nothing');
    else console.log('  properties tab: drawn');
  }
  if (scriptErrors.length) fail(`script errors: ${JSON.stringify(scriptErrors.slice(0, 4))}`);
  if (badResponses.length) fail(`bad responses: ${JSON.stringify(badResponses.slice(0, 6))}`);

  // Written beside the script rather than into the working directory,
  // which is usually the repository root.
  await page.screenshot({ path: require('path').join(__dirname, 'ui-smoke.png') });
  await browser.close();

  if (problems.length) {
    for (const p of problems) console.error('FAIL: ' + p);
    process.exit(1);
  }
  console.log('OK: switching compounds redraws the diagram');
})().catch((e) => {
  console.error('FAIL: ' + e.message);
  process.exit(1);
});
