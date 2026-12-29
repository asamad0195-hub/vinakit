#!/usr/bin/env node
/**
 * Drives the interface chrome in a real browser.
 *
 *   node validation/ui_shell.cjs http://127.0.0.1:8731 <run-id>
 *
 * ui_smoke.cjs covers the science panels -- that the right diagram is
 * fetched and redrawn per compound. This covers the shell around them:
 * the command palette, the collapsible rail and panels, the colour
 * controls, dark mode, and that a narrow window does not overflow.
 *
 * Every check here failed at least once while the interface was being
 * built, which is the only reason any of them is worth running again.
 */

const { chromium } = require('playwright');

const BASE = process.argv[2] || 'http://127.0.0.1:8731';
const RUN = process.argv[3];

if (!RUN) {
  console.error('usage: ui_shell.cjs <base-url> <run-id>');
  process.exit(2);
}

const failures = [];
const check = (ok, message) => {
  if (!ok) failures.push(message);
};

// Anchored and escaped: an unanchored /run/ also matches "Open a run",
// and clicking that re-toggles the menu instead of opening anything.
function runButton(page, id) {
  const escaped = id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return page.getByRole('button', { name: new RegExp('^' + escaped + '\\b') }).first();
}

async function openRun(page) {
  await page.getByRole('button', { name: /Open a run/i }).first().click();
  await page.waitForTimeout(300);
  await runButton(page, RUN).click();
  await page.waitForTimeout(3500);
}

(async () => {
  const browser = await chromium.launch();

  // ---- wide, dark -------------------------------------------------
  let page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));

  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForTimeout(700);

  // The theme button carries an aria-label, which overrides its text for
  // the accessible name, and that label is lower case.
  await page
    .getByRole('button', { name: /switch to (dark|light) theme/i })
    .first()
    .click();
  await page.waitForTimeout(300);
  check(
    await page.evaluate(() => document.documentElement.classList.contains('dark')),
    'the theme button did not switch to dark',
  );

  await openRun(page);

  // ---- the compound rail switches compounds -----------------------
  const rail = page.locator('[data-compound]');
  const nRail = await rail.count();
  if (nRail > 1) {
    const before = await page.textContent('body');
    await rail.nth(1).click();
    await page.waitForTimeout(1600);
    check(
      (await page.textContent('body')) !== before,
      'clicking a compound in the rail changed nothing on the page',
    );
  }

  // ---- the palette reaches a compound by keyboard alone -----------
  await page.keyboard.press('/');
  await page.waitForTimeout(350);
  check(await page.getByRole('dialog').count() === 1, 'slash did not open the palette');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  check(await page.getByRole('dialog').count() === 0, 'escape did not close the palette');

  // ---- nothing hides content it cannot scroll to ------------------
  //
  // The general form of a bug this interface has now had twice: a box
  // whose content is taller than it is, with no way to scroll to the
  // rest. Collapsible panels introduced it (overflow:hidden in front of
  // a scroller), then a flex-1 panel kept it (a 115px box holding 127px
  // of table rows). Both looked fine -- a long page ends somewhere, and
  // the missing part is below the fold either way. Measuring is the only
  // way to see it.
  const hidden = await page.evaluate(() => {
    const bad = [];
    for (const el of document.querySelectorAll('*')) {
      if (el.scrollHeight <= el.clientHeight + 4) continue;
      if (el.clientHeight < 40) continue;
      const scrolls = (node) => {
        const o = getComputedStyle(node).overflowY;
        return o === 'auto' || o === 'scroll';
      };
      if (scrolls(el)) continue;
      // overflow:visible does not clip -- the content spills and some
      // ancestor scrolls it. Only a hidden/clip box actually loses it.
      const o = getComputedStyle(el).overflowY;
      if (o === 'visible') continue;
      bad.push(
        `${el.tagName.toLowerCase()}.${el.className.toString().slice(0, 36)} ` +
          `hides ${el.scrollHeight - el.clientHeight}px`,
      );
    }
    return bad.slice(0, 5);
  });
  check(hidden.length === 0, `content hidden with no way to scroll to it: ${hidden.join('; ')}`);

  // The ranked table must have room to be read, not merely to exist.
  //
  // Reachability is not the test, and neither is counting rows. The
  // panel was `flex-1` with a 16rem floor, leaving a 115px window on a
  // 127px table: every row could still be scrolled to, and 115px is
  // nearly three 39px rows, so both of those checks passed while a
  // two-row table showed neither row in full. The 12px that went missing
  // were the header.
  //
  // What is actually expected is simpler: a table small enough to fit
  // should not be scrolled at all. The page below it has room and main
  // scrolls, so cutting it buys nothing.
  const table = await page.evaluate(() => {
    // Scoped to the ranked-compounds panel. The first tbody in the
    // document belongs to the binding-modes table in the detail column,
    // which has plenty of room and made this check pass against the very
    // layout it was written to catch.
    const panel = [...document.querySelectorAll('section')].find((s) =>
      /Ranked compounds/.test(s.textContent || ''),
    );
    const element = panel && panel.querySelector('table');
    if (!element) return null;
    let box = element.parentElement;
    while (box) {
      const o = getComputedStyle(box).overflowY;
      if (o === 'auto' || o === 'scroll') break;
      box = box.parentElement;
    }
    if (!box) return { unbounded: true };
    return {
      needs: element.getBoundingClientRect().height,
      has: box.clientHeight,
      rows: element.querySelectorAll('tbody tr').length,
      limit: window.innerHeight * 0.5,
    };
  });

  if (table && !table.unbounded) {
    if (table.needs <= table.limit) {
      check(
        table.has >= table.needs - 2,
        `the ranked table is cut: ${Math.round(table.has)}px of window for ` +
          `${Math.round(table.needs)}px of table (${table.rows} rows), and it ` +
          `is small enough to fit`,
      );
    } else {
      // Too tall to show whole. It may scroll, but not through a slot.
      check(
        table.has >= 200,
        `the ranked table scrolls through only ${Math.round(table.has)}px`,
      );
    }
  }

  // ---- colours can be changed without a native dialog -------------
  //
  // input[type=color] opens the operating system's colour picker, and an
  // embedded webview does not always have one: in the Windows app,
  // clicking the swatch did nothing, while the same build worked in a
  // browser on that machine. So the check is not "can a colour be set"
  // -- scripting the input proves nothing about a dialog that never
  // opens -- but "is there a way to set one that needs no dialog".
  const colours = page.getByRole('button', { name: 'Colours', exact: true }).first();
  if (await colours.count()) {
    await colours.click();
    await page.waitForTimeout(500);

    const swatch = page
      .getByRole('button', { name: /choose a colour/i })
      .first();
    check(await swatch.count() > 0, 'no colour swatch button in the appearance panel');

    if (await swatch.count()) {
      const hex = page.locator('input[type="text"][spellcheck="false"]').first();
      const was = await hex.inputValue();
      await swatch.click();
      await page.waitForTimeout(400);

      const presets = page.getByRole('button', { name: 'red', exact: true });
      check(
        await presets.count() > 0,
        'the colour popover offers no preset, so changing a colour needs the system picker',
      );
      if (await presets.count()) {
        await presets.first().click();
        await page.waitForTimeout(900);
        check(
          (await hex.inputValue()) !== was,
          'clicking a preset colour did not change the value',
        );
      }
    }
    await page.keyboard.press('Escape');
    await page.waitForTimeout(250);
  }

  // ---- a collapsible panel reports its state ----------------------
  const panel = page.locator('button[aria-expanded]').first();
  if (await panel.count()) {
    const was = await panel.getAttribute('aria-expanded');
    await panel.click();
    await page.waitForTimeout(400);
    check(
      (await panel.getAttribute('aria-expanded')) !== was,
      'a collapsible panel did not change aria-expanded when clicked',
    );
  }

  check(errors.length === 0, `page errors (wide): ${errors.slice(0, 3).join(' | ')}`);
  await page.close();

  // ---- narrow: nothing may overflow sideways ----------------------
  page = await browser.newPage({ viewport: { width: 1180, height: 820 } });
  const narrowErrors = [];
  page.on('pageerror', (e) => narrowErrors.push(e.message));
  await page.goto(BASE, { waitUntil: 'networkidle' });
  await page.waitForTimeout(600);
  await openRun(page);
  check(
    !(await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    )),
    'the page scrolls sideways at 1180px',
  );
  check(
    narrowErrors.length === 0,
    `page errors (narrow): ${narrowErrors.slice(0, 3).join(' | ')}`,
  );

  await browser.close();

  if (failures.length) {
    console.log('FAIL');
    for (const failure of failures) console.log('  - ' + failure);
    process.exit(1);
  }
  console.log('OK: palette, rail, collapsible panels, dark mode, narrow layout');
})().catch((error) => {
  console.error('FAIL: ' + error.message.split('\n')[0]);
  process.exit(1);
});
