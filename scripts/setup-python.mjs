import fs from 'fs';
import os from 'os';
import path from 'path';
import zlib from 'zlib';
import {execFileSync} from 'child_process';
import {fileURLToPath} from 'url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.dirname(__dirname);
const AUTOSHOPS_DIR = path.join(ROOT, 'autoshops');
const VENV_DIR = path.join(AUTOSHOPS_DIR, '.venv');
const IS_WIN = process.platform === 'win32';
const PY_BIN = path.join(VENV_DIR, IS_WIN ? 'Scripts' : 'bin', IS_WIN ? 'python.exe' : 'python');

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

function checkMods(pyPath, includeOptional = false) {
  try {
    if (!pyPath) return false;
    if (path.isAbsolute(pyPath) && !fs.existsSync(pyPath)) return false;
    const stmt = includeOptional
      ? 'import flask, flask_session, msgspec, psutil, requests, telegram, paramiko, cryptography'
      : 'import flask, flask_session, msgspec, psutil, requests, telegram';
    execFileSync(pyPath, ['-c', stmt], {
      stdio: 'ignore',
      timeout: 8000,
    });
    return true;
  } catch {
    return false;
  }
}

function ensureMissingPkgs(pyPath) {
  try {
    execFileSync(
      pyPath,
      ['-m', 'pip', 'install', '--no-cache-dir', '--prefer-binary', ...CORE_PACKAGES],
      {stdio: 'inherit', timeout: 240000},
    );
    return checkMods(pyPath, true);
  } catch {
    return false;
  }
}

function untarGzBinary(buf, targetNames, outDir) {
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

function uvDownloadUrl() {
  const arch = process.arch === 'arm64' ? 'aarch64' : 'x86_64';
  if (process.platform === 'linux') {
    return `https://github.com/astral-sh/uv/releases/latest/download/uv-${arch}-unknown-linux-musl.tar.gz`;
  }
  if (process.platform === 'darwin') {
    return `https://github.com/astral-sh/uv/releases/latest/download/uv-${arch}-apple-darwin.tar.gz`;
  }
  return null;
}

async function setupViaUv(venvDir) {
  const url = uvDownloadUrl();
  if (!url) return false;
  const uvDir = path.join(os.tmpdir(), `autostore-uv-${process.pid}`);
  const uvBin = path.join(uvDir, 'uv');
  const uvPyDir = path.join(path.dirname(venvDir), '.uv-python');
  const uvCache = path.join(os.tmpdir(), 'autostore-uv-cache');
  const resp = await fetch(url);
  if (!resp.ok) throw new Error(`uv download HTTP ${resp.status}`);
  untarGzBinary(Buffer.from(await resp.arrayBuffer()), ['uv', 'uvx'], uvDir);
  if (!fs.existsSync(uvBin)) throw new Error('uv binary missing after extract');
  const env = {...process.env, UV_PYTHON_INSTALL_DIR: uvPyDir, UV_CACHE_DIR: uvCache};
  execFileSync(uvBin, ['venv', '--python', '3.11', '--clear', venvDir], {stdio: 'inherit', env, timeout: 120000});
  execFileSync(uvBin, ['pip', 'install', '--python', PY_BIN, ...CORE_PACKAGES], {
    stdio: 'inherit',
    env,
    timeout: 180000,
  });
  return checkMods(PY_BIN, true);
}

async function main() {
  const candidates = [
    (process.env.PYTHON_BIN || '').trim(),
    PY_BIN,
    '/opt/venv/bin/python',
    'python3',
    'python',
  ].filter(Boolean);

  for (const c of candidates) {
    if (checkMods(c, true)) {
      console.log(`[setup-python] Python runtime ready: ${c}`);
      return;
    }
    if (checkMods(c, false)) {
      console.log(`[setup-python] Updating Python runtime packages in ${c}...`);
      if (ensureMissingPkgs(c)) {
        console.log(`[setup-python] Python runtime updated & ready: ${c}`);
        return;
      }
    }
  }

  try {
    fs.accessSync(AUTOSHOPS_DIR, fs.constants.W_OK);
  } catch {
    console.log('[setup-python] autoshops dir not writable at build time; runtime fallback will handle setup.');
    return;
  }

  console.log(`[setup-python] Provisioning Python runtime at ${VENV_DIR}...`);
  if (await setupViaUv(VENV_DIR)) {
    console.log('[setup-python] Build-time Python dependencies installed.');
    return;
  }

  const hostPy = fs.existsSync('/usr/bin/python3') ? '/usr/bin/python3' : 'python3';
  try {
    execFileSync(hostPy, ['-m', 'venv', '--clear', VENV_DIR], {stdio: 'inherit', timeout: 60000});
  } catch {
    execFileSync(hostPy, ['-m', 'venv', '--without-pip', '--clear', VENV_DIR], {stdio: 'inherit', timeout: 45000});
  }
  const reqFile = path.join(AUTOSHOPS_DIR, 'requirements.txt');
  execFileSync(PY_BIN, ['-m', 'pip', 'install', '--no-cache-dir', '--prefer-binary', '-r', reqFile], {
    stdio: 'inherit',
    timeout: 240000,
  });
  console.log('[setup-python] Build-time Python dependencies installed.');
}

main().catch((err) => {
  console.warn('[setup-python] Warning (will retry at runtime):', err instanceof Error ? err.message : err);
  process.exit(0);
});
