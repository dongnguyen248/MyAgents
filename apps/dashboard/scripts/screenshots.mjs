import { mkdirSync, rmSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import esbuild from 'esbuild';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { chromium } from 'playwright';

const __dirname = dirname(fileURLToPath(import.meta.url));
const DASHBOARD_ROOT = resolve(__dirname, '..');
const REPO_ROOT = resolve(DASHBOARD_ROOT, '..', '..');
const OUT_DIR = join(REPO_ROOT, 'docs', 'screenshots');

async function bundleComponent(relEntry, outFile) {
  await esbuild.build({
    entryPoints: [join(DASHBOARD_ROOT, relEntry)],
    outfile: outFile,
    bundle: true,
    format: 'esm',
    platform: 'node',
    external: ['react', 'react-dom', 'react-router-dom'],
    define: { 'import.meta.env': JSON.stringify({ VITE_API_BASE_URL: '' }) },
  });
  return import(pathToFileURL(outFile).href);
}

async function launchBrowser() {
  for (const channel of ['msedge', 'chrome', undefined]) {
    try {
      return await chromium.launch(channel ? { channel, headless: true } : { headless: true });
    } catch {
      // Try next browser channel
    }
  }
  throw new Error('No Chromium/Edge/Chrome browser available for Playwright');
}

function htmlShell(title, bodyHtml) {
  return `<!doctype html>
<html><head><meta charset="utf-8"><title>${title}</title>
<style>
  body { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; padding: 24px; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 16px; max-width: 760px; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 999px; background: #334155; font-size: 12px; margin-right: 6px; }
  .badge-warn { background: #78350f; color: #fde68a; }
  .badge-ok { background: #064e3b; color: #a7f3d0; }
  .btn { padding: 6px 12px; border-radius: 6px; border: 1px solid #475569; background: #334155; color: #f8fafc; margin-right: 8px; }
  .btn-primary { background: #2563eb; border-color: #2563eb; }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
  pre { background: #020617; padding: 10px; border-radius: 6px; color: #cbd5e1; }
  ul.feed { list-style: none; padding: 0; }
  li.feed-item { padding: 10px; border-bottom: 1px solid #334155; }
</style></head><body>${bodyHtml}</body></html>`;
}

async function main() {
  mkdirSync(OUT_DIR, { recursive: true });
  const tmpDir = join(DASHBOARD_ROOT, '.tmp-screenshots');
  mkdirSync(tmpDir, { recursive: true });

  const { TestStopPanel } = await bundleComponent(
    'src/components/workflows/TestStopPanel.tsx',
    join(tmpDir, 'TestStopPanel.mjs'),
  );
  const { ActivityFeed } = await bundleComponent(
    'src/components/activity/ActivityFeed.tsx',
    join(tmpDir, 'ActivityFeed.mjs'),
  );
  const { TestProgressBanner } = await bundleComponent(
    'src/components/workflows/TestProgressBanner.tsx',
    join(tmpDir, 'TestProgressBanner.mjs'),
  );

  const envHtml = renderToStaticMarkup(
    React.createElement(TestStopPanel, {
      workflow: {
        id: 'run-demo',
        taskId: 'T1',
        projectId: 'myagent',
        status: 'ESCALATED',
        stage: 'SPEC_ESCALATED',
        startedAt: '2026-12-03T00:00:00Z',
        updatedAt: '2026-12-03T00:00:00Z',
        steps: [],
        waiting: {
          kind: 'ESCALATED',
          since: '2026-12-03T00:00:00Z',
          escalationReason: 'ENV_FAILURE',
          missingModules: ['fastapi', 'pymysql'],
          interpreter: 'D:\\anaconda3\\python.exe',
          interpreterSource: 'PATH',
          reason: 'ModuleNotFoundError: No module named fastapi\nERROR tests/integration/test_api.py',
          suggestedActions: ['resume', 'cancel'],
        },
      },
      onChanged: () => {},
      onCancel: () => {},
      cancelBusy: false,
    }),
  );

  const activityHtml = renderToStaticMarkup(
    React.createElement(ActivityFeed, {
      showTask: false,
      events: [
        {
          id: 'ev-1',
          timestamp: '2026-12-03T01:02:03Z',
          level: 'error',
          sourceLabel: 'Orchestrator',
          message:
            'Missing Python modules in sandbox interpreter (D:\\anaconda3\\python.exe, PATH): fastapi, pymysql. ' +
            'x'.repeat(180),
        },
      ],
    }),
  );

  const progressHtml = renderToStaticMarkup(
    React.createElement(TestProgressBanner, {
      workflow: {
        id: 'run-demo',
        taskId: 'T1',
        projectId: 'myagent',
        status: 'RUNNING',
        steps: [],
        startedAt: '2026-12-03T00:00:00Z',
        updatedAt: '2026-12-03T00:00:00Z',
        testProgress: {
          commandIndex: 1,
          commandTotal: 2,
          elapsedSeconds: 510,
          timeoutSeconds: 600,
          tail: 'tests/unit/test_api.py::test_health PASSED',
        },
      },
    }),
  );

  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width: 900, height: 700 } });
    await page.setContent(htmlShell('EnvDiagnostics', envHtml));
    await page.locator('.card').first().screenshot({ path: join(OUT_DIR, 'env-diagnostics.png') });

    await page.setContent(htmlShell('ActivityFeed', `<div class="card">${activityHtml}</div>`));
    await page.locator('.card').first().screenshot({ path: join(OUT_DIR, 'activity-feed.png') });

    await page.setContent(htmlShell('TestProgress', `<div class="card">${progressHtml}</div>`));
    await page.locator('.card').first().screenshot({ path: join(OUT_DIR, 'test-progress.png') });
  } finally {
    await browser.close();
    rmSync(tmpDir, { recursive: true, force: true });
  }
  console.log('Screenshots written to', OUT_DIR);
}

await main();
