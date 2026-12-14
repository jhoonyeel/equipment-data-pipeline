import { describe, expect, it } from 'vitest';
import { compare } from './display';

describe('파일 이름 정렬', () => {
  it('기본 비교에서 같은 이름은 입력 순서와 무관하게 정렬한다', () => {
    const names = ['a2', 'a02', 'A2', '나', '가', '10', '2'];
    const expected = ['2', '10', 'A2', 'a02', 'a2', '가', '나'];

    expect([...names].sort(compare)).toEqual(expected);
    expect([...names].reverse().sort(compare)).toEqual(expected);
  });
});
