import express from 'express';
import http from 'http';
import net from 'net';
import fs from 'fs';
import os from 'os';
import path from 'path';
import zlib from 'zlib';
import {spawn} from 'child_process';
import type {ChildProcess} from 'child_process';
import {fileURLToPath} from 'url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const AUTOSHOPS_DIR = path.join(__dirname, 'autoshops');
const IS_WIN = process.platform === 'win32';
const PORT = Number(process.env.PORT) || 3000;
const RAW_FLASK_PORT = Number(process.env.AUTOSTORE_WEB_PORT) || 8091;
const FLASK_PORT = RAW_FLASK_PORT === PORT ? (PORT === 8091 ? 8092 : 8091) : RAW_FLASK_PORT;
const FLASK_HOST = '127.0.0.1';

const CORE_PACKAGES = [
  'flask==3.1.0',
  'flask-session==0.8.0',
  'msgspec==0.22.0',
  'psutil==6.1.0',
  'requests==2.32.3',
  'PySocks==1.7.1',
  'cryptography==44.0.0',
  'paramiko==3.5.1',
  'mysql-connector-python==9.3.0',
  'python-telegram-bot[job-queue]==21.10',
];

let pythonProc: ChildProcess | null = null;
let shuttingDown = false;
let resolvedPython: string | null = null;
let startInFlight: Promise<void> | null = null;
let optionalDepsStarted = false;
let uvBinaryPath: string | null = null;
let bootPhase: 'starting' | 'bootstrapping' | 'launching' | 'ready' | 'error' = 'starting';
let bootDetail = 'Initializing AutoStore runtime...';
let lastFlaskError = '';

function canWriteDir(dirPath: string): boolean {
  try {
    fs.accessSync(dirPath, fs.constants.W_OK);
    return true;
  } catch {
    return false;
  }
}

function copyTreeIfMissing(src: string, dst: string) {
  if (!fs.existsSync(src)) return;
  fs.mkdirSync(dst, {recursive: true});
  for (const entry of fs.readdirSync(src, {withFileTypes: true})) {
    if (['bot.pid', 'bot.lock', 'bot.started_at', '.deps_installed'].includes(entry.name)) {
      continue;
    }
    const s = path.join(src, entry.name);
    const d = path.join(dst, entry.name);
    try {
      if (entry.isDirectory()) {
        copyTreeIfMissing(s, d);
      } else if (!fs.existsSync(d)) {
        fs.copyFileSync(s, d);
      }
    } catch {
      // ignore unreadable entry
    }
  }
}

function resolveWritableDataDir(): string {
  const explicit = (process.env.AUTOSTORE_DATA_DIR || '').trim();
  if (explicit) return explicit;
  const localData = path.join(AUTOSHOPS_DIR, 'data');
  try {
    fs.mkdirSync(localData, {recursive: true});
    if (canWriteDir(localData)) {
      const testFile = path.join(localData, '.write_probe');
      fs.writeFileSync(testFile, 'ok');
      fs.unlinkSync(testFile);
      return localData;
    }
  } catch {
    // Fall back to OS temp directory when container filesystem is read-only/non-root
  }
  const tmpData = path.join(os.tmpdir(), 'autostore-data');
  try {
    copyTreeIfMissing(localData, tmpData);
  } catch {
    fs.mkdirSync(tmpData, {recursive: true});
  }
  console.log(`[proxy] Using writable data directory: ${tmpData}`);
  return tmpData;
}

function runCommand(
  cmd: string,
  args: string[],
  opts: {timeoutMs?: number; quiet?: boolean; env?: NodeJS.ProcessEnv} = {},
): Promise<{code: number; stdout: string; stderr: string}> {
  return new Promise((resolve) => {
    const child = spawn(cmd, args, {
      env: opts.env || process.env,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stdout = '';
    let stderr = '';
    let done = false;
    const timer = opts.timeoutMs
      ? setTimeout(() => {
          if (!done) {
            done = true;
            try { child.kill('SIGKILL'); } catch {}
            resolve({code: 124, stdout, stderr: stderr + '\nTimed out'});
          }
        }, opts.timeoutMs)
      : null;

    child.stdout?.on('data', (c: Buffer) => {
      const s = c.toString();
      stdout += s;
      if (!opts.quiet) process.stdout.write(`[py-setup] ${s}`);
    });
    child.stderr?.on('data', (c: Buffer) => {
      const s = c.toString();
      stderr += s;
      if (!opts.quiet) process.stderr.write(`[py-setup] ${s}`);
    });
    child.on('error', (err) => {
      if (done) return;
      done = true;
      if (timer) clearTimeout(timer);
      resolve({code: 127, stdout, stderr: err.message});
    });
    child.on('close', (code) => {
      if (done) return;
      done = true;
      if (timer) clearTimeout(timer);
      resolve({code: code ?? 1, stdout, stderr});
    });
  });
}

async function hasCoreMods(pyPath: string): Promise<boolean> {
  if (!pyPath) return false;
  if (path.isAbsolute(pyPath) && !fs.existsSync(pyPath)) return false;
  const r = await runCommand(
    pyPath,
    ['-c', 'import flask, flask_session, msgspec, psutil, requests, telegram'],
    {timeoutMs: 10000, quiet: true},
  );
  return r.code === 0;
}

function venvPythonPath(venvDir: string): string {
  return path.join(venvDir, IS_WIN ? 'Scripts' : 'bin', IS_WIN ? 'python.exe' : 'python');
}

function untarGzBinaries(buf: Buffer, targetNames: string[], outDir: string) {
  fs.mkdirSync(outDir, {recursive: true});
  const raw = zlib.gunzipSync(buf);
  let off = 0;
  while (off + 512 <= raw.length) {
    const hdr = raw.subarray(off, off + 512);
    off += 512;
    if (hdr.every((b) => b === 0)) break;
    const name = hdr.subarray(0, 100).toString('utf8').replace(/\0.*$/, '');
    const sizeStr = hdr.subarray(124, 136).toString('utf8').replace(/\0.*$/, '').trim();
    const size = parseInt(sizeStr || '0', 8) || 0;
    const type = String.fromCharCode(hdr[156]);
    if (name && (type === '0' || type === '\0')) {
      const base = path.basename(name);
      if (targetNames.includes(base)) {
        const dst = path.join(outDir, base);
        fs.writeFileSync(dst, raw.subarray(off, off + size), {mode: 0o755});
      }
    }
    off += Math.ceil(size / 512) * 512;
  }
}

function uvDownloadUrl(): string | null {
  const arch = process.arch === 'arm64' ? 'aarch64' : 'x86_64';
  if (process.platform === 'linux') {
    return `https://github.com/astral-sh/uv/releases/latest/download/uv-${arch}-unknown-linux-musl.tar.gz`;
  }
  if (process.platform === 'darwin') {
    return `https://github.com/astral-sh/uv/releases/latest/download/uv-${arch}-apple-darwin.tar.gz`;
  }
  return null;
}

async function ensureUvBinary(baseTmpDir: string): Promise<{uvBin: string; uvEnv: NodeJS.ProcessEnv} | null> {
  const uvDir = path.join(baseTmpDir, 'uv-bin');
  const uvBin = path.join(uvDir, IS_WIN ? 'uv.exe' : 'uv');
  const uvEnv: NodeJS.ProcessEnv = {
    ...process.env,
    UV_PYTHON_INSTALL_DIR: path.join(baseTmpDir, 'uv-python'),
    UV_CACHE_DIR: path.join(baseTmpDir, 'uv-cache'),
  };

  if (fs.existsSync(uvBin)) {
    uvBinaryPath = uvBin;
    return {uvBin, uvEnv};
  }

  const url = uvDownloadUrl();
  if (!url) return null;
  try {
    bootDetail = 'Downloading standalone Python manager...';
    console.log(`[proxy] Fetching standalone uv runtime from ${url}`);
    const resp = await fetch(url);
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status}`);
    }
    const tgzBuf = Buffer.from(await resp.arrayBuffer());
    untarGzBinaries(tgzBuf, ['uv', 'uvx'], uvDir);
    if (fs.existsSync(uvBin)) {
      uvBinaryPath = uvBin;
      return {uvBin, uvEnv};
    }
  } catch (err) {
    console.warn('[proxy] Portable uv download failed:', err instanceof Error ? err.message : err);
  }
  return null;
}

async function ensurePipInVenv(pyBin: string): Promise<boolean> {
  const pipCheck = await runCommand(pyBin, ['-m', 'pip', '--version'], {timeoutMs: 8000, quiet: true});
  if (pipCheck.code === 0) return true;

  bootDetail = 'Downloading package manager (pip)...';
  const getPip = path.join(os.tmpdir(), `autostore-get-pip-${process.pid}.py`);
  try {
    const resp = await fetch('https://bootstrap.pypa.io/get-pip.py');
    if (resp.ok) {
      fs.writeFileSync(getPip, Buffer.from(await resp.arrayBuffer()));
      const ins = await runCommand(pyBin, [getPip], {timeoutMs: 90000});
      try { fs.unlinkSync(getPip); } catch {}
      if (ins.code === 0) return true;
    }
  } catch (err) {
    console.warn('[proxy] fetch get-pip.py failed:', err instanceof Error ? err.message : err);
  }

  const dl = await runCommand('curl', ['-fsSL', 'https://bootstrap.pypa.io/get-pip.py', '-o', getPip], {
    timeoutMs: 60000,
  });
  if (dl.code === 0) {
    const ins = await runCommand(pyBin, [getPip], {timeoutMs: 90000});
    try { fs.unlinkSync(getPip); } catch {}
    return ins.code === 0;
  }
  return false;
}

function installOptionalMysqlInBackground(pyBin: string) {
  if (optionalDepsStarted) return;
  optionalDepsStarted = true;
  void (async () => {
    try {
      const checkSsh = await runCommand(pyBin, ['-c', 'import paramiko, cryptography'], {timeoutMs: 8000, quiet: true});
      const checkMysql = await runCommand(pyBin, ['-c', 'import mysql.connector'], {timeoutMs: 8000, quiet: true});
      const pkgs: string[] = [];
      if (checkSsh.code !== 0) pkgs.push('cryptography==44.0.0', 'paramiko==3.5.1');
      if (checkMysql.code !== 0) pkgs.push('mysql-connector-python==9.3.0');
      if (!pkgs.length) return;
      console.log(`[proxy] Installing missing runtime packages in background: ${pkgs.join(', ')}...`);
      await ensurePipInVenv(pyBin).catch(() => false);
      if (uvBinaryPath && fs.existsSync(uvBinaryPath)) {
        const tmpBase = path.join(os.tmpdir(), 'autostore-runtime');
        await runCommand(
          uvBinaryPath,
          ['pip', 'install', '--python', pyBin, ...pkgs],
          {
            timeoutMs: 240000,
            quiet: true,
            env: {
              ...process.env,
              UV_PYTHON_INSTALL_DIR: path.join(tmpBase, 'uv-python'),
              UV_CACHE_DIR: path.join(tmpBase, 'uv-cache'),
            },
          },
        );
      } else {
        await runCommand(
          pyBin,
          ['-m', 'pip', 'install', '--no-cache-dir', '--prefer-binary', ...pkgs],
          {timeoutMs: 240000, quiet: true},
        );
      }
    } catch {
      // optional
    }
  })();
}

async function resolvePythonBin(): Promise<string | null> {
  if (resolvedPython && (await hasCoreMods(resolvedPython))) return resolvedPython;

  const tmpRuntime = path.join(os.tmpdir(), 'autostore-runtime');
  const tmpVenv = path.join(os.tmpdir(), 'autostore-venv');
  const localVenv = path.join(AUTOSHOPS_DIR, '.venv');
  const candidates = [
    (process.env.PYTHON_BIN || '').trim(),
    venvPythonPath(localVenv),
    '/opt/venv/bin/python',
    venvPythonPath(tmpVenv),
    path.join(AUTOSHOPS_DIR, 'venv', 'bin', 'python'),
    'python3',
    'python',
  ].filter(Boolean);

  for (const cand of candidates) {
    if (await hasCoreMods(cand)) {
      resolvedPython = cand;
      installOptionalMysqlInBackground(cand);
      return cand;
    }
  }

  bootPhase = 'bootstrapping';
  bootDetail = 'Setting up portable Python runtime...';
  const targetVenv = canWriteDir(AUTOSHOPS_DIR) ? localVenv : tmpVenv;
  const pyBin = venvPythonPath(targetVenv);

  try {
    // Primary path: standalone uv + portable CPython 3.11 (works even when system python3 is absent!)
    const uv = await ensureUvBinary(tmpRuntime);
    if (uv) {
      bootDetail = 'Provisioning Python 3.11 runtime...';
      const venvRes = await runCommand(
        uv.uvBin,
        ['venv', '--python', '3.11', '--clear', targetVenv],
        {timeoutMs: 120000, env: uv.uvEnv},
      );
      if (venvRes.code === 0 && fs.existsSync(pyBin)) {
        bootDetail = 'Installing AutoStore core runtime packages...';
        const pipRes = await runCommand(
          uv.uvBin,
          ['pip', 'install', '--python', pyBin, ...CORE_PACKAGES],
          {timeoutMs: 180000, env: uv.uvEnv},
        );
        if (pipRes.code === 0 && (await hasCoreMods(pyBin))) {
          console.log('[proxy] Standalone Python runtime ready via uv.');
          resolvedPython = pyBin;
          installOptionalMysqlInBackground(pyBin);
          return pyBin;
        }
      }
    }

    // Secondary fallback: system python3/python if present
    bootDetail = 'Falling back to system Python environment...';
    const hostPyCandidates = ['/usr/bin/python3', '/usr/local/bin/python3', 'python3', 'python'];
    let hostPy: string | null = null;
    for (const hp of hostPyCandidates) {
      const probe = await runCommand(hp, ['-c', 'import sys; print(sys.version)'], {timeoutMs: 5000, quiet: true});
      if (probe.code === 0) {
        hostPy = hp;
        break;
      }
    }

    if (!hostPy) {
      bootPhase = 'error';
      bootDetail = 'Python runtime unavailable (no system python3 and standalone setup failed).';
      return null;
    }

    const vCheck = await runCommand(pyBin, ['-c', 'import sys; print(sys.version)'], {
      timeoutMs: 6000,
      quiet: true,
    });
    if (vCheck.code !== 0) {
      const v1 = await runCommand(hostPy, ['-m', 'venv', '--clear', targetVenv], {timeoutMs: 60000});
      if (v1.code !== 0) {
        const v2 = await runCommand(hostPy, ['-m', 'venv', '--without-pip', '--clear', targetVenv], {
          timeoutMs: 45000,
        });
        if (v2.code !== 0) {
          bootPhase = 'error';
          bootDetail = `Python venv creation failed: ${(v2.stderr || v1.stderr || 'unknown error').trim().slice(-180)}`;
          return null;
        }
      }
    }

    const hasPip = await ensurePipInVenv(pyBin);
    if (!hasPip) {
      bootPhase = 'error';
      bootDetail = 'Unable to install Python pip.';
      return null;
    }

    bootDetail = 'Installing core web & bot packages...';
    const pipRes = await runCommand(
      pyBin,
      ['-m', 'pip', 'install', '--no-cache-dir', '--prefer-binary', ...CORE_PACKAGES],
      {timeoutMs: 240000},
    );

    if (await hasCoreMods(pyBin)) {
      console.log('[proxy] Core Python runtime ready.');
      resolvedPython = pyBin;
      installOptionalMysqlInBackground(pyBin);
      return pyBin;
    }

    const errTail = (pipRes.stderr || pipRes.stdout || '').trim().split('\n').slice(-2).join(' ');
    bootPhase = 'error';
    bootDetail = `Python setup error (exit ${pipRes.code}): ${errTail || 'package install failed'}`.slice(0, 220);
    return null;
  } catch (err) {
    bootPhase = 'error';
    bootDetail = err instanceof Error ? err.message : String(err);
    console.error('[proxy] Python runtime bootstrap failed:', bootDetail);
    return null;
  }
}

function isPortOpen(host: string, port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = net.createConnection({host, port, timeout: 500});
    socket.on('connect', () => {
      socket.destroy();
      resolve(true);
    });
    socket.on('error', () => {
      socket.destroy();
      resolve(false);
    });
    socket.on('timeout', () => {
      socket.destroy();
      resolve(false);
    });
  });
}

async function waitForFlask(timeoutMs = 15000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await isPortOpen(FLASK_HOST, FLASK_PORT)) {
      bootPhase = 'ready';
      bootDetail = 'Backend ready';
      return true;
    }
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

async function startFlaskServer(): Promise<void> {
  if (startInFlight) return startInFlight;
  startInFlight = (async () => {
    try {
      if (await isPortOpen(FLASK_HOST, FLASK_PORT)) {
        bootPhase = 'ready';
        bootDetail = 'Backend ready';
        console.log(`[proxy] Flask already listening on ${FLASK_HOST}:${FLASK_PORT}`);
        return;
      }

      const pyBin = await resolvePythonBin();
      if (!pyBin) {
        console.error('[proxy] Python runtime unavailable:', bootDetail);
        if (!shuttingDown) {
          setTimeout(() => { void startFlaskServer(); }, 10000);
        }
        return;
      }

      if (pythonProc && !pythonProc.killed) {
        await waitForFlask(10000);
        return;
      }

      bootPhase = 'launching';
      bootDetail = 'Starting AutoStore web backend...';
      lastFlaskError = '';
      const dataDir = resolveWritableDataDir();
      const pyBinDir = path.isAbsolute(pyBin) ? path.dirname(pyBin) : '';
      const childPath = pyBinDir ? `${pyBinDir}${path.delimiter}${process.env.PATH || ''}` : process.env.PATH;

      console.log(`[proxy] Starting AutoStore Flask panel via ${pyBin} on port ${FLASK_PORT}`);
      const proc = spawn(pyBin, ['web_panel.py'], {
        cwd: AUTOSHOPS_DIR,
        env: {
          ...process.env,
          PATH: childPath,
          PYTHONUNBUFFERED: '1',
          AUTOSTORE_WEB_PORT: String(FLASK_PORT),
          AUTOSTORE_DATA_DIR: dataDir,
        },
        stdio: ['ignore', 'pipe', 'pipe'],
      });
      pythonProc = proc;

      proc.on('error', (err) => {
        console.error('[proxy] Failed to launch Flask:', err.message);
        bootPhase = 'error';
        bootDetail = err.message;
        if (pythonProc === proc) {
          pythonProc = null;
        }
      });

      proc.stdout?.on('data', (chunk: Buffer) => {
        process.stdout.write(`[flask] ${chunk.toString()}`);
      });
      proc.stderr?.on('data', (chunk: Buffer) => {
        const txt = chunk.toString();
        lastFlaskError = (lastFlaskError + txt).slice(-1200);
        process.stderr.write(`[flask] ${txt}`);
      });

      proc.on('exit', (code, signal) => {
        console.log(`[proxy] Flask exited (code=${code}, signal=${signal})`);
        if (pythonProc === proc) {
          pythonProc = null;
        }
        if (!shuttingDown) {
          const tail = lastFlaskError.trim().split('\n').slice(-2).join(' ');
          bootPhase = code && code !== 0 ? 'error' : 'launching';
          bootDetail = tail ? `Backend restarting: ${tail.slice(0, 180)}` : 'Restarting backend service...';
          setTimeout(() => {
            void startFlaskServer();
          }, 2500);
        }
      });

      const ready = await waitForFlask(25000);
      if (ready) {
        bootPhase = 'ready';
        bootDetail = 'Backend ready';
        console.log(`[proxy] AutoStore Flask ready on ${FLASK_HOST}:${FLASK_PORT}`);
      } else {
        console.error(`[proxy] Timed out waiting for Flask on ${FLASK_HOST}:${FLASK_PORT}`);
      }
    } finally {
      startInFlight = null;
    }
  })();
  return startInFlight;
}

function cleanup() {
  shuttingDown = true;
  if (pythonProc && !pythonProc.killed) {
    pythonProc.kill('SIGTERM');
  }
}

process.on('SIGINT', () => {
  cleanup();
  process.exit(0);
});
process.on('SIGTERM', () => {
  cleanup();
  process.exit(0);
});
process.on('exit', cleanup);

function renderStartupPage(detail: string): string {
  const safeDetail = detail.replace(/[<>&"]/g, (ch) =>
    ch === '<' ? '&lt;' : ch === '>' ? '&gt;' : ch === '&' ? '&amp;' : '&quot;',
  );
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta http-equiv="refresh" content="3">
  <title>AutoStore — Starting Up</title>
  <style>
    body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;font-family:system-ui,-apple-system,sans-serif;background:#0f0b1e;color:#f8fafc;}
    .box{max-width:440px;padding:32px;border-radius:16px;background:#191430;border:1px solid rgba(167,139,250,.22);text-align:center;box-shadow:0 18px 48px rgba(0,0,0,.4);}
    .spin{width:38px;height:38px;margin:0 auto 16px;border:3px solid rgba(167,139,250,.25);border-top-color:#8b5cf6;border-radius:50%;animation:s .8s linear infinite;}
    @keyframes s{to{transform:rotate(360deg);}}
    h1{font-size:1.1rem;margin:0 0 8px;font-weight:600;}
    p{font-size:.86rem;color:#cbd5e1;margin:0;word-break:break-word;}
  </style>
</head>
<body>
  <div class="box">
    <div class="spin"></div>
    <h1>AutoStore backend is starting up</h1>
    <p id="msg">${safeDetail}</p>
  </div>
  <script>
    (function poll(){
      fetch('/_edge_health',{cache:'no-store'}).then(function(r){return r.json();}).then(function(d){
        if(d&&d.backend==='ready'){location.reload();return;}
        if(d&&d.detail){document.getElementById('msg').textContent=d.detail;}
        setTimeout(poll,1200);
      }).catch(function(){setTimeout(poll,1500);});
    })();
  </script>
</body>
</html>`;
}

const app = express();
app.disable('x-powered-by');
app.set('trust proxy', true);

const BLOCKED_EDGE_RE = /^\/(\.git|\.env|\.secrets|server\.ts|package(-lock)?\.json|requirements\.txt|autoshops\/|dockerfile|railway\.toml|nixpacks\.toml|render\.yaml|procfile)|\.(map|py|pyc|ts|tsx|sql|bak)$/i;

app.get('/_edge_health', async (_req, res) => {
  const backendUp = await isPortOpen(FLASK_HOST, FLASK_PORT);
  if (backendUp) {
    bootPhase = 'ready';
    bootDetail = 'Backend ready';
  } else if (!startInFlight && !pythonProc && !shuttingDown) {
    void startFlaskServer();
  }
  res.status(200).json({
    ok: true,
    edge: true,
    backend: backendUp ? 'ready' : bootPhase,
    detail: bootDetail,
  });
});

app.get('/favicon.ico', (req, res, next) => {
  const candidates = [
    path.join(__dirname, 'public', 'favicon.ico'),
    path.join(__dirname, 'dist', 'favicon.ico'),
    path.join(__dirname, 'favicon.ico'),
  ];
  for (const fp of candidates) {
    if (fs.existsSync(fp)) {
      res.sendFile(fp);
      return;
    }
  }
  next();
});

function readRawBody(req: express.Request): Promise<Buffer> {
  if (req.method === 'GET' || req.method === 'HEAD' || req.readableEnded) {
    return Promise.resolve(Buffer.alloc(0));
  }
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    req.on('data', (chunk: Buffer) => chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)));
    req.on('end', () => resolve(Buffer.concat(chunks)));
    req.on('error', reject);
  });
}

app.use(async (req, res) => {
  const reqPath = (req.path || '/').toLowerCase();
  if (BLOCKED_EDGE_RE.test(reqPath)) {
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.status(403).send('Access Denied');
    return;
  }

  const bodyPromise = readRawBody(req);

  let backendReady = await isPortOpen(FLASK_HOST, FLASK_PORT);
  if (!backendReady) {
    if (!startInFlight && !pythonProc && !shuttingDown) {
      void startFlaskServer();
    }
    if (reqPath === '/health' || reqPath === '/healthz') {
      res.status(200).json({ok: true, edge: true, backend: bootPhase});
      return;
    }
    const waitMs = reqPath.startsWith('/admin/api/') || reqPath.startsWith('/store/api/') ? 8000 : 12000;
    backendReady = await waitForFlask(waitMs);
    if (!backendReady) {
      res.setHeader('Retry-After', '2');
      res.setHeader('Cache-Control', 'no-store');
      const acceptsHtml = String(req.headers.accept || '').includes('text/html') || req.method === 'GET';
      if (acceptsHtml && !reqPath.startsWith('/admin/api/') && !reqPath.startsWith('/store/api/') && !reqPath.startsWith('/public/api/')) {
        res.status(503).type('html').send(renderStartupPage(bootDetail));
      } else {
        res.status(503).json({ok: false, starting: true, error: bootDetail});
      }
      return;
    }
  }

  let bodyBuf: Buffer;
  try {
    bodyBuf = await bodyPromise;
  } catch {
    if (!res.headersSent) res.status(400).send('Invalid request stream');
    return;
  }

  const rawProto = String(req.headers['x-forwarded-proto'] || '').toLowerCase();
  const isLocalHost = /^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$/i.test(String(req.headers.host || ''));
  const isHttpsPlatform =
    rawProto.includes('https') ||
    (!isLocalHost && (
      Boolean(process.env.APP_URL?.startsWith('https://')) ||
      Boolean(process.env.RAILWAY_PUBLIC_DOMAIN) ||
      Boolean(process.env.RENDER_EXTERNAL_URL)
    ));
  const forwardedProto = isHttpsPlatform ? 'https' : req.protocol || 'http';
  const forwardedHost =
    (req.headers['x-forwarded-host'] as string | undefined) ||
    req.headers.host ||
    `localhost:${PORT}`;

  const headers: http.OutgoingHttpHeaders = {
    ...req.headers,
    host: forwardedHost,
    'x-forwarded-host': forwardedHost,
    'x-forwarded-proto': forwardedProto,
    'x-forwarded-for': req.ip || req.socket.remoteAddress || '127.0.0.1',
  };
  if (bodyBuf.length > 0) {
    headers['content-length'] = String(bodyBuf.length);
    delete headers['transfer-encoding'];
  }

  const proxyReq = http.request(
    {
      hostname: FLASK_HOST,
      port: FLASK_PORT,
      path: req.originalUrl,
      method: req.method,
      headers,
      timeout: 115000,
    },
    (proxyRes) => {
      const cleanHeaders: http.IncomingHttpHeaders = {...proxyRes.headers};
      delete cleanHeaders['server'];
      delete cleanHeaders['x-powered-by'];
      res.writeHead(proxyRes.statusCode || 502, cleanHeaders);
      proxyRes.pipe(res);
    },
  );

  proxyReq.on('timeout', () => {
    proxyReq.destroy(new Error('Upstream timeout'));
  });

  proxyReq.on('error', (err) => {
    console.error('[proxy] Upstream error:', err.message);
    if (!res.headersSent) {
      res.setHeader('Retry-After', '2');
      res.setHeader('Cache-Control', 'no-store');
      const acceptsHtml = String(req.headers.accept || '').includes('text/html') && !reqPath.includes('/api/');
      if (acceptsHtml) {
        res.status(503).type('html').send(renderStartupPage(bootDetail));
      } else {
        res.status(502).json({ok: false, starting: true, error: 'Backend reconnecting. Please retry.'});
      }
    } else {
      res.end();
    }
  });

  if (bodyBuf.length > 0) {
    proxyReq.write(bodyBuf);
  }
  proxyReq.end();
});

const server = app.listen(PORT, '0.0.0.0', () => {
  console.log(`[proxy] Listening on http://0.0.0.0:${PORT} -> http://${FLASK_HOST}:${FLASK_PORT}`);
  void startFlaskServer();
});

server.keepAliveTimeout = 65000;
server.headersTimeout = 66000;
server.requestTimeout = 120000;

let consecutiveHealthFails = 0;
setInterval(async () => {
  if (shuttingDown || startInFlight) return;
  try {
    const resp = await fetch(`http://${FLASK_HOST}:${FLASK_PORT}/health`, {
      signal: AbortSignal.timeout(4000),
    });
    if (resp.ok) {
      consecutiveHealthFails = 0;
      bootPhase = 'ready';
      bootDetail = 'Backend ready';
      return;
    }
    consecutiveHealthFails += 1;
  } catch {
    consecutiveHealthFails += 1;
  }
  if (consecutiveHealthFails >= 3) {
    console.warn('[watchdog] Backend unresponsive — restarting Flask worker for 24/7 uptime');
    consecutiveHealthFails = 0;
    if (pythonProc && !pythonProc.killed) {
      try { pythonProc.kill('SIGKILL'); } catch {}
      pythonProc = null;
    }
    void startFlaskServer();
  }
}, 20000);

process.on('uncaughtException', (err) => {
  console.error('[proxy] Uncaught exception (recovered):', err);
});

process.on('unhandledRejection', (reason) => {
  console.error('[proxy] Unhandled rejection (recovered):', reason);
});

server.on('error', (err) => {
  console.error('[proxy] Server error:', err);
});

