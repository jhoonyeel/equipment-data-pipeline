import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { dashboardApi } from '@/api/dashboard';
import { dashboardQueries, queryKeys } from '@/api/queries';
import { Check, Clock3, Database, FileText, RotateCcw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { fmt, label } from './display';

type FileDetailsProps = {
  fileId: number;
  selectedEquipment: string;
  csrf: string;
};

export function FileDetails({ fileId, selectedEquipment, csrf }: FileDetailsProps) {
  const queryClient = useQueryClient();
  const [tab, setTab] = useState<'versions' | 'events'>('versions');
  const [notice, setNotice] = useState('');

  const detail = useQuery(dashboardQueries.file(fileId));
  const rollback = useMutation({
    mutationFn: (version: number) => dashboardApi.rollback(fileId, version, csrf),
    onSuccess: () => {
      setNotice('서버의 활성 버전을 복원했습니다. 장비 원본은 변경되지 않습니다.');
      queryClient.invalidateQueries({ queryKey: queryKeys.file(fileId) });
      queryClient.invalidateQueries({ queryKey: queryKeys.files.all });
    },
    onError: (error: Error) => setNotice(`롤백에 실패했습니다: ${error.message}`),
  });

  const fileName = detail.data?.file.path.split('/').pop();
  const versions = [...(detail.data?.versions ?? [])].reverse();
  const events = [...(detail.data?.events ?? [])].reverse();

  const handleRollback = (versionId: number) => {
    if (window.confirm(`버전 ${versionId}을 서버의 활성 버전으로 복원할까요?`)) {
      rollback.mutate(versionId);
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
                          !v.available ||
                          detail.data.file.activeVersionId === v.id
                        }
                        onClick={() => handleRollback(v.id)}
                      >
                        <RotateCcw size={13} /> {rollback.isPending ? '복원 중…' : '복원'}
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
