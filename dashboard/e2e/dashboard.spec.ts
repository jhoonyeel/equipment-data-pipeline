import { expect, test } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { mkdtemp, mkdir, readFile, rm, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const repo = path.resolve(import.meta.dirname, '../..');
const api = 'http://127.0.0.1:18080';

test.beforeAll(async () => {
  await expect
    .poll(
      async () => {
        try {
          return (await fetch(`${api}/api/session/`)).status;
        } catch {
          return 0;
        }
      },
      { timeout: 30_000 },
    )
    .toBe(401);
});

test('잘못된 로그인은 거부하고 올바른 계정은 대시보드에 접근한다', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('비밀번호').fill('wrong-password');
  await page.getByRole('button', { name: '로그인' }).click();
  await expect(page.getByRole('alert')).toContainText('로그인 정보를 확인하세요');
  await page.getByLabel('비밀번호').fill('local-dashboard-password');
  await page.getByRole('button', { name: '로그인' }).click();
  await expect(page.getByRole('heading', { name: '장비 데이터 관리' })).toBeVisible();
  await page.getByRole('button', { name: '로그아웃' }).click();
  await expect(page.getByRole('heading', { name: '운영자 로그인' })).toBeVisible();
});

test('로그아웃 후 세션과 사용자 데이터를 지우고 다시 로그인할 때 새로 조회한다', async ({
  page,
}) => {
  await page.goto('/');
  await page.getByLabel('비밀번호').fill('local-dashboard-password');
  await page.getByRole('button', { name: '로그인' }).click();
  await expect(page.getByRole('heading', { name: '장비 데이터 관리' })).toBeVisible();
  await expect(page.getByText('파일을 불러오는 중입니다…')).not.toBeVisible();

  let releaseSession: () => void = () => {};
  let markSessionStarted: () => void = () => {};
  const sessionGate = new Promise<void>((resolve) => {
    releaseSession = resolve;
  });
  const sessionStarted = new Promise<void>((resolve) => {
    markSessionStarted = resolve;
  });
  await page.route('**/api/session/', async (route) => {
    if (route.request().method() === 'GET') {
      markSessionStarted();
      await sessionGate;
    }
    await route.continue();
  });

  await page.getByRole('button', { name: '로그아웃' }).click();
  await sessionStarted;
  await expect(page.getByText('로그인 상태 확인 중…')).toBeVisible();
  await expect(page.getByRole('heading', { name: '장비 데이터 관리' })).not.toBeVisible();
  expect((await page.request.get(`${api}/api/files/?equipment=eqA`)).status()).toBe(401);
  releaseSession();
  await expect(page.getByRole('heading', { name: '운영자 로그인' })).toBeVisible();
  await page.unroute('**/api/session/');

  let releaseFiles: () => void = () => {};
  const filesGate = new Promise<void>((resolve) => {
    releaseFiles = resolve;
  });
  await page.route('**/api/files/?*', async (route) => {
    await filesGate;
    await route.continue();
  });
  await page.getByLabel('비밀번호').fill('local-dashboard-password');
  await page.getByRole('button', { name: '로그인' }).click();
  await expect(page.getByRole('heading', { name: '장비 데이터 관리' })).toBeVisible();
  await expect(page.getByText('파일을 불러오는 중입니다…')).toBeVisible();
  await expect(page.getByTestId('file-browser').getByTestId('file-row-name')).toHaveCount(0);
  releaseFiles();
  await expect(page.getByText('파일을 불러오는 중입니다…')).not.toBeVisible();
});

test('Agent가 수집한 파일을 탐색하고 삭제 이력에서 이전 버전을 복원한다', async ({ page }) => {
  const temp = await mkdtemp(path.join(tmpdir(), 'dashboard-e2e-'));
  const root = path.join(temp, 'source');
  const folderName = `results-${path.basename(temp)}`;
  const dir = path.join(root, folderName);
  const file = path.join(dir, 'sample.csv');
  await mkdir(dir, { recursive: true });
  await writeFile(file, 'version A\n');
  await mkdir(path.join(dir, '가폴더'));
  await writeFile(path.join(dir, '가폴더', 'inside.csv'), 'nested');
  await Promise.all(
    ['01.csv', 'A.csv', '가.csv'].map((name) => writeFile(path.join(dir, name), name)),
  );
  let agent: ChildProcess | undefined;

  try {
    agent = spawn(
      path.join(repo, 'agent/.venv/bin/python'),
      [
        path.join(repo, 'agent/agent.py'),
        '--root',
        root,
        '--equipment',
        'eqA',
        '--state-dir',
        path.join(temp, 'state'),
        '--server',
        api,
        '--watch',
      ],
      { cwd: repo, env: { ...process.env, AGENT_API_KEY: 'local-agent-key' }, stdio: 'ignore' },
    );
    await page.goto('/');
    await page.getByLabel('비밀번호').fill('local-dashboard-password');
    await page.getByRole('button', { name: '로그인' }).click();
    await expect(page.getByRole('heading', { name: '장비 데이터 관리' })).toBeVisible();

    const getFile = async () => {
      const response = await page.request.get(`${api}/api/files/?equipment=eqA`);
      if (!response.ok()) return null;
      const body = await response.json();
      return (
        body.files.find((item: { path: string }) => item.path === `${folderName}/sample.csv`) ??
        null
      );
    };
    await expect.poll(getFile, { timeout: 40_000 }).not.toBeNull();
    await expect
      .poll(
        async () => {
          const response = await page.request.get(`${api}/api/files/?equipment=eqA`);
          const data = await response.json();
          return data.files.filter((item: { path: string }) =>
            item.path.startsWith(`${folderName}/`),
          ).length;
        },
        { timeout: 40_000 },
      )
      .toBe(5);
    await page.getByRole('button', { name: '새로고침' }).click();
    await page.getByRole('button', { name: folderName }).click();
    await expect(page.getByTestId('file-browser').getByTestId('file-row-name')).toHaveText([
      '상위 폴더',
      '01.csv',
      'A.csv',
      'sample.csv',
      '가.csv',
      '가폴더',
    ]);
    await page.getByRole('button', { name: /sample\.csv/ }).click();
    await expect(page.getByRole('heading', { name: 'sample.csv' })).toBeVisible();
    await expect(page.getByRole('button', { name: /버전 목록 \(1\)/ })).toBeVisible();
    const fileId = (await getFile()).id;
    const getDetail = async () => {
      const response = await page.request.get(`${api}/api/files/${fileId}/`);
      return response.ok() ? response.json() : null;
    };
    const initial = await getDetail();
    const originalVersion = initial.versions[0].id;

    await writeFile(file, 'version B\n');
    await expect
      .poll(async () => (await getDetail())?.versions.length, { timeout: 40_000 })
      .toBe(2);
    await unlink(file);
    await expect
      .poll(async () => (await getDetail())?.file.active_version_id, { timeout: 40_000 })
      .toBeNull();
    await page.getByRole('button', { name: '새로고침' }).click();
    await expect(
      page.getByRole('button', { name: /sample\.csv/ }).getByText('삭제됨'),
    ).toBeVisible();
    await page.getByRole('button', { name: /변경 이력/ }).click();
    await expect(page.getByText('삭제', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: /버전 목록/ }).click();
    const version = page.getByTestId('version-row').filter({ hasText: `버전 ${originalVersion}` });
    const rollbackUrl = '**/api/files/*/rollbacks/';
    const requestIds: string[] = [];
    page.on('request', (request) => {
      if (request.method() === 'POST' && request.url().includes('/rollbacks/')) {
        requestIds.push(request.postDataJSON().request_id);
      }
    });
    // 서버에서 성공한 응답만 유실한다. 실제 서버의 롤백은 이미 반영된다.
    await page.route(
      rollbackUrl,
      async (route) => {
        const response = await route.fetch();
        expect(response.status()).toBe(201);
        await route.abort('connectionreset');
      },
      { times: 1 },
    );
    page.once('dialog', (dialog) => dialog.accept());
    await version.getByRole('button', { name: '복원' }).click();
    await expect(page.getByRole('status')).toContainText('롤백 결과를 확인하지 못했습니다');
    await expect
      .poll(async () => (await getDetail())?.file.active_version_id)
      .toBe(originalVersion);

    // 후속 V3 수집 후 페이지를 새로 열어도 기존 요청 ID로만 재확인한다.
    await writeFile(file, 'version C\n');
    await expect
      .poll(async () => (await getDetail())?.versions.length, { timeout: 40_000 })
      .toBe(3);
    const newestVersion = (await getDetail()).file.active_version_id;
    expect(newestVersion).not.toBe(originalVersion);
    await page.reload();
    await page.getByRole('button', { name: folderName }).click();
    await page.getByRole('button', { name: /sample\.csv/ }).click();
    await expect(page.getByText(/이전 롤백 결과를 확인해야 합니다/)).toBeVisible();
    page.once('dialog', (dialog) => dialog.accept());
    await version.getByRole('button', { name: '다시 확인' }).click();
    await expect(page.getByRole('status')).toContainText('이전 롤백 요청은 처리됐지만');
    expect((await getDetail()).file.active_version_id).toBe(newestVersion);
    expect(
      (await getDetail()).events.filter((event: { kind: string }) => event.kind === 'rollback'),
    ).toHaveLength(1);
    expect(requestIds).toHaveLength(2);
    expect(requestIds[1]).toBe(requestIds[0]);

    // 결과 확인 후 새로 요청한 롤백은 새 ID를 사용한다.
    page.once('dialog', (dialog) => dialog.accept());
    await version.getByRole('button', { name: '복원' }).click();
    await expect(page.getByRole('status')).toContainText('서버의 활성 버전을 복원했습니다');
    await expect
      .poll(async () => (await getDetail())?.file.active_version_id)
      .toBe(originalVersion);
    expect(requestIds[2]).not.toBe(requestIds[1]);
    // 최초 요청이 서버에 도착하지 않은 채 후속 수집이 발생해도 재시도가 덮어쓰지 않는다.
    const newestRow = page.getByTestId('version-row').filter({ hasText: `버전 ${newestVersion}` });
    await page.route(rollbackUrl, (route) => route.abort('connectionreset'), { times: 1 });
    page.once('dialog', (dialog) => dialog.accept());
    await newestRow.getByRole('button', { name: '복원' }).click();
    await expect(page.getByRole('status')).toContainText('롤백 결과를 확인하지 못했습니다');
    await writeFile(file, 'version D\n');
    await expect
      .poll(async () => (await getDetail())?.versions.length, { timeout: 40_000 })
      .toBe(4);
    const fourthVersion = (await getDetail()).file.active_version_id;
    page.once('dialog', (dialog) => dialog.accept());
    await newestRow.getByRole('button', { name: '다시 확인' }).click();
    await expect(page.getByRole('status')).toContainText('활성 버전이 바뀌어 롤백하지 않았습니다');
    expect((await getDetail()).file.active_version_id).toBe(fourthVersion);
    expect(requestIds[4]).toBe(requestIds[3]);
    await page.getByRole('button', { name: /변경 이력/ }).click();
    await expect(page.getByText('롤백', { exact: true })).toHaveCount(2);
    await expect
      .poll(
        async () => {
          const response = await page.request.get(`${api}/api/dashboard/equipment/`);
          const data = await response.json();
          return data.equipment.find((item: { equipment: string }) => item.equipment === 'eqA')
            ?.online;
        },
        { timeout: 30_000 },
      )
      .toBe(true);
    expect(await readFile(file, 'utf8')).toBe('version D\n');
  } finally {
    if (agent && agent.exitCode === null) {
      agent.kill('SIGTERM');
      await Promise.race([
        new Promise<void>((resolve) => agent!.once('exit', () => resolve())),
        delay(5000),
      ]);
      if (agent.exitCode === null && agent.signalCode === null) agent.kill('SIGKILL');
    }
    await rm(temp, { recursive: true, force: true });
  }
});

test('파일 조회 오류를 운영자에게 표시한다', async ({ page }) => {
  await page.route('**/api/files/?*', (route) =>
    route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ error: '파일 조회에 실패했습니다.' }),
    }),
  );
  await page.goto('/');
  await page.getByLabel('비밀번호').fill('local-dashboard-password');
  await page.getByRole('button', { name: '로그인' }).click();
  await expect(page.getByRole('alert')).toContainText('파일 조회에 실패했습니다.');
});

test('서버에 접수되지 않은 Agent 작업을 서버 집계와 분리해 표시한다', async ({ page }) => {
  const { createServer, request } = await import('node:http');
  const proxy = createServer((incoming, outgoing) => {
    if (incoming.url?.startsWith('/api/jobs/')) {
      outgoing.writeHead(503, { 'Content-Type': 'application/json' });
      outgoing.end('{"error":"upload unavailable"}');
      return;
    }
    const upstream = request(
      `${api}${incoming.url}`,
      {
        method: incoming.method,
        headers: { ...incoming.headers, host: '127.0.0.1:18080' },
      },
      (response) => {
        outgoing.writeHead(response.statusCode ?? 502, response.headers);
        response.pipe(outgoing);
      },
    );
    upstream.on('error', () => {
      if (!outgoing.headersSent) outgoing.writeHead(502);
      outgoing.end();
    });
    incoming.pipe(upstream);
  });
  await new Promise<void>((resolve) => proxy.listen(0, '127.0.0.1', resolve));
  const address = proxy.address();
  if (!address || typeof address === 'string') throw new Error('프록시 주소를 확인할 수 없습니다.');
  const temp = await mkdtemp(path.join(tmpdir(), 'dashboard-offline-'));
  const root = path.join(temp, 'source');
  await mkdir(root);
  await writeFile(path.join(root, 'offline.csv'), 'not uploaded');
  const agent = spawn(
    path.join(repo, 'agent/.venv/bin/python'),
    [
      path.join(repo, 'agent/agent.py'),
      '--root',
      root,
      '--equipment',
      'eqA',
      '--state-dir',
      path.join(temp, 'state'),
      '--server',
      `http://127.0.0.1:${address.port}`,
      '--watch',
    ],
    { cwd: repo, env: { ...process.env, AGENT_API_KEY: 'local-agent-key' }, stdio: 'ignore' },
  );

  try {
    await page.goto('/');
    await page.getByLabel('비밀번호').fill('local-dashboard-password');
    await page.getByRole('button', { name: '로그인' }).click();
    await expect(page.getByRole('heading', { name: '장비 데이터 관리' })).toBeVisible();
    await expect
      .poll(
        async () => {
          const response = await page.request.get(`${api}/api/dashboard/equipment/`);
          const data = await response.json();
          return data.equipment.find((item: { equipment: string }) => item.equipment === 'eqA')
            ?.local_pending;
        },
        { timeout: 40_000 },
      )
      .toBeGreaterThan(0);
    await page.getByRole('button', { name: '새로고침' }).click();
    const card = page.locator('button').filter({ has: page.locator('span', { hasText: /^eqA$/ }) });
    await expect(card).toContainText('서버 대기 / 재시도 / 실패');
    await expect(card).toContainText('0 / 0 / 0');
    await expect(card).toContainText('Agent 최근 보고: 대기 / 재확인 / 실패 기록(누적)');
    await expect(card).toContainText(/1 \/ [01] \/ 0/);
  } finally {
    if (agent.exitCode === null) {
      agent.kill('SIGTERM');
      await Promise.race([
        new Promise<void>((resolve) => agent.once('exit', () => resolve())),
        delay(5000),
      ]);
      if (agent.exitCode === null && agent.signalCode === null) agent.kill('SIGKILL');
    }
    await new Promise<void>((resolve) => proxy.close(() => resolve()));
    await rm(temp, { recursive: true, force: true });
  }
});

test('서버가 아직 최초 파일 상태를 확정하지 않았으면 삭제로 표시하지 않는다', async ({ page }) => {
  const file = {
    id: 901,
    equipment: 'eqA',
    path: 'pending.csv',
    active_version_id: null,
    last_sequence: 0,
    source_state: 'unknown',
  };
  await page.route('**/api/files/?*', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ files: [file] }),
    }),
  );
  await page.route('**/api/files/901/', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ file, versions: [], events: [] }),
    }),
  );
  await page.goto('/');
  await page.getByLabel('비밀번호').fill('local-dashboard-password');
  await page.getByRole('button', { name: '로그인' }).click();
  const row = page.getByRole('button', { name: /pending.csv/ });
  await expect(row.getByText('상태 미확인')).toBeVisible();
  await expect(row.getByText('삭제됨')).not.toBeVisible();
  await row.click();
  await expect(page.getByRole('heading', { name: 'pending.csv' })).toBeVisible();
  await expect(page.getByText('상태 미확인')).toHaveCount(2);
  await expect(page.getByText('삭제됨')).toHaveCount(0);
});
