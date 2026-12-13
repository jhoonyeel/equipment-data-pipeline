import { useState, type SubmitEvent } from 'react';
import { useMutation } from '@tanstack/react-query';
import { Button } from '@/components/ui/button';
import { dashboardApi } from '@/api/dashboard';
import type { Session } from '@/types/models';

type LoginProps = {
  onLogin: (session: Session) => void;
};

export function Login({ onLogin }: LoginProps) {
  const [username, setUsername] = useState('operator');
  const [password, setPassword] = useState('');

  const login = useMutation({
    mutationFn: () => dashboardApi.login(username, password),
    onSuccess: onLogin,
  });

  const handleSubmit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    login.mutate();
  };

  return (
    <div className="grid min-h-screen place-items-center bg-surface-3 p-roomy">
      <form
        className="w-full max-w-[400px] rounded-2xl border border-surface-4 bg-surface-1 p-8"
        onSubmit={handleSubmit}
      >
        <div className="mb-compact text-[10px] font-bold tracking-[0.12em] text-brand-2 uppercase">
          Equipment data platform
        </div>
        <h1>운영자 로그인</h1>
        <p className="mt-1.5 leading-[1.6] text-ink-3">
          장비 데이터와 수집 현황을 안전하게 확인하세요.
        </p>
        <label className="mt-[18px] mb-[7px] block font-semibold" htmlFor="username">
          사용자 이름
        </label>
        <input
          className="w-full rounded-lg border border-surface-4 bg-surface-1 px-3 py-2.5 outline-none focus:border-brand-2 focus:ring-3 focus:ring-brand-4"
          id="username"
          autoComplete="username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
        />
        <label className="mt-[18px] mb-[7px] block font-semibold" htmlFor="password">
          비밀번호
        </label>
        <input
          className="w-full rounded-lg border border-surface-4 bg-surface-1 px-3 py-2.5 outline-none focus:border-brand-2 focus:ring-3 focus:ring-brand-4"
          id="password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        {login.isError && (
          <p className="notice mt-standard" role="alert">
            {login.error.message}
          </p>
        )}
        <Button className="mt-roomy w-full" disabled={login.isPending}>
          {login.isPending ? '확인 중…' : '로그인'}
        </Button>
      </form>
    </div>
  );
}
