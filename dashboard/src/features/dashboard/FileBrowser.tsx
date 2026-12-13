import type { UseQueryResult } from '@tanstack/react-query';
import { ArrowLeft, ChevronRight, FileText, Folder, FolderOpen } from 'lucide-react';
import type { FileItem } from '@/types/models';
import { compare } from './display';

type FileBrowserProps = {
  selectedEquipment: string;
  folder: string[];
  setFolder: (folder: string[]) => void;
  files: UseQueryResult<{ files: FileItem[] }, Error>;
  fileId: number | null;
  setFileId: (id: number) => void;
};

export function FileBrowser({
  selectedEquipment,
  folder,
  setFolder,
  files,
  fileId,
  setFileId,
}: FileBrowserProps) {
  const prefix = folder.length ? `${folder.join('/')}/` : '';
  const dirs = new Set<string>();
  const visible: FileItem[] = [];

  for (const item of files.data?.files || []) {
    if (!item.path.startsWith(prefix)) continue;
    const tail = item.path.slice(prefix.length);
    if (tail.includes('/')) dirs.add(tail.split('/')[0]);
    else visible.push(item);
  }

  const entries = [
    ...[...dirs].map((name) => ({ kind: 'folder' as const, name })),
    ...visible.map((item) => ({
      kind: 'file' as const,
      name: item.path.slice(prefix.length),
      item,
    })),
  ].sort((a, b) => compare(a.name, b.name) || a.kind.localeCompare(b.kind));

  const handleRootSelect = () => {
    setFolder([]);
  };

  const handleBreadcrumbSelect = (index: number) => {
    setFolder(folder.slice(0, index + 1));
  };

  const handleParentFolderSelect = () => {
    setFolder(folder.slice(0, -1));
  };

  const handleFolderSelect = (name: string) => {
    setFolder([...folder, name]);
  };

  const handleFileSelect = (id: number) => {
    setFileId(id);
  };

  return (
    <section className="panel">
      <div className="flex items-center justify-between gap-3 border-b border-surface-4 px-5 py-[18px] [&_h3]:text-[15px] [&_h3]:font-bold">
        <div>
          <h3>{selectedEquipment} 데이터</h3>
          <p className="mt-1.5 text-caption leading-[1.6] text-ink-3">서버에 기록된 경로</p>
        </div>
        <FolderOpen size={19} className="text-ink-3" />
      </div>
      <div className="flex flex-wrap items-center gap-tiny bg-surface-2 px-standard py-3 text-caption text-ink-3 [&_button]:border-0 [&_button]:bg-transparent [&_button]:p-0.5 [&_button]:text-ink-2 [&_button:hover]:text-brand-2">
        <button onClick={handleRootSelect}>{selectedEquipment}</button>
        {folder.map((part, i) => (
          <span key={i} className="inline-flex items-center">
            <ChevronRight size={13} />
            <button onClick={() => handleBreadcrumbSelect(i)}>{part}</button>
          </span>
        ))}
      </div>
      <div className="px-5 py-standard" data-testid="file-browser">
        {folder.length > 0 && (
          <button
            className="flex w-full items-center gap-3 rounded-lg border-0 bg-transparent p-3 text-left text-ink-2 hover:bg-brand-4 hover:text-brand-1"
            onClick={handleParentFolderSelect}
          >
            <ArrowLeft size={17} />
            <span data-testid="file-row-name" className="min-w-0 flex-1 truncate font-semibold">
              상위 폴더
            </span>
          </button>
        )}
        {files.isPending && (
          <div className="p-[25px] text-center text-ink-3">파일을 불러오는 중입니다…</div>
        )}
        {files.isError && (
          <div className="notice" role="alert">
            파일을 불러오지 못했습니다: {files.error.message}
          </div>
        )}
        {entries.map((entry) => (
          <button
            key={entry.kind === 'folder' ? `folder:${entry.name}` : `file:${entry.item.id}`}
            className={`flex w-full items-center gap-3 rounded-lg border-0 p-3 text-left text-ink-2 hover:bg-brand-4 hover:text-brand-1 ${entry.kind === 'file' && fileId === entry.item.id ? 'bg-brand-4 text-brand-1' : 'bg-transparent'}`}
            onClick={() =>
              entry.kind === 'folder'
                ? handleFolderSelect(entry.name)
                : handleFileSelect(entry.item.id)
            }
          >
            {entry.kind === 'folder' ? <Folder size={18} /> : <FileText size={18} />}
            <span data-testid="file-row-name" className="min-w-0 flex-1 truncate font-semibold">
              {entry.name}
            </span>
            {entry.kind === 'file' && entry.item.sourceState === 'deleted' && (
              <span className="badge bg-danger-4 text-danger-1">삭제됨</span>
            )}
            {entry.kind === 'file' &&
              entry.item.sourceState === 'unknown' &&
              entry.item.activeVersionId === null && (
                <span className="badge bg-surface-3 text-ink-3">상태 미확인</span>
              )}
            <ChevronRight size={15} />
          </button>
        ))}
        {!files.isPending && !files.isError && dirs.size === 0 && visible.length === 0 && (
          <div className="empty">
            <FolderOpen size={28} />
            <strong>이 위치에 수집된 파일이 없습니다</strong>
            <span>파일이 수집되면 여기에 표시됩니다.</span>
          </div>
        )}
      </div>
    </section>
  );
}
