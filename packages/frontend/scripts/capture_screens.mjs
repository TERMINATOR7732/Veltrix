import puppeteer from 'puppeteer-core';
import http from 'http';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const EDGE_PATH = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const DIST_DIR = path.resolve(__dirname, '../dist');
const SCREENSHOT_DIR = path.resolve(__dirname, '../../../docs/screenshots');
const ARTIFACT_DIR = 'C:\\Users\\Admin\\.gemini\\antigravity\\brain\\2c1004d2-0095-41cf-a8ac-b9d9c4b5accb\\screenshots';

fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
fs.mkdirSync(ARTIFACT_DIR, { recursive: true });

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
};

function createStaticServer(port) {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      let reqPath = req.url.split('?')[0];

      // Handle Mock API Endpoints for UI Visual Verification
      if (reqPath.startsWith('/api/') || reqPath === '/healthz') {
        res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
        if (reqPath === '/healthz') {
          return res.end(JSON.stringify({ status: 'ok', app: 'veltrix-daemon', version: '0.1.0' }));
        }
        if (reqPath === '/api/v1/auth/me') {
          return res.end(JSON.stringify({
            user: { id: 'usr-admin-001', email: 'operator@acme.internal', display_name: 'FinOps Lead', roles: ['admin'] },
            organization: { id: 'org-default-001', name: 'Acme Cloud Production', slug: 'acme-prod', base_currency: 'USD' },
            session_token: 'mock-token-visual-check',
            expires_at: '2026-12-31T23:59:59Z',
          }));
        }
        if (reqPath.endsWith('/analytics/kpi')) {
          return res.end(JSON.stringify({
            mtd_spend_micros: 256960000000,
            monthly_run_rate_projected: 312000000000,
            verified_cash_savings_micros: 140364400000,
            cost_avoidance_micros: 18308000000,
            active_anomalies_count: 2,
            unallocated_spend_micros: 0,
            spend_velocity_day_over_day_percent: -4.2,
          }));
        }
        if (reqPath.endsWith('/analytics/spend/daily')) {
          return res.end(JSON.stringify([
            { date: '2026-10-01', amount_micros: 18200000000, cost_basis: 'EFFECTIVE_COST', currency: 'USD' },
            { date: '2026-10-02', amount_micros: 18100000000, cost_basis: 'EFFECTIVE_COST', currency: 'USD' },
            { date: '2026-10-03', amount_micros: 18450000000, cost_basis: 'EFFECTIVE_COST', currency: 'USD' },
            { date: '2026-10-04', amount_micros: 17900000000, cost_basis: 'EFFECTIVE_COST', currency: 'USD' },
          ]));
        }
        if (reqPath.endsWith('/analytics/spend/service')) {
          return res.end(JSON.stringify([
            { service_name: 'Virtual Server (VPC)', total_spend_micros: 142000000000, percentage: 55.2 },
            { service_name: 'Cloud Object Storage', total_spend_micros: 68000000000, percentage: 26.5 },
            { service_name: 'IBM Cloud Kubernetes', total_spend_micros: 46960000000, percentage: 18.3 },
          ]));
        }
        if (reqPath.endsWith('/analytics/anomalies')) {
          return res.end(JSON.stringify([
            {
              id: 'anom-01',
              resource_id: 'crn:v1:bluemix:public:is:us-south:a/org::instance:vsi-prod-01',
              detected_at_utc: '2026-10-04T12:00:00Z',
              severity: 'CRITICAL',
              materiality: 'HIGH',
              z_score: 3.84,
              delta_spend_micros: 4200000000,
              description: 'Unexpected egress surge on us-south gateway',
            }
          ]));
        }
        if (reqPath.endsWith('/analytics/forecast')) {
          return res.end(JSON.stringify({
            method: 'HOLT_WINTERS',
            historical_days: 30,
            forecast_days: 14,
            total_forecast_micros: 135000000000,
            series: [],
          }));
        }
        if (reqPath.endsWith('/resources')) {
          return res.end(JSON.stringify([
            {
              id: 'res-vsi-01',
              crn: 'crn:v1:bluemix:public:is:us-south:a/org::instance:vsi-prod-01',
              resource_name: 'vsi-prod-web-01',
              resource_type: 'VPC_INSTANCE',
              region: 'us-south',
              monthly_cost_micros: 480000000,
              is_orphaned: false,
              memory_provenance: 'IN_GUEST_AGENT',
              telemetry_completeness: 1.0,
            }
          ]));
        }
        if (reqPath.endsWith('/savings/ledger/events')) {
          return res.end(JSON.stringify([
            {
              ledger_sequence: 1,
              event_id: 'evt-001',
              event_type: 'SAVINGS_VERIFIED',
              occurred_at_utc: '2026-10-04T14:30:00Z',
              current_event_hash: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
              previous_event_hash: '0000000000000000000000000000000000000000000000000000000000000000',
              hash_algorithm: 'SHA-256',
            }
          ]));
        }
        return res.end(JSON.stringify([]));
      }

      if (reqPath === '/') reqPath = '/index.html';
      
      let filePath = path.join(DIST_DIR, reqPath);
      if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        filePath = path.join(DIST_DIR, 'index.html');
      }

      const ext = path.extname(filePath);
      const contentType = MIME_TYPES[ext] || 'application/octet-stream';

      fs.readFile(filePath, (err, content) => {
        if (err) {
          res.writeHead(500);
          res.end('Server Error');
        } else {
          res.writeHead(200, { 'Content-Type': contentType });
          res.end(content);
        }
      });
    });

    server.listen(port, '127.0.0.1', () => {
      resolve(server);
    });
  });
}

async function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

async function run() {
  const PORT = 4173;
  console.log(`Starting built-in Node static + mock API server on port ${PORT}...`);
  const server = await createStaticServer(PORT);
  console.log(`Server listening on http://127.0.0.1:${PORT}`);

  console.log('Launching headless Chromium via Edge...');
  const browser = await puppeteer.launch({
    executablePath: EDGE_PATH,
    headless: true,
    args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-gpu']
  });

  const pagesToTest = [
    { name: '01_command_center_desktop', route: '/', width: 1920, height: 1080 },
    { name: '02_investigate_desktop', route: '/investigate', width: 1920, height: 1080 },
    { name: '03_optimize_desktop', route: '/optimize', width: 1920, height: 1080 },
    { name: '04_simulate_desktop', route: '/simulate', width: 1920, height: 1080 },
    { name: '05_verify_desktop', route: '/verify', width: 1920, height: 1080 },
    { name: '06_datasources_desktop', route: '/datasources', width: 1920, height: 1080 },
    { name: '07_settings_desktop', route: '/settings', width: 1920, height: 1080 },
    { name: '08_command_center_laptop', route: '/', width: 1366, height: 768 },
    { name: '09_command_center_tablet', route: '/', width: 768, height: 1024 },
    { name: '10_command_center_mobile', route: '/', width: 375, height: 667 }
  ];

  const results = [];

  for (const item of pagesToTest) {
    const page = await browser.newPage();
    await page.setViewport({ width: item.width, height: item.height });

    const errors = [];
    page.on('console', msg => {
      if (msg.type() === 'error') errors.push(msg.text());
    });
    page.on('pageerror', err => errors.push(err.message));

    const url = `http://127.0.0.1:${PORT}${item.route}`;
    console.log(`Navigating to ${url} (${item.width}x${item.height})...`);
    await page.goto(url, { waitUntil: 'networkidle0', timeout: 15000 });
    await sleep(400);

    // Verify horizontal overflow
    const hasHorizontalOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > window.innerWidth;
    });

    // Check IBM disclaimer presence
    const hasDisclaimer = await page.evaluate(() => {
      const text = document.body.innerText;
      return text.includes('IBM Cloud®') && text.includes('registered trademark') && text.includes('Veltrix');
    });

    const fileBase = `${item.name}.png`;
    const repoShot = path.join(SCREENSHOT_DIR, fileBase);
    const artifactShot = path.join(ARTIFACT_DIR, fileBase);

    await page.screenshot({ path: repoShot, fullPage: false });
    fs.copyFileSync(repoShot, artifactShot);

    results.push({
      item: item.name,
      route: item.route,
      resolution: `${item.width}x${item.height}`,
      hasHorizontalOverflow,
      hasDisclaimer,
      errorsCount: errors.length
    });

    if (errors.length > 0) {
      console.warn(`[Warnings on ${item.name}]:`, errors);
    }

    await page.close();
  }

  await browser.close();
  server.close();

  console.log('\n--- VISUAL & RESPONSIVE VERIFICATION RESULTS ---');
  console.table(results);

  const overflowFailures = results.filter(r => r.hasHorizontalOverflow);
  const disclaimerFailures = results.filter(r => !r.hasDisclaimer);
  const errorFailures = results.filter(r => r.errorsCount > 0);

  if (overflowFailures.length > 0) {
    console.error(`Horizontal overflow detected in: ${overflowFailures.map(f => f.item).join(', ')}`);
  }
  if (disclaimerFailures.length > 0) {
    console.error(`Missing mandatory IBM trademark disclaimer in: ${disclaimerFailures.map(f => f.item).join(', ')}`);
  }
  if (errorFailures.length > 0) {
    console.error(`Console errors detected in: ${errorFailures.map(f => f.item).join(', ')}`);
  }

  if (overflowFailures.length > 0 || disclaimerFailures.length > 0 || errorFailures.length > 0) {
    console.error('Visual verification failed quality gates!');
    process.exit(1);
  }

  console.log('ALL VISUAL & RESPONSIVE VERIFICATION QUALITY GATES PASSED (10/10 screens verified).');
}

run().catch(err => {
  console.error('Visual verification failed:', err);
  process.exit(1);
});
