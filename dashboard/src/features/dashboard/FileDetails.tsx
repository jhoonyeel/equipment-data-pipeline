import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ApiError, dashboardApi } from '@/api/dashboard';
import { dashboardQueries, queryKeys } from '@/api/queries';
import { Check, Clock3, Database, FileText, RotateCcw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { fmt, label } from './display';
import {
  clearPendingRollback,
  readPendingRollback,
  savePendingRollback,
  type PendingRollback,
} from './pendingRollback';

type FileDetailsProps = {
  fileId: number;
  selectedEquipment: string;
};

export function FileDetails({ fileId, selectedEquipment }: FileDetailsProps) {
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<'versions' | 'events'>('versions');
  const [notice, setNotice] = useState('');
  const [pendingState, setPendingState] = useState<{
    pending: PendingRollback | null;
    error: string | null;
  }>(() => {
    try {
      return { pending: readPendingRollback(fileId), error: null };
    } catch {
      return { pending: null, error: '이전 롤백 요청 정보를 읽을 수 없어 새 요청을 차단했습니다.' };
    }
  });

  const detail = useQuery(dashboardQueries.file(fileId));
  const rollback = useMutation({
    mutationFn: (request: PendingRollback) =>
      dashboardApi.rollback(
        fileId,
        request.versionId,
        request.requestId,
        request.expectedActiveVersionId,
        request.expectedStateToken,
      ),
    onSuccess: (result, request) => {
      try {
        clearPendingRollback(fileId);
        setPendingState({ pending: null, error: null });
      } catch {
        setPendingState({
          pending: request,
          error: '처리 결과를 확인했지만 요청 기록을 정리하지 못했습니다.',
        });
      }
      setNotice(
        result.activeVersionId === request.versionId
          ? '서버의 활성 버전을 복원했습니다. 장비 원본은 변경되지 않습니다.'
          : '이전 롤백 요청은 처리됐지만 이후 다른 변경이 반영되어 현재 활성 버전이 달라졌습니다.',
      );
      queryClient.invalidateQueries({ queryKey: queryKeys.file(fileId) });
      queryClient.invalidateQueries({ queryKey: queryKeys.files.all });
    },
    onError: (error: Error) => {
      if (
        error instanceof ApiError &&
        (error.code === 'active_version_changed' || error.code === 'rollback_rejected')
      ) {
        try {
          clearPendingRollback(fileId);
          setPendingState({ pending: null, error: null });
        } catch {
          setPendingState((state) => ({ ...state, error: '요청 기록을 정리하지 못했습니다.' }));
        }
        setNotice(
          error.code === 'active_version_changed'
            ? '요청 전 확인한 활성 버전이 바뀌어 롤백하지 않았습니다. 최신 상태를 확인한 뒤 다시 요청하세요.'
            : `롤백이 거절됐습니다: ${error.message} 다른 버전을 선택할 수 있습니다.`,
        );
        queryClient.invalidateQueries({ queryKey: queryKeys.file(fileId) });
        queryClient.invalidateQueries({ queryKey: queryKeys.files.all });
        return;
      }
      setNotice(
        `롤백 결과를 확인하지 못했습니다: ${error.message}. 같은 요청으로 다시 확인하세요.`,
      );
    },
  });

  const fileName = detail.data?.file.path.split('/').pop();
  const versions = [...(detail.data?.versions ?? [])].reverse();
  const events = [...(detail.data?.events ?? [])].reverse();

  const handleRollback = (versionId: number) => {
    if (
      pendingState.error ||
      (pendingState.pending && pendingState.pending.versionId !== versionId)
    )
      return;
    if (!window.confirm(`버전 ${versionId}을 서버의 활성 버전으로 복원할까요?`)) return;
    try {
      const request = readPendingRollback(fileId) ?? {
        requestId: crypto.randomUUID(),
        versionId,
        expectedActiveVersionId: detail.data!.file.activeVersionId,
        expectedStateToken: detail.data!.file.stateToken,
      };
      if (request.versionId !== versionId) {
        setPendingState({ pending: request, error: null });
        return;
      }
      savePendingRollback(fileId, request);
      setPendingState({ pending: request, error: null });
      rollback.mutate(request);
    } catch {
      setPendingState({
        pending: null,
        error: '롤백 요청을 안전하게 기록할 수 없어 전송하지 않았습니다.',
      });
    }
  };

  return (
    <section className="panel">
      {detail.isPending ? (
        <div className="p-[25px] text-center text-ink-3">파일 정보를 불러오는 중입니다…</div>
      ) : detail.isError ? (
        <div className="px-5 py-standard">
          <div className="notice" role="alert">
            파일 정보를 불러오지 못했습니다: {detail.error.message}
          </div>
        </div>
      ) : (
        detail.data && (
          <>
            <div className="flex items-center justify-between gap-3 border-b border-surface-4 px-5 py-[18px] [&_h3]:text-[15px] [&_h3]:font-bold">
              <div className="flex items-start gap-3">
                <span className="rounded-[10px] bg-brand-4 p-2.5 text-brand-2">
                  <FileText size={20} />
                </span>
                <div>
                  <h3>{fileName}</h3>
                  <p className="mt-[5px] text-caption break-all text-ink-3">
                    {selectedEquipment} / {detail.data.file.path}
                  </p>
                </div>
              </div>
              {detail.data.file.sourceState === 'deleted' && (
                <span className="badge bg-danger-4 text-danger-1">삭제됨</span>
              )}
              {detail.data.file.sourceState === 'unknown' &&
                detail.data.file.activeVersionId === null && (
                  <span className="badge bg-surface-3 text-ink-3">상태 미확인</span>
                )}
            </div>
            <div className="flex gap-roomy border-b border-surface-4 px-5">
              <button
                className={`border-0 border-b-2 bg-transparent pt-3.5 pb-[11px] font-semibold ${tab === 'versions' ? 'border-brand-2 text-brand-1' : 'border-transparent text-ink-3'}`}
                onClick={() => setTab('versions')}
              >
                버전 목록 ({detail.data.versions.length})
              </button>
              <button
                className={`border-0 border-b-2 bg-transparent pt-3.5 pb-[11px] font-semibold ${tab === 'events' ? 'border-brand-2 text-brand-1' : 'border-transparent text-ink-3'}`}
                onClick={() => setTab('events')}
              >
                변경 이력 ({detail.data.events.length})
              </button>
            </div>
            <div className="px-5 py-standard">
              {pendingState.error && (
                <div className="notice" role="alert">
                  {pendingState.error}
                </div>
              )}
              {pendingState.pending && (
                <div className="notice">
                  버전 {pendingState.pending.versionId}의 이전 롤백 결과를 확인해야 합니다. 같은
                  요청을 다시 확인할 수 있습니다.
                </div>
              )}
              {notice && (
                <div className="notice" role="status">
                  {notice}
                </div>
              )}
              {tab === 'versions' ? (
                <>
                  {versions.map((v) => (
                    <div
                      data-testid="version-row"
                      className="flex items-center gap-3 border-b border-surface-3 py-3.5"
                      key={v.id}
                    >
                      <span className="rounded-[10px] bg-brand-4 p-2.5 text-brand-2">
                        <Database size={16} />
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-compact font-bold">
                          버전 {v.id}{' '}
                          {detail.data.file.activeVersionId === v.id && (
                            <span className="badge bg-brand-4 text-brand-1">
                              <Check size={12} /> 활성
                            </span>
                          )}
                          {!v.available && (
                            <span className="badge bg-danger-4 text-danger-1">파일 없음</span>
                          )}
                        </div>
                        <div className="mt-[5px] text-caption text-ink-3">
                          {fmt(v.createdAt)} · SHA-256 {v.sha256.slice(0, 10)}…
                        </div>
                      </div>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={
                          rollback.isPending ||
                          Boolean(pendingState.error) ||
                          (pendingState.pending
                            ? pendingState.pending.versionId !== v.id
                            : !v.available || detail.data.file.activeVersionId === v.id)
                        }
                        onClick={() => handleRollback(v.id)}
                      >
                        <RotateCcw size={13} />{' '}
                        {rollback.isPending
                          ? '확인 중…'
                          : pendingState.pending?.versionId === v.id
                            ? '다시 확인'
                            : '복원'}
                      </Button>
                    </div>
                  ))}
                  {detail.data.versions.length === 0 && (
                    <div className="empty">
                      <Database size={26} />
                      <strong>보존된 버전이 없습니다</strong>
                    </div>
                  )}
                </>
              ) : (
                <>
                  {events.map((event, i) => (
                    <div
                      className="flex gap-3 border-b border-surface-3 py-3"
                      key={`${event.createdAt}-${i}`}
                    >
                      <Clock3 className="mt-[3px] text-brand-2" size={16} />
                      <div>
                        <strong>{label[event.kind] || event.kind}</strong>
                        <div className="mt-[5px] text-caption text-ink-3">
                          {fmt(event.createdAt)}
                          {event.versionId ? ` · 버전 ${event.versionId}` : ''}
                        </div>
                      </div>
                    </div>
                  ))}
                  {detail.data.events.length === 0 && (
                    <div className="empty">
                      <Clock3 size={26} />
                      <strong>기록된 이력이 없습니다</strong>
                    </div>
                  )}
                </>
              )}
            </div>
          </>
        )
      )}
    </section>
  );
}
