export type PendingRollback = {
  requestId: string;
  versionId: number;
  expectedActiveVersionId: number | null;
  expectedStateToken: string | null;
};

const storageKey = (fileId: number) => `pending-rollback:${fileId}`;

/** 응답이 불확실한 요청은 같은 ID로 재확인할 수 있도록 브라우저에 보존한다. */
export function readPendingRollback(fileId: number): PendingRollback | null {
  const value = localStorage.getItem(storageKey(fileId));
  if (value === null) return null;
  const parsed: unknown = JSON.parse(value);
  if (
    typeof parsed !== 'object' ||
    parsed === null ||
    !('requestId' in parsed) ||
    typeof parsed.requestId !== 'string' ||
    !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(parsed.requestId) ||
    !('versionId' in parsed) ||
    typeof parsed.versionId !== 'number' ||
    !Number.isSafeInteger(parsed.versionId) ||
    parsed.versionId < 1 ||
    !('expectedActiveVersionId' in parsed) ||
    (parsed.expectedActiveVersionId !== null &&
      (typeof parsed.expectedActiveVersionId !== 'number' ||
        !Number.isSafeInteger(parsed.expectedActiveVersionId) ||
        parsed.expectedActiveVersionId < 1)) ||
    ('expectedStateToken' in parsed &&
      parsed.expectedStateToken !== null &&
      (typeof parsed.expectedStateToken !== 'string' ||
        !/^\d+:\d+$/.test(parsed.expectedStateToken) ||
        parsed.expectedStateToken.length > 42))
  ) {
    throw new Error('이전 롤백 요청 정보를 확인할 수 없습니다.');
  }
  return {
    requestId: parsed.requestId,
    versionId: parsed.versionId,
    expectedActiveVersionId: parsed.expectedActiveVersionId,
    expectedStateToken:
      'expectedStateToken' in parsed && typeof parsed.expectedStateToken === 'string'
        ? parsed.expectedStateToken
        : null,
  };
}

export function savePendingRollback(fileId: number, pending: PendingRollback): void {
  localStorage.setItem(storageKey(fileId), JSON.stringify(pending));
}

export function clearPendingRollback(fileId: number): void {
  localStorage.removeItem(storageKey(fileId));
}
