#!/usr/bin/env node
// P9b live check: R opens the voice registry panel with REAL moonlight data.
import { chromium } from 'playwright';

const browser = await chromium.launch({ headless: true, args: ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist'] });
const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs = [];
page.on('pageerror', e => errs.push(String(e)));

await page.goto('http://127.0.0.1:5177/', { waitUntil: 'load', timeout: 30000 });
await page.waitForTimeout(6000);

// press R → panel opens
await page.keyboard.press('r');
await page.waitForTimeout(800);

const opened = await page.evaluate(() => {
  const title = [...document.querySelectorAll('.panel-title')].find(t => t.textContent?.includes('Voice Registry'));
  const tabs = [...document.querySelectorAll('button')].map(b => b.textContent).filter(t => /^(personas|workers) \d+$/i.test(t || ''));
  return { open: Boolean(title), tabs };
});
console.log('panel open:', opened.open, 'tabs:', JSON.stringify(opened.tabs));

// persona rows + click first → detail
const row1 = await page.evaluate(() => {
  const panel = [...document.querySelectorAll('.panel')].find(p => (p.querySelector('.panel-title')?.textContent ?? '').includes('Voice Registry'));
  if (!panel) return { found: false };
  const rows = [...panel.querySelectorAll('div')].filter(d => d.className === 'mono' && d.style.cursor === 'pointer');
  return { found: true, rows: rows.length, firstText: rows[0]?.textContent?.slice(0, 40) };
});
console.log('persona rows:', JSON.stringify(row1));

if (row1.found && row1.rows > 0) {
  await page.evaluate(() => {
    const panel = [...document.querySelectorAll('.panel')].find(p => (p.querySelector('.panel-title')?.textContent ?? '').includes('Voice Registry'));
    const rows = [...panel.querySelectorAll('div')].filter(d => d.className === 'mono' && d.style.cursor === 'pointer');
    rows[0].click();
  });
  await page.waitForTimeout(300);
  const detail = await page.evaluate(() => {
    const panel = [...document.querySelectorAll('.panel')].find(p => (p.querySelector('.panel-title')?.textContent ?? '').includes('Voice Registry'));
    const ckpt = [...panel.querySelectorAll('div')].find(d => d.textContent?.startsWith('ckpt'));
    return ckpt?.textContent ?? null;
  });
  console.log('clicked first row, detail:', detail);
}

// switch to workers tab
await page.evaluate(() => {
  const btn = [...document.querySelectorAll('button')].find(b => /^workers \d+$/i.test(b.textContent || ''));
  btn?.click();
});
await page.waitForTimeout(300);
const workersTab = await page.evaluate(() => {
  const panel = [...document.querySelectorAll('.panel')].find(p => (p.querySelector('.panel-title')?.textContent ?? '').includes('Voice Registry'));
  const rows = [...panel.querySelectorAll('div')].filter(d => d.className === 'mono' && d.style.cursor === 'pointer');
  return { count: rows.length, sample: rows.slice(0, 3).map(r => r.textContent?.slice(0, 24)) };
});
console.log('workers tab:', JSON.stringify(workersTab));

await page.screenshot({ path: '/tmp/p9b_voice_panel.png' });
console.log('page errors:', errs.length, errs.join('; ').slice(0, 100));

// store-level: registry shape
const reg = await page.evaluate(() => {
  const st = window.__holoAppStore?.getState();
  return st?.voiceRegistry ? { personas: st.voiceRegistry.personas.length, workers: st.voiceRegistry.workers.length } : null;
});
console.log('store registry:', JSON.stringify(reg));

// R again closes
await page.keyboard.press('r');
await page.waitForTimeout(300);
const closed = await page.evaluate(() => ![...document.querySelectorAll('.panel-title')].some(t => (t.textContent ?? '').includes('Voice Registry')));
console.log('R closes panel:', closed);

await browser.close();
process.exit(0);
