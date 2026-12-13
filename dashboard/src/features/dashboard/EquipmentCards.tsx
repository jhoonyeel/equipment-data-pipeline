import type { UseQueryResult } from '@tanstack/react-query';
import type { Equipment } from '@/types/models';
import { compare, fmt, label } from './display';

type EquipmentCardsProps = {
  statuses: UseQueryResult<{ equipment: Equipment[] }, Error>;
  selectedEquipment: string;
  chooseEquipment: (name: string) => void;
};

export function EquipmentCards({
  statuses,
  selectedEquipment,
  chooseEquipment,
}: EquipmentCardsProps) {
  const equipmentMap = new Map(
    (statuses.data?.equipment || []).map((item) => [item.equipment, item]),
  );
  const equipmentNames = Array.from(
    new Set(['eqA', 'eqB', 'eqC', 'eqD', ...equipmentMap.keys()]),
  ).sort(compare);

  return (
    <>
      <div className="mb-3 flex items-center justify-between">
        <h2 className="text-section tracking-[-0.03em]">장비 현황</h2>
        <span className="text-caption text-ink-3">10초마다 갱신 · 연결은 최근 상태 보고 기준</span>
      </div>
      {statuses.isError && (
        <div className="notice" role="alert">
          장비 상태를 불러오지 못했습니다: {statuses.error.message}
        </div>
      )}
      <div className="mb-7 grid grid-cols-4 gap-3 max-[1050px]:grid-cols-2 max-[650px]:gap-compact">
        {equipmentNames.map((name) => {
          const state = equipmentMap.get(name);
          return (
            <button
              className={`w-full rounded-xl border border-surface-4 bg-surface-1 p-[18px] text-left shadow-[0_3px_12px_#24483b08] transition-[border-color,box-shadow] hover:border-brand-2 hover:ring-2 hover:ring-brand-3 max-[650px]:p-3 ${selectedEquipment === name ? 'border-brand-2 ring-2 ring-brand-3' : ''}`}
              onClick={() => chooseEquipment(name)}
              key={name}
            >
              <div className="mb-3.5 flex items-center justify-between">
                <span className="text-base font-bold">{name}</span>
                <span
                  className={`badge ${state?.online ? 'bg-brand-4 text-brand-1' : 'bg-surface-3 text-ink-3'}`}
                >
                  <span className="size-1.5 rounded-full bg-current" />
                  {statuses.isError
                    ? '조회 실패'
                    : statuses.isPending
                      ? '확인 중'
                      : state?.online
                        ? '연결됨'
                        : '연결 확인 안 됨'}
                </span>
              </div>
              <div className="mt-compact flex justify-between text-caption text-ink-3 [&_strong]:font-semibold [&_strong]:text-ink-2">
                <span>Agent 동작</span>
                <strong>
                  {state?.online ? label[state.activity || ''] || '알 수 없음' : '확인 불가'}
                </strong>
              </div>
              <div className="mt-compact flex justify-between text-caption text-ink-3 [&_strong]:font-semibold [&_strong]:text-ink-2">
                <span>서버 대기 / 재시도 / 실패</span>
                <strong>
                  {state ? `${state.pending} / ${state.retrying} / ${state.failed}` : '—'}
                </strong>
              </div>
              <div className="mt-compact flex justify-between text-caption text-ink-3 [&_strong]:font-semibold [&_strong]:text-ink-2">
                <span>Agent 최근 보고: 대기 / 재확인 / 실패 기록(누적)</span>
                <strong>
                  {state?.online && state.localPending !== null
                    ? `${state.localPending} / ${state.localRetrying ?? '—'} / ${state.localFailures ?? '—'}`
                    : '확인 불가'}
                </strong>
              </div>
              {Boolean(state?.initialFailures) && (
                <div className="mt-compact flex justify-between text-caption text-ink-3 [&_strong]:font-semibold [&_strong]:text-ink-2">
                  <span>초기 수집 오류</span>
                  <strong>{state?.initialFailures}건</strong>
                </div>
              )}
              <div className="mt-compact flex justify-between text-caption text-ink-3 [&_strong]:font-semibold [&_strong]:text-ink-2">
                <span>최근 저장 완료</span>
                <strong>{fmt(state?.lastCompleted || null)}</strong>
              </div>
            </button>
          );
        })}
      </div>
    </>
  );
}
