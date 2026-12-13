// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { ApiError, dashboardApi } from './dashboard';
import { dashboardQueries, queryKeys } from './queries';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('세션 API', () => {
  it('401은 로그인되지 않은 상태로 해석한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ error: '로그인이 필요합니다.' }, 401)));
    await expect(dashboardApi.session()).resolves.toBeNull();
  });

  it('서버 오류는 로그인되지 않은 상태로 오인하지 않는다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json({ error: '서버 오류' }, 500)));
    await expect(dashboardApi.session()).rejects.toMatchObject({
      status: 500,
      message: '서버 오류',
    });
    await expect(dashboardApi.session()).rejects.toBeInstanceOf(ApiError);
  });

  it('네트워크 오류를 호출자에게 전달한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('network error')));
    await expect(dashboardApi.session()).rejects.toThrow('network error');
  });
});

describe('대시보드 쿼리', () => {
  it('장비별 파일 목록을 분리해 캐시하고 선택한 장비만 갱신한다', async () => {
    const fetcher = vi.fn(async (url: string) =>
      json({
        files: [
          {
            id: 1,
            equipment: 'eqA',
            path: url,
            active_version_id: null,
            last_sequence: 0,
            source_state: 'unknown',
          },
        ],
      }),
    );
    vi.stubGlobal('fetch', fetcher);
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });

    const eqA = await client.fetchQuery(dashboardQueries.files('eqA'));
    const eqB = await client.fetchQuery(dashboardQueries.files('eqB'));
    expect(eqA.files[0].path).toContain('eqA');
    expect(eqB.files[0].path).toContain('eqB');
    await client.fetchQuery(dashboardQueries.files('eqA'));
    expect(fetcher).toHaveBeenCalledTimes(2);

    await client.invalidateQueries({ queryKey: queryKeys.files.byEquipment('eqA') });
    await client.fetchQuery(dashboardQueries.files('eqA'));
    await client.fetchQuery(dashboardQueries.files('eqB'));
    expect(fetcher).toHaveBeenCalledTimes(3);
    client.clear();
  });
});

describe('Agent 데이터 대시보드 API 계약', () => {
  it('로그인 요청에 계정 정보를 담고 성공한 세션을 반환한다', async () => {
    const fetcher = vi.fn().mockResolvedValue(json({ username: 'operator', csrf: 'csrf-token' }));
    vi.stubGlobal('fetch', fetcher);

    await expect(dashboardApi.login('operator', 'password')).resolves.toEqual({
      username: 'operator',
      csrf: 'csrf-token',
    });
    expect(fetcher).toHaveBeenCalledWith(
      '/api/session/',
      expect.objectContaining({
        method: 'POST',
        credentials: 'same-origin',
        body: JSON.stringify({ username: 'operator', password: 'password' }),
      }),
    );
  });

  it('로그인 거부 메시지를 호출자에게 전달한다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(json({ error: '로그인 정보를 확인하세요.' }, 401)),
    );
    await expect(dashboardApi.login('operator', 'wrong')).rejects.toMatchObject({
      status: 401,
      message: '로그인 정보를 확인하세요.',
    });
  });

  it('장비 식별자를 인코딩하여 파일 목록을 요청한다', async () => {
    const fetcher = vi.fn().mockResolvedValue(json({ files: [] }));
    vi.stubGlobal('fetch', fetcher);
    await dashboardApi.files('eq A&1');
    expect(fetcher).toHaveBeenCalledWith(
      '/api/files/?equipment=eq%20A%261',
      expect.objectContaining({ credentials: 'same-origin' }),
    );
  });

  it('롤백은 요청 ID와 버전 및 CSRF 토큰을 전송한다', async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValue(
        json({ request_id: 'request-1', version_id: 7, active_version_id: 7 }, 201),
      );
    vi.stubGlobal('fetch', fetcher);
    const result = await dashboardApi.rollback(
      3,
      7,
      'csrf-token',
      '11111111-1111-4111-8111-111111111111',
      null,
    );
    expect(result).toEqual({ requestId: 'request-1', versionId: 7, activeVersionId: 7 });
    const [url, init] = fetcher.mock.calls[0];
    expect(url).toBe('/api/files/3/rollbacks/');
    expect(init.method).toBe('POST');
    expect(init.headers['X-CSRF-Token']).toBe('csrf-token');
    expect(JSON.parse(init.body)).toEqual({
      request_id: '11111111-1111-4111-8111-111111111111',
      version_id: 7,
      expected_active_version_id: null,
    });
  });

  it('롤백 충돌은 HTTP 상태와 오류 메시지를 유지한다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(json({ error: '보존된 파일을 확인할 수 없습니다.' }, 409)),
    );
    await expect(
      dashboardApi.rollback(3, 7, 'token', '11111111-1111-4111-8111-111111111111', null),
    ).rejects.toMatchObject({
      status: 409,
      message: '보존된 파일을 확인할 수 없습니다.',
    });
  });

  it('응답이 JSON이 아니어도 서버 오류를 기본 메시지로 전달한다', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('bad gateway', { status: 502 })));
    await expect(dashboardApi.equipment()).rejects.toMatchObject({
      status: 502,
      message: '서버에 요청하지 못했습니다.',
    });
  });
});

describe('서버 DTO와 앱 모델 변환', () => {
  it('장비 상태의 필드와 null·0 값을 앱 모델로 변환한다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        json({
          equipment: [
            {
              equipment: 'eqA',
              online: false,
              activity: null,
              last_seen: null,
              last_completed: '2026-01-01T00:00:00Z',
              pending: 0,
              retrying: 2,
              failed: 1,
              initial_failures: 0,
              local_pending: 3,
              local_retrying: 1,
              local_failures: 2,
            },
          ],
        }),
      ),
    );
    await expect(dashboardApi.equipment()).resolves.toEqual({
      equipment: [
        {
          equipment: 'eqA',
          online: false,
          activity: null,
          lastSeen: null,
          lastCompleted: '2026-01-01T00:00:00Z',
          pending: 0,
          retrying: 2,
          failed: 1,
          initialFailures: 0,
          localPending: 3,
          localRetrying: 1,
          localFailures: 2,
        },
      ],
    });
  });

  it('삭제 파일의 버전과 변경·롤백 이력을 앱 모델로 변환한다', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        json({
          file: {
            id: 3,
            equipment: 'eqA',
            path: '실험/sample.csv',
            active_version_id: null,
            last_sequence: 4,
            source_state: 'deleted',
          },
          versions: [
            { id: 7, sha256: 'abc', created_at: '2026-01-01T00:00:00Z', available: false },
          ],
          events: [
            {
              kind: 'deleted',
              created_at: '2026-01-02T00:00:00Z',
              version_id: null,
              sequence: 4,
              job_id: 'job-1',
            },
            {
              kind: 'rollback',
              created_at: '2026-01-03T00:00:00Z',
              version_id: 7,
              request_id: 'request-1',
            },
          ],
        }),
      ),
    );
    await expect(dashboardApi.file(3)).resolves.toEqual({
      file: {
        id: 3,
        equipment: 'eqA',
        path: '실험/sample.csv',
        activeVersionId: null,
        lastSequence: 4,
        sourceState: 'deleted',
      },
      versions: [{ id: 7, sha256: 'abc', createdAt: '2026-01-01T00:00:00Z', available: false }],
      events: [
        {
          kind: 'deleted',
          createdAt: '2026-01-02T00:00:00Z',
          versionId: null,
          sequence: 4,
          jobId: 'job-1',
        },
        {
          kind: 'rollback',
          createdAt: '2026-01-03T00:00:00Z',
          versionId: 7,
          requestId: 'request-1',
        },
      ],
    });
  });
});
