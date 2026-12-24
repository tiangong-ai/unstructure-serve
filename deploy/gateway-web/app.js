import {gateway, example, isId} from './api.js';

const $ = id => document.getElementById(id);
let client, selected, toastTimer, afterLogin;
const jobs = new Set();
const types = 'pdf png jpg jpeg webp bmp tif tiff doc docx docm dot dotx odt ppt pptx pptm pps ppsx pot potx odp xls xlsx xlsm xlt xltx'.split(' ');
const description = {
  parse: '提取文字、表格和公式，不生成图片描述。',
  'two-stage': '先解析文档，再分阶段生成并合并图片描述。',
  images: '解析文档并为其中的图片生成描述。'
};

function navigate() {
  const docs = location.hash === '#api';
  $('workspace').hidden = docs;
  $('docs').hidden = !docs;
  $(docs ? 'docsLink' : 'workLink').setAttribute('aria-current', 'page');
  $(docs ? 'workLink' : 'docsLink').removeAttribute('aria-current');
  scrollTo(0, 0);
}
window.onhashchange = navigate;
navigate();
$('base').textContent = location.origin;
$('example').textContent = example;
$('copyExample').onclick = () => copy(example);
$('mode').onchange = () => { $('description').textContent = description[$('mode').value]; };
$('mode').onchange();

function notify(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3200);
}
async function copy(value) {
  try {
    await navigator.clipboard.writeText(value);
    notify('已复制到剪贴板');
  } catch {
    notify('无法访问剪贴板，请手动复制');
  }
}
function warn(message = '') {
  $('warning').textContent = message;
  $('warning').hidden = !message;
}
function reason(error) {
  return error.code ? error.message : '网络中断或响应不完整，请稍后重试。';
}

// Keep the credential exclusively in the current in-memory gateway session.
for (const button of document.querySelectorAll('.close')) {
  button.onclick = () => button.closest('dialog').close();
}
function connect(next, label = '验证并连接') {
  if (client) return next?.();
  afterLogin = next;
  $('authError').textContent = '';
  $('verify').textContent = label;
  $('auth').showModal();
  $('token').focus();
}
$('access').onclick = () => client ? $('disconnect').showModal() : connect();
let pending;
$('auth').onclose = () => {
  pending?.close();
  pending = null;
  $('token').value = '';
  $('verify').disabled = false;
};
$('authForm').onsubmit = async event => {
  event.preventDefault();
  if (pending) return;
  const value = $('token').value.trim().replace(/^Bearer\s+/i, '');
  if (!/^[!-~]+$/.test(value)) {
    $('authError').textContent = '请输入有效的 API Key。';
    return;
  }
  const attempt = pending = gateway(value);
  $('authError').textContent = '';
  $('verify').disabled = true;
  try {
    const ready = await attempt.ready();
    if (attempt !== pending || !$('auth').open) return;
    if (ready.status !== 'ready') throw new Error();
    client = attempt;
    pending = null;
    $('auth').close();
    $('access').classList.add('connected');
    $('access').querySelector('span').textContent = '已连接';
    const next = afterLogin;
    afterLogin = null;
    next?.();
  } catch (error) {
    if (pending !== attempt) return;
    pending = null;
    $('authError').textContent = reason(error);
    $('verify').disabled = false;
    $('token').select();
  }
};
function clearSession() {
  client?.close();
  client = null;
  for (const job of jobs) clearTimeout(job.timer);
  jobs.clear();
  $('jobs').replaceChildren();
  $('empty').hidden = false;
  $('historyNote').hidden = true;
  $('access').classList.remove('connected');
  $('access').querySelector('span').textContent = '连接 API Key';
  $('disconnect').close();
  $('query').close();
  $('auth').close();
  $('token').value = '';
  $('taskId').value = '';
  choose([]);
}
$('logout').onclick = clearSession;
window.addEventListener('pagehide', clearSession);

const fileInput = $('file');
fileInput.accept = types.map(ext => '.' + ext).join(',');
function choose(files) {
  const file = files[0];
  selected = null;
  warn();
  if (files.length > 1) warn('每次只能上传一个文件，请重新选择。');
  else if (file) {
    if (!file.name.includes('.') || !types.includes(file.name.split('.').pop().toLowerCase())) {
      warn('不支持此文件格式，请选择 PDF、Office 文档或图片。');
    } else if (!file.size || file.size > 128 * 1024 ** 2) {
      warn('文件不能为空或超过 128 MiB。');
    } else selected = file;
  }
  fileInput.value = '';
  $('filename').textContent = selected?.name || '拖拽文件到此处';
  $('filename').title = selected?.name || '';
  $('fileinfo').textContent = selected
    ? (selected.size >= 1048576 ? (selected.size / 1048576).toFixed(2) + ' MiB' :
        Math.ceil(selected.size / 1024) + ' KiB')
    : '支持 PDF、Word、PPT、Excel 及图片';
  $('remove').hidden = !selected;
  $('pickLabel').textContent = selected ? '更换文件' : '选择文件';
}
fileInput.onchange = () => choose(fileInput.files);
$('remove').onclick = () => choose([]);
$('drop').onclick = () => fileInput.click();
window.ondragover = window.ondrop = event => event.preventDefault();
$('drop').ondragover = event => {
  event.preventDefault();
  $('drop').classList.add('over');
};
$('drop').ondragleave = () => $('drop').classList.remove('over');
$('drop').ondrop = event => {
  event.preventDefault();
  $('drop').classList.remove('over');
  choose(event.dataTransfer.files);
};

function addJob(data) {
  const row = document.createElement('div');
  row.className = 'job';
  row.innerHTML = '<div><strong></strong><button class="text"><span></span><svg><use href="#copy"/></svg></button></div>' +
    '<div><p class="status"></p><p class="detail"></p></div><div class="tools"></div>';
  const job = {...data, row, session: client};
  jobs.add(job);
  $('empty').hidden = true;
  $('historyNote').hidden = false;
  $('jobs').prepend(row);
  row.querySelector('strong').textContent = data.name || '已查询任务';
  row.querySelector('strong').title = data.name || '';
  return job;
}
function render(job, status, detail = '', label, action, error = false) {
  if (job.session !== client) return;
  const row = job.row;
  const id = row.querySelector('button.text');
  id.querySelector('span').textContent = job.id || '幂等键 ' + job.key;
  id.title = job.id ? '复制任务 ID' : '复制幂等键';
  id.onclick = () => copy(job.id || job.key);
  const state = row.querySelector('.status');
  state.textContent = status;
  state.classList.toggle('error', error);
  row.querySelector('.detail').textContent = detail;
  const tools = row.querySelector('.tools');
  tools.replaceChildren();
  if (action) {
    const btn = document.createElement('button');
    btn.textContent = label;
    btn.onclick = () => action(job);
    tools.append(btn);
  }
}
async function download(job) {
  render(job, '正在下载…');
  try {
    const blob = await job.session.result(job.id);
    if (job.session !== client) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = job.id + '.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    render(job, '解析完成', '', '下载 JSON', download);
  } catch (error) {
    render(job, '下载失败', reason(error), '重新下载', download, true);
  }
}
async function poll(job) {
  clearTimeout(job.timer);
  if (job.session !== client || job.checking) return;
  job.checking = true;
  try {
    const result = await job.session.status(job.id);
    if (job.session !== client) return;
    if (result.task_id !== job.id) throw new Error();
    if (result.state === 'SUCCESS') {
      render(job, '解析完成', '', '下载 JSON', download);
    } else if (['PENDING', 'STARTED'].includes(result.state)) {
      const progress = result.progress;
      const detail = progress?.images_total
        ? '图片 ' + progress.images_completed + ' / ' + progress.images_total : '';
      const stages = {parse: '解析中', vision: '生成图片描述', merge: '合并结果'};
      render(job, result.state === 'PENDING' ? '排队中' : stages[result.stage] || '解析中', detail);
      job.timer = setTimeout(() => poll(job), 3000);
    } else {
      render(job, result.state === 'EXPIRED' ? '结果已过期' : '解析失败',
        result.error || '', '重新查询', poll, true);
    }
  } catch (error) {
    render(job, '查询暂停', reason(error), '重新查询', poll, true);
  } finally {
    job.checking = false;
  }
}

// A lost POST response is ambiguous. Look up its receipt before offering a same-key retry.
async function submit(job, receipt = false) {
  render(job, receipt ? '正在查回执…' : '上传中…');
  try {
    const reply = await (receipt ? job.session.receipt(job) : job.session.submit(job));
    if (job.session !== client) return;
    if (!isId(reply.task_id)) throw new Error();
    job.id = reply.task_id;
    job.file = null;
    render(job, '已提交');
    poll(job);
  } catch (error) {
    if (job.session !== client) return;
    if (!receipt && (!error.code || error.code >= 500 || error.code === 408)) {
      return submit(job, true);
    }
    if (receipt && error.code !== 404) {
      render(job, '回执查询失败', reason(error), '查回执', j => submit(j, true), true);
    } else if (receipt || error.code === 429) {
      render(job, '尚未确认提交', receipt ? '未查到回执，请稍后用原键重试。' : reason(error),
        '原键重试', submit, true);
    } else {
      job.file = null;
      render(job, '提交失败', reason(error), undefined, undefined, true);
    }
  }
}
$('start').onclick = () => {
  if (!selected) {
    warn('请先选择要解析的文件。');
    $('drop').focus();
    return;
  }
  connect(() => {
    const job = addJob({
      name: selected.name, file: selected, mode: $('mode').value, tier: $('tier').value,
      priority: document.querySelector('input[name=priority]:checked').value,
      key: crypto.randomUUID()
    });
    choose([]);
    submit(job);
    $('jobs').scrollIntoView({block: 'nearest'});
  }, '验证并提交');
};
$('lookup').onclick = () => connect(() => {
  $('queryError').textContent = '';
  $('query').showModal();
  $('taskId').focus();
});
$('queryForm').onsubmit = event => {
  event.preventDefault();
  const id = $('taskId').value.trim().toLowerCase();
  if (!isId(id)) {
    $('queryError').textContent = '请填写完整的 UUID 格式任务 ID。';
    return;
  }
  const job = [...jobs].find(item => item.id === id) || addJob({id});
  $('query').close();
  $('taskId').value = '';
  $('jobs').prepend(job.row);
  poll(job);
  job.row.scrollIntoView({block: 'nearest'});
};
