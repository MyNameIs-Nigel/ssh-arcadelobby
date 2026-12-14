// Record a development SSH PTY, render asciicast v2 recordings and ANSI goldens
// in xterm.js, and compose social-preview cards from those renders.
import {constants} from 'node:fs';
import {access, readFile, writeFile, mkdtemp, mkdir, rm, stat} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join, extname, dirname, isAbsolute, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {execFileSync} from 'node:child_process';
import {once} from 'node:events';
import {setTimeout as sleep} from 'node:timers/promises';
import {chromium} from 'playwright-core';
import ssh2 from 'ssh2';

const require = createRequire(import.meta.url);
const here = dirname(fileURLToPath(import.meta.url));
const [mode, ...args] = process.argv.slice(2);
const help = `node tui.mjs record PORT DEV_KEY SCENE.json OUTPUT.cast
node tui.mjs render INPUT.cast OUTPUT.png|OUTPUT.gif [FPS] [FROM] [TO]
node tui.mjs golden INPUT.ans COLSxROWS OUTPUT.png
node tui.mjs card CARD.json OUTPUT.png
node tui.mjs media MEDIA.json`;

// The terminal font ships with the tools, so every machine renders the same
// glyphs. Emoji still come from the system's colour emoji font.
let fontCSS;
async function fonts() {
  if (fontCSS) return fontCSS;
  const dir = join(dirname(require.resolve('dejavu-fonts-ttf/package.json')), 'ttf');
  const faces = [['', 'normal', 'normal'], ['-Bold', 'bold', 'normal'],
    ['-Oblique', 'normal', 'italic'], ['-BoldOblique', 'bold', 'italic']];
  fontCSS = (await Promise.all(faces.map(async ([suffix, weight, style]) => {
    const data = (await readFile(join(dir, `DejaVuSansMono${suffix}.ttf`))).toString('base64');
    return `@font-face{font-family:"DejaVu Sans Mono";font-weight:${weight};font-style:${style};` +
      `src:url(data:font/ttf;base64,${data}) format("truetype")}`;
  }))).join('\n');
  return fontCSS;
}

async function terminal(cols, rows, {onInput = () => {}, scale = 1, background} = {}) {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM});
  try {
    const page = await browser.newPage({viewport: {width: 3200, height: 1800}, deviceScaleFactor: scale});
    await page.setContent(`<style>${await fonts()}
      body{margin:0;background:#000}#term{display:inline-block}</style><div id="term"></div>`);
    await page.addScriptTag({path: require.resolve('@xterm/xterm')});
    await page.addScriptTag({path: require.resolve('@xterm/addon-unicode11')});
    await page.addStyleTag({path: require.resolve('@xterm/xterm/css/xterm.css')});
    await page.exposeFunction('sendInput', onInput);
    await page.evaluate(async ([cols, rows, background]) => {
      await Promise.all(['', 'bold ', 'italic ', 'italic bold '].map(s =>
        document.fonts.load(`${s}14px "DejaVu Sans Mono"`)));
      window.term = new Terminal({cols, rows, fontFamily: '"DejaVu Sans Mono", monospace',
        fontSize: 14, cursorBlink: false, scrollback: 0, allowProposedApi: true,
        theme: background ? {background} : {}});
      // Match the modern character widths Go's renderers use (emoji are two cells).
      term.loadAddon(new Unicode11Addon.Unicode11Addon());
      term.unicode.activeVersion = '11';
      term.open(document.querySelector('#term'));
      term.onData(data => window.sendInput(data));
    }, [cols, rows, background]);
    return {
      write: text => page.evaluate(text => new Promise(done => term.write(text, done)), text),
      text: () => page.evaluate(() => Array.from({length: term.rows}, (_, i) =>
        term.buffer.active.getLine(i + term.buffer.active.viewportY)?.translateToString(true)).join('\n')),
      screenshot: path => page.locator('.xterm-screen').screenshot({path}),
      close: () => browser.close(),
    };
  } catch (error) {
    await browser.close();
    throw error;
  }
}

async function record(port, key, scenePath, path) {
  const scene = JSON.parse(await readFile(scenePath, 'utf8'));
  const ssh = new ssh2.Client();
  const privateKey = await readFile(key);
  let channel;
  const screen = await terminal(scene.cols, scene.rows, {onInput: data => channel?.write(data)});
  const events = [];
  let writes = Promise.resolve();
  let pending = '';
  let failure;
  function paint(text) {
    const scheduled = pending.length > 0;
    pending += text;
    if (scheduled || !pending) return;
    writes = writes.then(async () => {
      const batch = pending;
      pending = '';
      await screen.write(batch);
    }).catch(error => { failure = error; });
  }
  try {
    const ready = once(ssh, 'ready');
    ssh.connect({host: '127.0.0.1', port: Number(port), username: scene.user || 'capture', privateKey});
    await ready;
    channel = await new Promise((resolve, reject) =>
      ssh.shell({term: 'xterm-256color', cols: scene.cols, rows: scene.rows}, (err, ch) =>
        err ? reject(err) : resolve(ch)));
    const start = performance.now();
    const elapsed = () => (performance.now() - start) / 1000;
    const decoder = new TextDecoder();
    let bytes = 0;
    let closed = false;
    channel.on('error', () => { closed = true; });
    ssh.on('error', () => { closed = true; });
    channel.on('close', () => { closed = true; });
    channel.on('data', chunk => {
      bytes += chunk.length;
      const text = decoder.decode(chunk, {stream: true});
      events.push([elapsed(), 'o', text]);
      paint(text);
    });
    const measurements = [];
    for (const step of scene.steps) {
      const before = bytes;
      await sleep(step.wait_ms || 0);
      const started = performance.now();
      if (step.when) {
        await writes;
        if (!new RegExp(step.when, 'mu').test(await screen.text())) continue;
      }
      if (step.send) channel.write(step.send);
      if (step.expect || step.gone) {
        const target = new RegExp(step.expect || step.gone, 'mu');
        for (;;) {
          await writes;
          if (failure) throw failure;
          const text = await screen.text();
          const match = target.exec(text);
          if (step.gone ? !match : match) {
            const result = step.gone ? {disappeared: step.gone} : {matched: match[0]};
            measurements.push({...result, elapsed_ms: Math.round(performance.now() - started),
              bytes_received: bytes - before});
            break;
          }
          if (closed || performance.now() - started >= (step.timeout_ms || 10000))
            throw new Error(`Timed out or disconnected waiting for ${JSON.stringify(step)}. Last screen:\n${text}`);
          await sleep(10);
        }
      } else {
        measurements.push({wait_ms: step.wait_ms || 0, bytes_received: bytes - before});
      }
    }
    channel.pause();
    const duration = elapsed();
    await writes;
    if (failure) throw failure;
    if (closed) throw new Error('SSH session closed during capture');
    const header = {version: 2, width: scene.cols, height: scene.rows, duration};
    await writeFile(path, [header, ...events].map(x => JSON.stringify(x)).join('\n') + '\n');
    console.log(JSON.stringify({bytes, seconds: header.duration, steps: measurements}));
  } finally {
    channel?.pause();
    channel?.destroy();
    ssh.destroy();
    try { await writes; } finally { await screen.close(); }
  }
}

// Only search known installation directories, or use an explicit path.
async function findFFmpeg() {
  const configured = process.env.FFMPEG;
  if (configured && !isAbsolute(configured)) throw new Error('FFMPEG must be an absolute path');
  const candidates = configured ? [configured] : [
    '/opt/homebrew/bin/ffmpeg', '/usr/local/bin/ffmpeg', '/usr/bin/ffmpeg',
  ];
  for (const candidate of candidates) {
    try {
      await access(candidate, constants.X_OK);
      return candidate;
    } catch (error) {
      if (!['ENOENT', 'EACCES'].includes(error.code)) throw error;
    }
  }
  throw new Error('FFmpeg not found. Set FFMPEG to the absolute path to its executable.');
}

// A PNG is the screen at TO (default: the end of the recording). A GIF samples
// FROM..TO at FPS frames per second and loops forever.
async function render(cast, path, fps = 8, from = 0, to = Infinity, {scale = 1, background} = {}) {
  [fps, from, to] = [Number(fps), Number(from), Number(to)];
  const [header, ...events] = (await readFile(cast, 'utf8')).trimEnd().split('\n').map(JSON.parse);
  const gif = extname(path).toLowerCase() === '.gif';
  if (!gif && extname(path).toLowerCase() !== '.png') throw new Error(help);
  if (header.version !== 2 || !(fps >= 1 && fps <= 30)) throw new Error('Expected asciicast v2 and 1–30 fps');
  const end = Math.min(to, Math.max(header.duration || 0, events.at(-1)?.[0] || 0));
  if (!(from >= 0 && from <= end)) throw new Error(`FROM must be between 0 and ${end.toFixed(2)} seconds`);
  const ffmpeg = gif ? await findFFmpeg() : null;
  const screen = await terminal(header.width, header.height, {scale, background});
  const dir = await mkdtemp(join(tmpdir(), 'arcade-frames-'));
  try {
    let cursor = 0;
    async function draw(until, image) {
      let text = '';
      while (cursor < events.length && events[cursor][0] <= until) {
        const [, type, data] = events[cursor++];
        if (type === 'o') text += data;
      }
      await screen.write(text);
      await screen.screenshot(image);
    }
    if (!gif) return await draw(end, path);
    for (let i = 0; i <= Math.ceil((end - from) * fps); i++) {
      await draw(from + i / fps, join(dir, String(i).padStart(6, '0') + '.png'));
    }
    // Terminal frames change in patches: re-encode only the changed rectangle.
    execFileSync(ffmpeg, ['-loglevel', 'error', '-y', '-framerate', String(fps),
      '-i', join(dir, '%06d.png'), '-filter_complex_threads', '1', '-filter_complex',
      'split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=diff_mode=rectangle',
      '-loop', '0', path]);
  } finally {
    await screen.close();
    await rm(dir, {recursive: true, force: true});
  }
}

function parseSize(size) {
  const match = /^(\d+)x(\d+)$/.exec(size || '');
  if (!match) throw new Error(`Expected a size like 100x38, got ${JSON.stringify(size)}`);
  return [Number(match[1]), Number(match[2])];
}

// A golden is one rendered frame: View() output with LF line endings. The
// terminal must be exactly the size the frame was rendered for.
async function golden(ansi, size, path, {scale = 1, background} = {}) {
  const [cols, rows] = parseSize(size);
  if (extname(path).toLowerCase() !== '.png') throw new Error(help);
  const screen = await terminal(cols, rows, {scale, background});
  try {
    // Place each line on its own row, so a width disagreement stays on that row.
    const lines = ansi.replace(/\r?\n$/, '').split(/\r?\n/);
    await screen.write('\x1b[?25l' + lines.map((line, i) => `\x1b[${i + 1};1H\x1b[m${line}`).join(''));
    await screen.screenshot(path);
  } finally {
    await screen.close();
  }
}

// A card is card.html filled from a JSON object, captured at GitHub's social
// preview size. Image paths are relative to base.
async function card(spec, base, path) {
  if (extname(path).toLowerCase() !== '.png') throw new Error(help);
  const image = await readFile(resolve(base, spec.screen));
  const data = {...spec, screen: `data:image/png;base64,${image.toString('base64')}`};
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 640}});
    const html = await readFile(join(here, 'card.html'), 'utf8');
    await page.setContent(html.replace('/* fonts */', await fonts()));
    await page.evaluate(async data => {
      fill(data);
      await document.fonts.ready;
      await Promise.all([...document.images].map(img => img.decode()));
    }, data);
    await page.screenshot({path});
  } finally {
    await browser.close();
  }
}

// media.json lists every still, GIF and card for one repository. Paths in it
// are relative to the repository root, two directories above the file.
async function media(manifestPath) {
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  const root = resolve(dirname(manifestPath), '..', '..');
  const at = p => resolve(root, p);
  async function done(out) {
    const {size} = await stat(at(out));
    console.log(`${out}  ${(size / 1024).toFixed(0)} KiB`);
  }
  for (const still of manifest.stills || []) {
    await mkdir(dirname(at(still.out)), {recursive: true});
    const ansi = still.ansi
      ? await readFile(at(still.ansi), 'utf8')
      : execFileSync(still.run[0], still.run.slice(1), {cwd: root, encoding: 'utf8', maxBuffer: 1 << 26});
    await golden(ansi, still.size, at(still.out), still);
    await done(still.out);
  }
  for (const clip of manifest.casts || []) {
    await mkdir(dirname(at(clip.out)), {recursive: true});
    await render(at(clip.cast), at(clip.out), clip.fps ?? 8, clip.from ?? 0, clip.to ?? Infinity, clip);
    await done(clip.out);
  }
  for (const spec of manifest.cards || []) {
    await mkdir(dirname(at(spec.out)), {recursive: true});
    await card(spec, root, at(spec.out));
    await done(spec.out);
  }
}

try {
  if (mode === 'record' && args.length === 4) await record(...args);
  else if (mode === 'render' && args.length >= 2 && args.length <= 5) await render(...args);
  else if (mode === 'golden' && args.length === 3) await golden(await readFile(args[0], 'utf8'), args[1], args[2]);
  else if (mode === 'card' && args.length === 2)
    await card(JSON.parse(await readFile(args[0], 'utf8')), dirname(resolve(args[0])), args[1]);
  else if (mode === 'media' && args.length === 1) await media(args[0]);
  else throw new Error(help);
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
