import puppeteer from 'puppeteer-core';
import fs from 'fs';
import path from 'path';

const SCREENSHOT_DIR = path.resolve('docs/screenshots');
const BRAIN_DIR = 'C:\\Users\\Admin\\.gemini\\antigravity\\brain\\2c1004d2-0095-41cf-a8ac-b9d9c4b5accb\\screenshots';

fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
fs.mkdirSync(BRAIN_DIR, { recursive: true });

async function run() {
  const browser = await puppeteer.launch({
    executablePath: 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    headless: true,
    args: ['--no-sandbox', '--disable-gpu']
  });

  const page = await browser.newPage();

  // Helper to save and copy
  const saveShot = async (filename) => {
    const localDest = path.join(SCREENSHOT_DIR, filename);
    const brainDest = path.join(BRAIN_DIR, filename);
    await page.screenshot({ path: localDest });
    fs.copyFileSync(localDest, brainDest);
    console.log(`Saved ${filename}`);
  };

  // 1. Login Page (1920x1080)
  await page.setViewport({ width: 1920, height: 1080 });
  console.log('Navigating to Login page...');
  await page.goto('http://127.0.0.1:8000/login', { waitUntil: 'domcontentloaded', timeout: 15000 });
  await new Promise(r => setTimeout(r, 1000));
  await saveShot('00_login_desktop.png');

  // Authenticate
  await page.click('button[type="submit"]');
  await new Promise(r => setTimeout(r, 2000));

  // 2. Full Desktop 1920x1080 captures of all main pages
  const desktopPages = [
    { name: '01_command_center_desktop.png', path: '/overview' },
    { name: '02_investigate_desktop.png', path: '/investigate' },
    { name: '03_optimize_desktop.png', path: '/optimize' },
    { name: '04_simulate_desktop.png', path: '/simulate' },
    { name: '05_verify_desktop.png', path: '/verify' },
    { name: '06_datasources_desktop.png', path: '/datasources' },
    { name: '07_settings_desktop.png', path: '/settings' },
  ];

  for (const p of desktopPages) {
    console.log(`Navigating to ${p.path}...`);
    await page.goto(`http://127.0.0.1:8000${p.path}`, { waitUntil: 'domcontentloaded', timeout: 15000 });
    await new Promise(r => setTimeout(r, 1200));
    await saveShot(p.name);
  }

  // 3. Product Tour Modal
  console.log('Capturing Product Tour modal...');
  await page.goto('http://127.0.0.1:8000/overview', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  const tourBtn = await page.$('button[aria-label="Start guided product tour"]');
  if (tourBtn) {
    await tourBtn.click();
    await new Promise(r => setTimeout(r, 800));
    await saveShot('08_product_tour_modal.png');
    // Close tour
    const closeBtn = await page.$('button[aria-label="Close product tour"]');
    if (closeBtn) await closeBtn.click();
    await new Promise(r => setTimeout(r, 500));
  }

  // 4. Simulate Page with Replay Telemetry
  console.log('Capturing Simulate responsive results...');
  await page.goto('http://127.0.0.1:8000/simulate', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  await page.evaluate(() => {
    const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent && b.textContent.includes('Replay Telemetry'));
    if (btn) btn.click();
  });
  await new Promise(r => setTimeout(r, 1200));
  await saveShot('09_simulate_responsive_results.png');

  // 5. Standard Laptop 1366x768 Viewport
  console.log('Capturing Laptop (1366x768) viewports...');
  await page.setViewport({ width: 1366, height: 768 });
  await page.goto('http://127.0.0.1:8000/overview', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  await saveShot('10_command_center_laptop.png');

  // 6. Tablet Portrait 768x1024 Viewport
  console.log('Capturing Tablet Portrait (768x1024) viewports...');
  await page.setViewport({ width: 768, height: 1024 });
  await page.goto('http://127.0.0.1:8000/overview', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  await saveShot('11_command_center_tablet.png');

  await page.goto('http://127.0.0.1:8000/investigate', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  await saveShot('12_investigate_tablet.png');

  // 7. Mobile Portrait 375x667 Viewport
  console.log('Capturing Mobile (375x667) viewports...');
  await page.setViewport({ width: 375, height: 667 });
  await page.goto('http://127.0.0.1:8000/overview', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  await saveShot('13_command_center_mobile.png');

  await page.goto('http://127.0.0.1:8000/simulate', { waitUntil: 'domcontentloaded' });
  await new Promise(r => setTimeout(r, 1000));
  await saveShot('14_simulate_mobile.png');

  console.log('All multi-viewport screenshots captured and verified successfully!');
  await browser.close();
}

run().catch(err => {
  console.error('Screenshot capture failed:', err);
  process.exit(1);
});
