// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Button } from './button';

afterEach(cleanup);

describe('Button', () => {
  it('활성 버튼의 클릭을 전달한다', async () => {
    const onClick = vi.fn();
    const user = userEvent.setup();
    render(<Button onClick={onClick}>저장</Button>);

    await user.click(screen.getByRole('button', { name: '저장' }));
    expect(onClick).toHaveBeenCalledOnce();
  });

  it('비활성 버튼은 클릭을 전달하지 않는다', async () => {
    const onClick = vi.fn();
    const user = userEvent.setup();
    render(
      <Button disabled onClick={onClick}>
        저장
      </Button>,
    );

    const button = screen.getByRole('button', { name: '저장' });
    expect(button).toBeDisabled();
    await user.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it('asChild는 자식 링크에 버튼 속성을 전달한다', () => {
    render(
      <Button asChild>
        <a href="/help">도움말</a>
      </Button>,
    );

    const link = screen.getByRole('link', { name: '도움말' });
    expect(link).toHaveAttribute('href', '/help');
    expect(link).toHaveClass('inline-flex');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});
