/**
 * Headless-Edge screenshots of the StoryCast teacher UI (CDP over the built-in
 * WebSocket in Node 22+).  Serves as a lightweight UI smoke test: it fails if the
 * app shell or a workspace does not render.
 *
 *   node scripts/ui-shots.mjs --base-url http://127.0.0.1:8020 --book-id bk_xxx
 *
 * Writes docs/assets/{courses,workbench,characters,dialogue,metrics,interactive}.png
 */

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const args = process.argv.slice(2);
const arg = (name, fallback) => {
  const index = args.indexOf(`--${name}`);
  return index >= 0 && args[index + 1] ? args[index + 1] : fallback;
};

const BASE = arg('base-url', 'http://127.0.0.1:8020');
const OUT = path.resolve(arg('out', 'docs/assets'));
const BOOK_ID = arg('book-id', '');
const PLAYER_PREFIX = arg('player-prefix', 'player');
const PLAYER_ONLY = args.includes('--player-only');
const PORT = Number(arg('debug-port', '9333'));
const WIDTH = 1600;
const HEIGHT = 1000;

const EDGE_CANDIDATES = [
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
];

const browserPath = EDGE_CANDIDATES.find((candidate) => fs.existsSync(candidate));
if (!browserPath) {
  console.error('[FAIL] no Edge/Chrome executable found');
  process.exit(1);
}
fs.mkdirSync(OUT, { recursive: true });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function waitForDebugger() {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/json/list`);
      const targets = await response.json();
      const page = targets.find((target) => target.type === 'page');
      if (page?.webSocketDebuggerUrl) return page.webSocketDebuggerUrl;
    } catch {
      /* not up yet */
    }
    await sleep(300);
  }
  throw new Error('devtools endpoint never came up');
}

class CDP {
  constructor(socket) {
    this.socket = socket;
    this.nextId = 1;
    this.pending = new Map();
    socket.addEventListener('message', (event) => {
      const message = JSON.parse(event.data);
      if (message.id && this.pending.has(message.id)) {
        const { resolve, reject } = this.pending.get(message.id);
        this.pending.delete(message.id);
        if (message.error) reject(new Error(JSON.stringify(message.error)));
        else resolve(message.result);
      }
    });
  }

  send(method, params = {}) {
    const id = this.nextId++;
    this.socket.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject }));
  }

  async evaluate(expression) {
    const result = await this.send('Runtime.evaluate', {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || 'evaluate failed');
    return result.result?.value;
  }

  async screenshot(name) {
    const result = await this.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    const file = path.join(OUT, `${name}.png`);
    fs.writeFileSync(file, Buffer.from(result.data, 'base64'));
    console.log(`  [ok] ${name}.png (${Math.round(fs.statSync(file).size / 1024)} KB)`);
  }

  async navigate(url) {
    await this.send('Page.navigate', { url });
    await sleep(1500);
  }
}

async function waitFor(cdp, expression, { timeoutMs = 20000, label = 'condition' } = {}) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      if (await cdp.evaluate(expression)) return true;
    } catch {
      /* page may be mid-navigation */
    }
    await sleep(300);
  }
  throw new Error(`timeout waiting for ${label}`);
}

async function clickByText(cdp, text) {
  return cdp.evaluate(`(() => {
    const nodes = Array.from(document.querySelectorAll('button, a, [role="button"], .course-card__title, .book-row__title'));
    const target = nodes.find((node) => (node.textContent || '').includes(${JSON.stringify(text)}));
    if (!target) return 'not-found';
    target.click();
    return 'clicked';
  })()`);
}

async function clickSelector(cdp, selector) {
  return cdp.evaluate(`(() => {
    const node = document.querySelector(${JSON.stringify(selector)});
    if (!node) return 'not-found';
    node.click();
    return 'clicked';
  })()`);
}

async function main() {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'storycast-shots-'));
  const browser = spawn(
    browserPath,
    [
      '--headless=new',
      '--disable-gpu',
      '--hide-scrollbars',
      '--no-first-run',
      '--no-default-browser-check',
      `--remote-debugging-port=${PORT}`,
      `--user-data-dir=${profile}`,
      `--window-size=${WIDTH},${HEIGHT}`,
      'about:blank',
    ],
    { stdio: 'ignore' },
  );

  try {
    const wsUrl = await waitForDebugger();
    const socket = new WebSocket(wsUrl);
    await new Promise((resolve, reject) => {
      socket.addEventListener('open', resolve, { once: true });
      socket.addEventListener('error', reject, { once: true });
    });
    const cdp = new CDP(socket);
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: WIDTH,
      height: HEIGHT,
      deviceScaleFactor: 1,
      mobile: false,
    });

    // --- course library -----------------------------------------------------
    await cdp.navigate(`${BASE}/?v=1`);
    const title = await cdp.evaluate('document.title');
    try {
      await waitFor(cdp, "document.body.innerText.includes('课程库')", { label: 'react app shell' });
    } catch (error) {
      const text = await cdp.evaluate('(document.body.innerText || "").slice(0, 400)');
      throw new Error(`${error.message} (title=${title}, body=${JSON.stringify(text)})`);
    }
    console.log('  [ok] app shell rendered');

    if (PLAYER_ONLY && BOOK_ID) {
      await cdp.evaluate(
        `localStorage.setItem('storycast.active_book_id', ${JSON.stringify(BOOK_ID)});
         localStorage.setItem('storycast.workspace', 'workbench');
         location.reload();`,
      );
      await waitFor(cdp, "document.body.innerText.includes('故事生成')", { label: 'workbench (player-only)' });
      await sleep(1400);
      const opened = await clickSelector(cdp, '[data-testid="open-story-player"]');
      if (opened !== 'clicked') throw new Error('animated story player button not found');
      await waitFor(cdp, "document.querySelector('[data-testid=\"story-player\"]') !== null", { label: 'story player' });
      await sleep(1800);
      await cdp.screenshot(`${PLAYER_PREFIX}-block-1`);
      await sleep(2600);
      await cdp.screenshot(`${PLAYER_PREFIX}-block-1-later`);
      const fourth = await clickSelector(cdp, '[data-block-index="3"]');
      if (fourth === 'clicked') {
        await sleep(1800);
        await cdp.screenshot(`${PLAYER_PREFIX}-block-4`);
      }
      // 页面动效：在第 1 节上点「让本页动起来」，等待 3-5s 无声循环视频生成后截图
      await clickSelector(cdp, '[data-block-index="0"]');
      await sleep(800);
      const animate = await clickSelector(cdp, '[data-testid="animate-page"]');
      if (animate === 'clicked') {
        await sleep(9000);
        await cdp.screenshot(`${PLAYER_PREFIX}-video`);
      }
      // 角色舞台：回到第 1 节，点一下抠图角色，让它用自己的音色说话
      await clickSelector(cdp, '[data-block-index="0"]');
      await sleep(900);
      const sprite = await clickSelector(cdp, '[data-testid="stage-character-0"]');
      if (sprite === 'clicked') {
        await sleep(2600);
        await cdp.screenshot(`${PLAYER_PREFIX}-stage`);
      }
      const voiceShot = await clickSelector(cdp, '[data-testid="voice-picker"] select');
      if (voiceShot === 'clicked') await sleep(400);
      await cdp.screenshot(`${PLAYER_PREFIX}-voice-picker`);
      const panel = await clickSelector(cdp, '[data-testid="open-voice-panel"]');
      if (panel === 'clicked') {
        await sleep(600);
        await cdp.screenshot(`${PLAYER_PREFIX}-voices`);
      }
      await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
      await sleep(600);
      console.log('\nplayer-only screenshots complete ->', OUT);
      return 0;
    }

    if (BOOK_ID) {
      // expand the 秋天的颜色 course card so books are visible
      await clickByText(cdp, '秋天的颜色');
      await sleep(900);
    }
    await cdp.screenshot('courses');

    // --- workbench (restore active book through localStorage) --------------
    if (BOOK_ID) {
      await cdp.evaluate(
        `localStorage.setItem('storycast.active_book_id', ${JSON.stringify(BOOK_ID)});
         localStorage.setItem('storycast.workspace', 'workbench');
         location.reload();`,
      );
      await waitFor(cdp, "document.body.innerText.includes('故事生成')", { label: 'workbench' });
      await sleep(1500);
      await cdp.screenshot('workbench');

      // --- animated story player (Motion, one block per page) --------------
      const player = await clickSelector(cdp, '[data-testid="open-story-player"]');
      if (player === 'clicked') {
        await waitFor(cdp, "document.querySelector('[data-testid=\"story-player\"]') !== null", { label: 'story player' });
        await sleep(1500);
        await cdp.screenshot(`${PLAYER_PREFIX}-block-1`);
        await sleep(2600);
        await cdp.screenshot(`${PLAYER_PREFIX}-block-1-later`);
        const block4 = await clickSelector(cdp, '[data-block-index="3"]');
        if (block4 === 'clicked') {
          await sleep(1800);
          await cdp.screenshot(`${PLAYER_PREFIX}-block-4`);
        }
        await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
        await sleep(700);
      } else {
        console.log('  [warn] animated story player button not found (skipped player screenshots)');
      }

      // interactive sandbox preview modal
      const preview = await clickByText(cdp, '沙箱预览');
      if (preview === 'clicked') {
        await sleep(1600);
        await cdp.screenshot('interactive');
        await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
        await sleep(600);
      } else {
        console.log('  [warn] interactive preview button not found (skipped interactive.png)');
      }

      // --- characters ------------------------------------------------------
      await cdp.evaluate("localStorage.setItem('storycast.workspace', 'characters'); location.reload();");
      await waitFor(cdp, "document.body.innerText.includes('角色工坊')", { label: 'character studio' });
      await sleep(2000);
      await cdp.screenshot('characters');

      // --- dialogue stage --------------------------------------------------
      await cdp.evaluate("localStorage.setItem('storycast.workspace', 'dialogue'); location.reload();");
      await waitFor(cdp, "document.body.innerText.includes('对话舞台')", { label: 'dialogue stage' });
      await sleep(1800);
      const session = await clickByText(cdp, '投屏对话');
      if (session === 'clicked') await sleep(2200);
      await cdp.screenshot('dialogue');
      const projector = await clickByText(cdp, '投屏模式');
      if (projector === 'clicked') {
        await sleep(1200);
        await cdp.screenshot('dialogue-projector');
        await cdp.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
      }
    }

    // --- quality board ------------------------------------------------------
    await cdp.evaluate("localStorage.setItem('storycast.workspace', 'quality'); location.reload();");
    await waitFor(cdp, "document.body.innerText.includes('质量看板')", { label: 'quality board' });
    await sleep(2500);
    await cdp.screenshot('metrics');

    console.log('\nUI screenshots complete ->', OUT);
    return 0;
  } finally {
    browser.kill('SIGKILL');
    await sleep(400);
    fs.rmSync(profile, { recursive: true, force: true });
  }
}

main()
  .then((code) => process.exit(code))
  .catch((error) => {
    console.error('[FAIL]', error?.message ?? error);
    process.exit(1);
  });
