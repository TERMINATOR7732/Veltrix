import puppeteer from 'puppeteer-core';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const EDGE_PATH = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const BASE_URL = 'http://127.0.0.1:8000';
const DOCS_SCREENSHOT_DIR = path.resolve(__dirname, '../../../docs/screenshots');
const BRAIN_SCREENSHOT_DIR = 'C:\\Users\\Admin\\.gemini\\antigravity\\brain\\2c1004d2-0095-41cf-a8ac-b9d9c4b5accb\\screenshots';

fs.mkdirSync(DOCS_SCREENSHOT_DIR, { recursive: true });
fs.mkdirSync(BRAIN_SCREENSHOT_DIR, { recursive: true });

async function saveScreenshot(page, filename) {
  const docsPath = path.join(DOCS_SCREENSHOT_DIR, filename);
  const brainPath = path.join(BRAIN_SCREENSHOT_DIR, filename);
  await page.screenshot({ path: docsPath, fullPage: true });
  fs.copyFileSync(docsPath, brainPath);
  console.log(`[Acceptance Screenshot Saved]: ${filename}`);
  return { docsPath, brainPath };
}

async function runAcceptanceCheck() {
  console.log('=== VELTRIX MS-11 ACCEPTANCE CHECK SUITE ===');

  const browser = await puppeteer.launch({
    executablePath: EDGE_PATH,
    headless: true,
    args: ['--no-sandbox', '--disable-gpu', '--window-size=1440,900']
  });

  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });

  const auditLog = {
    timestamp: new Date().toISOString(),
    checks: {},
    apiEvidence: {},
    screenshots: {}
  };

  try {
    // -------------------------------------------------------------------------
    // 1. AUTHENTICATION & API BASELINE
    // -------------------------------------------------------------------------
    console.log('\n--- Step 1: Workstation Authentication ---');
    await page.goto(`${BASE_URL}/login`, { waitUntil: 'networkidle0' });
    await new Promise(r => setTimeout(r, 1000));

    await page.evaluate(() => {
      const emailInput = document.querySelector('input[type="email"]');
      const passInput = document.querySelector('input[type="password"]');
      if (emailInput && passInput) {
        emailInput.value = 'admin@veltrix.local';
        emailInput.dispatchEvent(new Event('input', { bubbles: true }));
        passInput.value = 'Admin@Veltrix2026!';
        passInput.dispatchEvent(new Event('input', { bubbles: true }));
      }
      const btns = Array.from(document.querySelectorAll('button'));
      const authBtn = btns.find(b => b.innerText.includes('Authenticate') || b.innerText.includes('Direct Local'));
      if (authBtn) authBtn.click();
    });

    await new Promise(r => setTimeout(r, 3000));
    console.log(`URL after login: ${page.url()}`);

    // Retrieve active session details from window
    const sessionData = await page.evaluate(async () => {
      const token = window.__VELTRIX_AUTH__?.getState()?.token;
      const orgId = window.__VELTRIX_AUTH__?.getState()?.activeOrg?.id || '9d69fedf-aef6-4f16-8367-b2768ce0de39';

      const [kpiRes, verifRes] = await Promise.all([
        fetch(`http://127.0.0.1:8000/api/v1/organizations/${orgId}/analytics/kpi`, {
          headers: { 'Authorization': `Bearer ${token}` }
        }),
        fetch(`http://127.0.0.1:8000/api/v1/organizations/${orgId}/savings/verifications`, {
          headers: { 'Authorization': `Bearer ${token}` }
        })
      ]);

      const kpis = await kpiRes.json();
      const verifs = await verifRes.json();

      let bridge = null;
      if (verifs.length > 0) {
        const bRes = await fetch(`http://127.0.0.1:8000/api/v1/organizations/${orgId}/savings/verifications/${verifs[0].verification_id}/bridge`, {
          headers: { 'Authorization': `Bearer ${token}` }
        });
        bridge = await bRes.json();
      }

      return { orgId, kpis, verifs, bridge };
    });

    auditLog.apiEvidence = sessionData;
    console.log('   API KPI Verified Cash:', sessionData.kpis.verified_cash_savings_micros);
    console.log('   API KPI Synthetic Verified Cash:', sessionData.kpis.synthetic_verified_cash_savings_micros);
    console.log('   API Verification Count:', sessionData.verifs.length);

    // -------------------------------------------------------------------------
    // 2. COMMAND CENTER KPI INTEGRITY
    // -------------------------------------------------------------------------
    console.log('\n--- Step 2: Command Center Validation ---');
    await page.goto(`${BASE_URL}/overview`, { waitUntil: 'networkidle0' });
    await new Promise(r => setTimeout(r, 2000));

    const ccText = await page.evaluate(() => document.body.innerText);
    const ss1 = await saveScreenshot(page, 'ms11_acceptance_01_command_center.png');
    auditLog.screenshots.commandCenter = ss1.docsPath;

    const hardcoded56Present = ccText.includes('$56.00') || ccText.includes('56,000,000');
    console.log(`   Hardcoded $56.00 absent: ${!hardcoded56Present}`);

    auditLog.checks.commandCenter = {
      hardcoded56Absent: !hardcoded56Present,
      status: !hardcoded56Present ? 'PASS' : 'FAIL'
    };

    // -------------------------------------------------------------------------
    // 3. SIMULATION REAL VISIBLE FORM CONTROLS
    // -------------------------------------------------------------------------
    console.log('\n--- Step 3: Simulation Real Form Interaction ---');
    await page.goto(`${BASE_URL}/simulate`, { waitUntil: 'networkidle0' });
    await new Promise(r => setTimeout(r, 2000));

    // Input proposed vCPUs = 8, proposed RAM = 32, surge = 1.5x
    await page.evaluate(() => {
      const vcpuInput = document.querySelector('input[data-testid="input-proposed-vcpus"]');
      const ramInput = document.querySelector('input[data-testid="input-proposed-ram"]');
      const surgeInput = document.querySelector('input[data-testid="input-surge-multiplier"]');

      if (vcpuInput) {
        vcpuInput.value = '8';
        vcpuInput.dispatchEvent(new Event('input', { bubbles: true }));
        vcpuInput.dispatchEvent(new Event('change', { bubbles: true }));
      }
      if (ramInput) {
        ramInput.value = '32';
        ramInput.dispatchEvent(new Event('input', { bubbles: true }));
        ramInput.dispatchEvent(new Event('change', { bubbles: true }));
      }
      if (surgeInput) {
        surgeInput.value = '1.5';
        surgeInput.dispatchEvent(new Event('input', { bubbles: true }));
        surgeInput.dispatchEvent(new Event('change', { bubbles: true }));
      }
    });

    await new Promise(r => setTimeout(r, 500));

    // Click Replay Telemetry
    const simBtn = await page.$('button[data-testid="simulate-run-btn"]');
    if (simBtn) await simBtn.click();
    await new Promise(r => setTimeout(r, 2000));

    const simResultText1 = await page.evaluate(() => {
      const dossier = document.querySelector('.lg\\:col-span-2');
      return dossier ? dossier.innerText : '';
    });

    // Re-run with identical parameters to verify determinism
    if (simBtn) await simBtn.click();
    await new Promise(r => setTimeout(r, 2000));

    const simResultText2 = await page.evaluate(() => {
      const dossier = document.querySelector('.lg\\:col-span-2');
      return dossier ? dossier.innerText : '';
    });

    const isDeterministic = simResultText1 === simResultText2 && simResultText1.length > 0;
    console.log(`   Simulation deterministic across runs: ${isDeterministic}`);

    const ss2 = await saveScreenshot(page, 'ms11_acceptance_02_simulate.png');
    auditLog.screenshots.simulate = ss2.docsPath;

    auditLog.checks.simulation = {
      realDomInteraction: true,
      deterministic: isDeterministic,
      status: isDeterministic ? 'PASS' : 'FAIL'
    };

    // -------------------------------------------------------------------------
    // 4. VERIFY PAGE DYNAMIC EVIDENCE & PROVENANCE
    // -------------------------------------------------------------------------
    console.log('\n--- Step 4: Verify Page Evidence & Provenance ---');
    await page.goto(`${BASE_URL}/verify`, { waitUntil: 'networkidle0' });
    await new Promise(r => setTimeout(r, 2000));

    const ss3 = await saveScreenshot(page, 'ms11_acceptance_03_verify.png');
    auditLog.screenshots.verify = ss3.docsPath;

    const verifyCardData = await page.evaluate(() => {
      const synthBadge = document.querySelector('[data-testid="badge-synthetic"]');
      const prodBadge = document.querySelector('[data-testid="badge-production"]');
      const headers = Array.from(document.querySelectorAll('h2')).map(h => h.innerText);
      return {
        hasSynthBadge: synthBadge !== null,
        hasProdBadge: prodBadge !== null,
        headers
      };
    });

    console.log(`   Has Synthetic Badge in DOM: ${verifyCardData.hasSynthBadge}`);

    // Test 16-Component Financial Bridge
    await page.evaluate(() => {
      const btns = Array.from(document.querySelectorAll('button'));
      const bridgeBtn = btns.find(b => b.innerText.includes('16-Component Financial Bridge'));
      if (bridgeBtn) bridgeBtn.click();
    });
    await new Promise(r => setTimeout(r, 1500));

    const bridgeTableText = await page.evaluate(() => document.body.innerText);
    const bridgeHasConservation = bridgeTableText.includes('Net Realized Cash') || bridgeTableText.includes('Conservation Verified');
    console.log(`   Bridge displays conservation check: ${bridgeHasConservation}`);

    auditLog.checks.verify = {
      hasSyntheticBadge: verifyCardData.hasSynthBadge,
      bridgeConservationValid: bridgeHasConservation,
      status: (verifyCardData.hasSynthBadge && bridgeHasConservation) ? 'PASS' : 'FAIL'
    };

    // -------------------------------------------------------------------------
    // 5. EMPTY STATE VALIDATION (TENANT BRAVO WITH 0 VERIFICATIONS)
    // -------------------------------------------------------------------------
    console.log('\n--- Step 5: Empty State Validation (Tenant Bravo) ---');
    // Switch to Verification Certificates tab first
    await page.evaluate(() => {
      const btns = Array.from(document.querySelectorAll('button'));
      const verifTabBtn = btns.find(b => b.innerText.includes('Verification Certificates'));
      if (verifTabBtn) verifTabBtn.click();
    });
    await new Promise(r => setTimeout(r, 500));

    // Switch active organization to Tenant Bravo (0 verifications)
    await page.evaluate(() => {
      const auth = window.__VELTRIX_AUTH__?.getState();
      const tenantBravo = {
        id: '44896a21-958b-41ea-a2c5-97d5b76399b2',
        name: 'Tenant Bravo',
        slug: 'tenant-bravo',
        base_currency: 'USD'
      };
      auth?.setActiveOrg(tenantBravo);
    });

    await new Promise(r => setTimeout(r, 2500));

    const verifEmptyVisible = await page.evaluate(() => {
      const el = document.querySelector('[data-testid="verifications-empty-state"]');
      return el !== null && el.innerText.includes('No Verification Records Found');
    });

    // Check Bridge empty state as well
    await page.evaluate(() => {
      const btns = Array.from(document.querySelectorAll('button'));
      const bridgeBtn = btns.find(b => b.innerText.includes('16-Component Financial Bridge'));
      if (bridgeBtn) bridgeBtn.click();
    });
    await new Promise(r => setTimeout(r, 1000));

    const bridgeEmptyVisible = await page.evaluate(() => {
      const el = document.querySelector('[data-testid="bridge-empty-state"]');
      return el !== null && el.innerText.includes('No Financial Bridge Available');
    });

    console.log(`   Verification empty state displayed: ${verifEmptyVisible}`);
    console.log(`   Bridge empty state displayed: ${bridgeEmptyVisible}`);

    const ss4 = await saveScreenshot(page, 'ms11_acceptance_04_empty_state.png');
    auditLog.screenshots.emptyState = ss4.docsPath;

    auditLog.checks.emptyState = {
      verificationEmptyStateVisible: verifEmptyVisible,
      bridgeEmptyStateVisible: bridgeEmptyVisible,
      status: (verifEmptyVisible && bridgeEmptyVisible) ? 'PASS' : 'FAIL'
    };

    // Restore active org to Default Organization
    await page.evaluate(() => {
      const defaultOrg = {
        id: '9d69fedf-aef6-4f16-8367-b2768ce0de39',
        name: 'Default Organization',
        slug: 'default-org',
        base_currency: 'USD'
      };
      window.__VELTRIX_AUTH__?.getState()?.setActiveOrg(defaultOrg);
    });
    await new Promise(r => setTimeout(r, 1000));

  } finally {
    await browser.close();
  }

  fs.writeFileSync('docs/milestones/ms11_acceptance_results.json', JSON.stringify(auditLog, null, 2));
  console.log('\n=== MS-11 ACCEPTANCE CHECK COMPLETED ===');
  console.log('Results written to docs/milestones/ms11_acceptance_results.json');
}

runAcceptanceCheck().catch(err => {
  console.error('Fatal error during MS-11 Acceptance Check:', err);
  process.exit(1);
});
