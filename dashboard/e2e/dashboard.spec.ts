import { expect, test } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { access, mkdtemp, mkdir, rm, unlink, writeFile } from 'node:fs/promises';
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
  await expect(page.getByText('이 위치에 수집된 파일이 없습니다')).toBeVisible();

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
  await expect(page.getByText('이 위치에 수집된 파일이 없습니다')).not.toBeVisible();
  releaseFiles();
  await expect(page.getByText('이 위치에 수집된 파일이 없습니다')).toBeVisible();
});

test('Agent가 수집한 파일을 탐색하고 삭제 이력에서 이전 버전을 복원한다', async ({ page }) => {
  const temp = await mkdtemp(path.join(tmpdir(), 'dashboard-e2e-'));
  const root = path.join(temp, 'source');
  const folderName = `results-${path.basename(temp)}`;
  const dir = path.join(root, folderName);
  const file = path.join(dir, 'sample.csv');
  await mkdir(dir, { recursive: true });
  await writeFile(file, 'version A\n');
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
      .toBe(4);
    await page.getByRole('button', { name: '새로고침' }).click();
    await page.getByRole('button', { name: folderName }).click();
    await expect(page.getByTestId('file-browser').getByTestId('file-row-name')).toHaveText([
      '상위 폴더',
      '01.csv',
      'A.csv',
      'sample.csv',
      '가.csv',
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
    await page.route(rollbackUrl, (route) =>
      route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ error: '보존된 파일을 확인할 수 없습니다.' }),
      }),
    );
    page.once('dialog', (dialog) => dialog.accept());
    await version.getByRole('button', { name: '복원' }).click();
    await expect(page.getByRole('status')).toContainText('롤백에 실패했습니다');
    await expect.poll(async () => (await getDetail())?.file.active_version_id).toBeNull();
    await page.unroute(rollbackUrl);
    page.once('dialog', (dialog) => dialog.accept());
    await version.getByRole('button', { name: '복원' }).click();
    await expect(page.getByRole('status')).toContainText('서버의 활성 버전을 복원했습니다');
    await expect
      .poll(async () => (await getDetail())?.file.active_version_id)
      .toBe(originalVersion);
    await page.getByRole('button', { name: /변경 이력/ }).click();
    await expect(page.getByText('롤백', { exact: true })).toBeVisible();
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
    await expect(access(file)).rejects.toMatchObject({ code: 'ENOENT' });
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
