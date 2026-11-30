import puppeteer from 'puppeteer-core';

async function main() {
  const browser = await puppeteer.launch({
    executablePath: 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    headless: true,
    args: ['--no-sandbox', '--disable-gpu']
  });
  const page = await browser.newPage();
  await page.setViewport({ width: 1920, height: 1080 });

  const logs = [];
  page.on('console', msg => logs.push(`[${msg.type()}] ${msg.text()}`));
  page.on('pageerror', err => logs.push(`[pageerror] ${err.message}`));

  console.log('1. Navigating to login page at http://127.0.0.1:8000/login ...');
  await page.goto('http://127.0.0.1:8000/login', { waitUntil: 'domcontentloaded', timeout: 15000 });
  await new Promise(r => setTimeout(r, 1000));

  console.log('2. Submitting login credentials (admin@veltrix.local)...');
  await page.click('button[type="submit"]');
  await new Promise(r => setTimeout(r, 2000));

  const currentUrl = page.url();
  const title = await page.title();
  const text = await page.evaluate(() => document.body.innerText);

  console.log('Current URL post-login:', currentUrl);
  console.log('Page Title:', title);
  console.log('Contains Command Center:', text.includes('Command Center'));
  console.log('Body Text:\n', text.slice(0, 1000));

  await page.screenshot({ path: 'docs/screenshots/live_authenticated_operator_session.png' });
  console.log('Screenshot saved to docs/screenshots/live_authenticated_operator_session.png');

  if (logs.length > 0) {
    console.log('Console logs during login session:', logs.slice(0, 10));
  }

  await browser.close();
}

main().catch(err => {
  console.error('Error during live login check:', err);
  process.exit(1);
});
