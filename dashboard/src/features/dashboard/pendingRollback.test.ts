// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { clearPendingRollback, readPendingRollback, savePendingRollback } from './pendingRollback';

afterEach(() => localStorage.clear());

describe('미확인 롤백 요청', () => {
  it('파일별 요청 ID를 보존하고 확인된 요청만 제거한다', () => {
    const first = {
      requestId: '11111111-1111-4111-8111-111111111111',
      versionId: 3,
      expectedActiveVersionId: null,
      expectedStateToken: '0:0',
    };
    const second = {
      requestId: '22222222-2222-4222-8222-222222222222',
      versionId: 4,
      expectedActiveVersionId: 3,
      expectedStateToken: '4:1',
    };
    savePendingRollback(1, first);
    savePendingRollback(2, second);
    expect(readPendingRollback(1)).toEqual(first);
    clearPendingRollback(1);
    expect(readPendingRollback(1)).toBeNull();
    expect(readPendingRollback(2)).toEqual(second);
  });

  it('이전 형식 요청은 실행 없이 확인할 수 있도록 읽는다', () => {
    localStorage.setItem(
      'pending-rollback:1',
      JSON.stringify({
        requestId: '11111111-1111-4111-8111-111111111111',
        versionId: 3,
        expectedActiveVersionId: null,
      }),
    );
    expect(readPendingRollback(1)?.expectedStateToken).toBeNull();
  });

  it('손상된 기록을 새 요청으로 간주하지 않는다', () => {
    localStorage.setItem('pending-rollback:1', '{"requestId":"invalid","versionId":3}');
    expect(() => readPendingRollback(1)).toThrow('이전 롤백 요청 정보를 확인할 수 없습니다.');
  });
});
