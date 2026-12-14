/** 서버 시각을 한국어 날짜·시간으로 표시하고 값이 없으면 안내 문구를 반환한다. */
export const fmt = (date: string | null) =>
  date
    ? new Intl.DateTimeFormat('ko-KR', { dateStyle: 'medium', timeStyle: 'short' }).format(
        new Date(date),
      )
    : '기록 없음';

export const label: Record<string, string> = {
  collecting: '초기 수집 중',
  watching: '감시 중',
  recovering: '순서 복구 중',
  error: '오류',
  created: '생성',
  modified: '수정',
  deleted: '삭제',
  rollback: '롤백',
  skipped: '순서 건너뜀',
};

/** 이름의 첫 글자를 숫자·영어·한글·기타 순서의 정렬 그룹으로 분류한다. */
function group(name: string) {
  return /^[0-9]/.test(name)
    ? 0
    : /^[a-z]/i.test(name)
      ? 1
      : /^[가-힣ㄱ-ㅎㅏ-ㅣ]/.test(name)
        ? 2
        : 3;
}

/** 이름을 문자 그룹 순으로 정렬하고 같은 그룹에서는 한국어 이름순으로 비교한다. */
export function compare(a: string, b: string) {
  return (
    group(a) - group(b) ||
    a.localeCompare(b, 'ko', { numeric: true, sensitivity: 'base' }) ||
    (a < b ? -1 : a > b ? 1 : 0)
  );
}
