// Stable absolute paths allow PM2 resurrect from any working directory.
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../..');
const files = [
  'ecosystem.config.json', 'ecosystem.two_stage.celery.json',
  'ecosystem.celery.json', 'ecosystem.vllm.parallele.config.json',
  'ecosystem.vllm.parallel4.config.json', 'ecosystem.two_stage.parse4.json',
  'ecosystem.two_stage.flower.json', 'ecosystem.celery.flower.json',
  'ecosystem.vision_health.json', 'ecosystem.handoff_recovery.json',
];
let apps = files.flatMap(file => JSON.parse(fs.readFileSync(path.join(__dirname, file), 'utf8')).apps);
const envPath = path.join(root, '.env');
if (process.env.TIANGONG_PARSE_POOL === '1' && fs.existsSync(envPath)) {
  const raw = fs.readFileSync(envPath, 'utf8');
  if (/^\s*MINERU_PARSE_POOL_THREADS\s*=/m.test(raw)) {
    const env = require('node:util').parseEnv(raw);
    const count = Number(env.MINERU_PARSE_SLOTS);
    const threads = Number(env.MINERU_PARSE_POOL_THREADS);
    if (!Number.isInteger(count) || count < 1 || count > 24 ||
        !Number.isInteger(threads) || threads < 1 || threads > 16) {
      throw new Error('Expected 1–24 MINERU_PARSE_SLOTS and 1–16 MINERU_PARSE_POOL_THREADS');
    }
    const vlmRaw = env.MINERU_MODEL_VLM_MAX_CONCURRENCY;
    const vlmConc = vlmRaw !== undefined && vlmRaw !== '' ? Number(vlmRaw) : null;
    if (vlmConc !== null && (!Number.isInteger(vlmConc) || vlmConc < 1 || vlmConc > 32)) {
      throw new Error('Expected 1–32 MINERU_MODEL_VLM_MAX_CONCURRENCY');
    }
    const base = apps.find(app => app.name === 'celery-two-stage-parse');
    apps = apps.filter(app => !/^celery-two-stage-parse(-\d+)?$/.test(app.name));
    for (let i = 1; i <= count; i++) {
      const suffix = i === 1 ? '' : '-' + i;
      const appEnv = { ...base.env, MINERU_INTRA_OP_NUM_THREADS: String(threads), MINERU_PARSE_SLOTS: String(count) };
      if (vlmConc !== null) {
        appEnv.MINERU_MODEL_VLM_MAX_CONCURRENCY = String(vlmConc);
      }
      apps.push({
        ...base,
        name: base.name + suffix,
        args: base.args.replace('parse@%h', 'parse' + suffix + '@%h'),
        env: appEnv,
      });
    }
  }
}
module.exports = { apps: apps.map(app => ({
    ...app, cwd: root,
    script: path.resolve(root, app.script),
    interpreter: app.interpreter === 'none' ? 'none' : path.resolve(root, app.interpreter),
    out_file: path.join(root, 'output/logs', `${app.name}.log`),
    error_file: path.join(root, 'output/logs', `${app.name}.log`),
  })) };
