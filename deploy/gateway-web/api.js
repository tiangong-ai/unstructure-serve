const routes = {parse: 'mineru', 'two-stage': 'two_stage', images: 'mineru_with_images'};
export const isId = value => /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value);

const messages = {
  401: 'API Key 无效或已过期，请重新连接。',
  403: '该密钥未获准使用此模式或队列，请调整设置。',
  404: '未找到任务，请核对任务 ID 和项目密钥。',
  409: '任务状态或提交参数冲突，请检查原任务。',
  410: '任务已过期，请检查本地归档。',
  411: '网关未收到文件长度，请重新选择文件。',
  413: '文件超过该密钥的上传限额。',
  415: '不支持此文件格式。',
  422: '文件或参数无效，请检查后重试。',
  429: '在途任务已达上限，请稍后再试。',
  503: '服务暂未就绪，请稍后重试。',
};

export function gateway(token) {
  const session = new AbortController();
  async function request(path, {body, key, download = false} = {}) {
    const headers = {Authorization: 'Bearer ' + token};
    if (key) headers['Idempotency-Key'] = key;
    const timeout = AbortSignal.timeout(body || download ? 600000 : 20000);
    const response = await fetch(path, {
      method: body ? 'POST' : 'GET', headers, body, cache: 'no-store',
      credentials: 'omit', mode: 'same-origin', redirect: 'error',
      signal: AbortSignal.any([session.signal, timeout])
    });
    if (!response.ok) {
      const code = response.status;
      const reason = messages[code] || '请求失败，请稍后重试。';
      throw Object.assign(new Error(reason), {code});
    }
    return download ? response.blob() : response.json();
  }
  return {
    close: () => session.abort(),
    ready: () => request('/ready'),
    receipt: job => request('/receipts/' + job.mode, {key: job.key}),
    status: id => request('/tasks/' + id + '/status'),
    result: id => request('/tasks/' + id + '/result', {download: true}),
    submit(job) {
      const body = new FormData();
      body.set('file', job.file);
      body.set('tier', job.tier);
      body.set('priority', job.priority);
      let path = '/' + routes[job.mode] + '/task';
      if (job.mode === 'two-stage') {
        body.set('chunk_type', 'true');
        body.set('return_txt', 'false');
      } else {
        path += '?chunk_type=true&return_txt=false';
      }
      return request(path, {body, key: job.key});
    }
  };
}

export const example = `set -e
BASE=${location.origin}
read -rsp 'API Key ' TOKEN
echo
api() {
  printf 'Authorization: Bearer %s\\n' "$TOKEN" |
    curl -q -fsS -H @- "$@"
}
api "$BASE/ready"
KEY=$(python3 -c 'import uuid; print(uuid.uuid4())')
echo "Idempotency-Key $KEY"
ID=$(api "$BASE/mineru/task?chunk_type=true&return_txt=false" \\
  -H "Idempotency-Key: $KEY" -F file=@sample.pdf \\
  -F tier=advanced -F priority=normal | jq -er .task_id)
echo "Task ID $ID"
while true; do
  STATE=$(api "$BASE/tasks/$ID/status" | jq -er .state)
  case "$STATE" in
    SUCCESS) api "$BASE/tasks/$ID/result" -o "$ID.json.part" &&
             mv "$ID.json.part" "$ID.json"; break ;;
    PENDING|STARTED) sleep 3 ;;
    *) echo "$STATE"; break ;;
  esac
done
unset TOKEN`;
