import { expect, test } from '@playwright/test';
import { spawn, type ChildProcess } from 'node:child_process';
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const repo = path.resolve(import.meta.dirname, '../..');
const api = 'http://127.0.0.1:18080';

test('네 장비의 경로와 반복 수정 이력을 대시보드에서 확인한다', async ({ page, request }) => {
  const temp = await mkdtemp(path.join(tmpdir(), 'goal-qa-'));
  const tag = `qa folder ${path.basename(temp)}`;
  const devices = ['eqA', 'eqB', 'eqC', 'eqD'];
  const keys = ['local-agent-key', 'local-agent-key-b', 'local-agent-key-c', 'local-agent-key-d'];
  const agents: ChildProcess[] = [];
  try {
    for (const [i, device] of devices.entries()) {
      const root = path.join(temp, device);
      const dir = path.join(root, tag);
      await mkdir(path.join(dir, 'nested'), { recursive: true });
      await mkdir(path.join(dir, 'other'));
      await mkdir(path.join(dir, 'empty'));
      await writeFile(path.join(dir, 'nested', 'same.csv'), `${device} nested A`);
      await writeFile(path.join(dir, 'other', 'same.csv'), `${device} other`);
      agents.push(
        spawn(
          path.join(repo, 'agent/.venv/bin/python'),
          [
            path.join(repo, 'agent/agent.py'),
            '--root',
            root,
            '--equipment',
            device,
            '--state-dir',
            path.join(temp, `state-${device}`),
            '--server',
            api,
            '--watch',
          ],
          { cwd: repo, env: { ...process.env, AGENT_API_KEY: keys[i] }, stdio: 'ignore' },
        ),
      );
    }
    const listing = async (device: string) =>
      (await (await request.get(`${api}/api/files/?equipment=${device}`)).json()).files;
    for (const device of devices) {
      await expect
        .poll(
          async () =>
            (await listing(device)).filter(
              (f: { path: string; active_version_id: number | null }) =>
                f.path.startsWith(`${tag}/`) && f.active_version_id,
            ).length,
          { timeout: 60000 },
        )
        .toBe(2);
    }
    const item = (await listing('eqA')).find(
      (f: { path: string }) => f.path === `${tag}/nested/same.csv`,
    );
    const detail = async () => await (await request.get(`${api}/api/files/${item.id}/`)).json();
    for (const [i, content] of ['eqA nested B', 'eqA nested C'].entries()) {
      await writeFile(path.join(temp, 'eqA', tag, 'nested', 'same.csv'), content);
      await expect
        .poll(async () => (await detail()).versions.length, { timeout: 60000 })
        .toBe(i + 2);
    }
    const final = await detail();
    expect(final.events.filter((event: { kind: string }) => event.kind === 'created')).toHaveLength(
      1,
    );
    expect(
      final.events.filter((event: { kind: string }) => event.kind === 'modified'),
    ).toHaveLength(2);
    expect(final.file.active_version_id).toBe(final.versions[2].id);
    for (const [i, expected] of ['eqA nested A', 'eqA nested B', 'eqA nested C'].entries()) {
      const response = await request.get(
        `${api}/api/files/${item.id}/versions/${final.versions[i].id}/content/`,
      );
      expect(await response.body()).toEqual(Buffer.from(expected));
    }
    await page.goto('/');
    for (const device of devices) {
      await page.getByRole('button', { name: new RegExp(`^${device}\\s+`) }).click();
      await page.getByRole('button', { name: '새로고침' }).click();
      await expect(page.getByRole('button', { name: tag, exact: true })).toBeVisible({
        timeout: 20000,
      });
      await page.getByRole('button', { name: tag, exact: true }).click();
      await expect(page.getByRole('button', { name: 'nested', exact: true })).toBeVisible();
      await expect(page.getByRole('button', { name: 'other', exact: true })).toBeVisible();
      await expect(page.getByRole('button', { name: 'empty', exact: true })).toHaveCount(0);
      await page.getByRole('button', { name: 'nested', exact: true }).click();
      await expect(page.getByRole('button', { name: /same\.csv/ })).toBeVisible();
      if (device === 'eqA') {
        await page.getByRole('button', { name: /same\.csv/ }).click();
        await expect(page.getByRole('button', { name: /버전 목록 \(3\)/ })).toBeVisible();
      }
    }
  } finally {
    for (const agent of agents) if (agent.exitCode === null) agent.kill('SIGTERM');
    await Promise.all(
      agents.map((agent) =>
        agent.exitCode !== null || agent.signalCode !== null
          ? Promise.resolve()
          : Promise.race([
              new Promise<void>((resolve) => agent.once('exit', () => resolve())),
              delay(5000),
            ]),
      ),
    );
    for (const agent of agents)
      if (agent.exitCode === null && agent.signalCode === null) agent.kill('SIGKILL');
    await rm(temp, { recursive: true, force: true });
  }
});

test('Agent 보고가 끊기면 대시보드에서 연결 확인 불가로 바뀐다', async ({ page, request }) => {
  const temp = await mkdtemp(path.join(tmpdir(), 'goal-heartbeat-'));
  const root = path.join(temp, 'eqA');
  await mkdir(root);
  const startedAt = Date.now();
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
      api,
      '--watch',
    ],
    { cwd: repo, env: { ...process.env, AGENT_API_KEY: 'local-agent-key' }, stdio: 'ignore' },
  );
  try {
    await expect
      .poll(
        async () => {
          const body = await (await request.get(`${api}/api/dashboard/equipment/`)).json();
          const status = body.equipment.find(
            (item: { equipment: string }) => item.equipment === 'eqA',
          );
          return status?.online && new Date(status.last_seen).getTime() >= startedAt;
        },
        { timeout: 30000 },
      )
      .toBe(true);
    await page.goto('/');
    const card = page.getByRole('button', { name: /^eqA\s+/ });
    await expect(card).toContainText('연결됨');
    agent.kill('SIGTERM');
    await Promise.race([
      new Promise<void>((resolve) => agent.once('exit', () => resolve())),
      delay(5000),
    ]);
    await expect(card).toContainText('연결 확인 안 됨', { timeout: 70000 });
  } finally {
    if (agent.exitCode === null && agent.signalCode === null) agent.kill('SIGKILL');
    await rm(temp, { recursive: true, force: true });
  }
});
