import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Activity,
  FileClock,
  HardDrive,
  LayoutDashboard,
  LogOut,
  RefreshCw,
  ShieldCheck,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { dashboardApi } from '@/api/dashboard';
import { dashboardQueries, queryKeys } from '@/api/queries';
import type { Session } from '@/types/models';
import { EquipmentCards } from './EquipmentCards';
import { FileBrowser } from './FileBrowser';
import { FileDetails } from './FileDetails';

type DashboardProps = {
  session: Session;
  onLogout: () => void;
};

export function Dashboard({ session, onLogout }: DashboardProps) {
  const queryClient = useQueryClient();
  const [selectedEquipment, setEquipment] = useState('eqA');
  const [folder, setFolder] = useState<string[]>([]);
  const [fileId, setFileId] = useState<number | null>(null);

  const statuses = useQuery(dashboardQueries.equipment());
  const files = useQuery(dashboardQueries.files(selectedEquipment));

  const logout = useMutation({
    mutationFn: () => dashboardApi.logout(session.csrf),
    onSuccess: onLogout,
  });

  const handleEquipmentSelect = (name: string) => {
    setEquipment(name);
    setFolder([]);
    setFileId(null);
  };

  const handleRefresh = () => {
    statuses.refetch();
    files.refetch();
    if (fileId !== null) queryClient.invalidateQueries({ queryKey: queryKeys.file(fileId) });
  };

  return (
    <div className="grid min-h-screen grid-cols-[230px_minmax(0,1fr)] max-[650px]:block">
      <aside className="flex flex-col gap-8 bg-brand-1 p-roomy text-[#d9eae4] max-[650px]:block max-[650px]:px-5 max-[650px]:py-3.5">
        <div className="flex items-center gap-2.5 text-section font-bold tracking-[-0.04em] text-white">
          <span className="grid size-[34px] place-items-center rounded-[9px] bg-white/13">
            <Activity size={20} />
          </span>{' '}
          Lab Archive
        </div>
        <nav className="max-[650px]:hidden">
          <div className="mb-3 text-[10px] font-bold tracking-[0.12em] text-[#a5c4b8] uppercase">
            Workspace
          </div>
          <div className="flex items-center gap-2.5 rounded-lg bg-white/11 p-3 font-semibold text-white">
            <LayoutDashboard size={17} /> 데이터 대시보드
          </div>
        </nav>
        <div className="mt-auto text-caption leading-[1.7] text-[#a5c4b8] max-[650px]:hidden">
          EQUIPMENT DATA SERVER
          <br />
          실험 데이터 수집 · 보관
        </div>
      </aside>
      <main className="min-w-0">
        <header className="flex h-[68px] items-center justify-between border-b border-surface-4 bg-surface-1 px-8 max-[650px]:h-[54px] max-[650px]:px-5">
          <div className="font-bold">데이터 대시보드</div>
          <div className="flex items-center gap-3.5 text-caption text-ink-3">
            <ShieldCheck size={16} />
            <span className="max-[650px]:hidden">{session.username} · 운영자</span>
            <Button variant="ghost" size="sm" onClick={() => logout.mutate()} aria-label="로그아웃">
              <LogOut size={15} /> 로그아웃
            </Button>
          </div>
        </header>
        <div className="mx-auto max-w-[1500px] p-8 max-[650px]:px-4 max-[650px]:py-[22px]">
          <div className="mb-roomy flex items-start justify-between gap-standard">
            <div>
              <div className="mb-compact text-[10px] font-bold tracking-[0.12em] text-brand-2 uppercase">
                Overview / Data archive
              </div>
              <h1>장비 데이터 관리</h1>
              <p className="mt-1.5 leading-[1.6] text-ink-3">
                장비별 수집 현황을 살펴보고, 실험 데이터의 이력을 관리합니다.
              </p>
            </div>
            <Button variant="outline" onClick={handleRefresh}>
              <RefreshCw size={15} /> 새로고침
            </Button>
          </div>
          <EquipmentCards
            statuses={statuses}
            selectedEquipment={selectedEquipment}
            chooseEquipment={handleEquipmentSelect}
          />
          <div className="mb-3 flex items-center justify-between">
            <div>
              <h2 className="text-section tracking-[-0.03em]">파일 탐색</h2>
              <p className="mt-1.5 text-caption leading-[1.6] text-ink-3">
                수집된 파일과 이전 버전을 확인합니다.
              </p>
            </div>
          </div>
          <div className="grid grid-cols-[minmax(290px,1fr)_minmax(340px,1.15fr)] items-start gap-standard max-[1050px]:grid-cols-1">
            <FileBrowser
              selectedEquipment={selectedEquipment}
              folder={folder}
              setFolder={setFolder}
              files={files}
              fileId={fileId}
              setFileId={setFileId}
            />
            {fileId !== null ? (
              <FileDetails
                key={fileId}
                fileId={fileId}
                selectedEquipment={selectedEquipment}
                csrf={session.csrf}
              />
            ) : (
              <section className="panel">
                <div className="empty min-h-[430px]">
                  <FileClock size={32} />
                  <strong>파일을 선택해 주세요</strong>
                  <span>파일의 버전과 변경 이력을 확인할 수 있습니다.</span>
                </div>
              </section>
            )}
          </div>
          <p className="mt-[18px] text-caption text-ink-3">
            <HardDrive size={13} className="inline align-middle" /> 복원은 Data Server의 활성
            버전에만 적용되며 장비 원본을 변경하지 않습니다.
          </p>
        </div>
      </main>
    </div>
  );
}
