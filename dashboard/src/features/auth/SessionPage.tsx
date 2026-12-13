import { useQuery, useQueryClient } from '@tanstack/react-query';
import { dashboardQueries, queryKeys } from '@/api/queries';
import { Login } from '@/features/auth/Login';
import { Dashboard } from '@/features/dashboard/Dashboard';

export function SessionPage() {
  const qc = useQueryClient();
  const session = useQuery(dashboardQueries.session());

  const handleLogout = () => {
    qc.removeQueries({ predicate: (query) => query.queryKey[0] !== queryKeys.session[0] });
    qc.setQueryData(queryKeys.session, null);
  };

  if (session.isPending)
    return (
      <div className="grid min-h-screen place-items-center bg-surface-3 p-roomy">
        로그인 상태 확인 중…
      </div>
    );
  if (session.isError)
    return (
      <div className="grid min-h-screen place-items-center bg-surface-3 p-roomy">
        <div className="notice">서버에 연결할 수 없습니다. 새로고침해 주세요.</div>
      </div>
    );
  if (!session.data) return <Login onLogin={(data) => qc.setQueryData(queryKeys.session, data)} />;

  return <Dashboard session={session.data} onLogout={handleLogout} />;
}
