import { QueryClientProvider } from '@tanstack/react-query';
import { RouterProvider } from 'react-router/dom';
import { queryClient } from '@/lib/query-client';
import { router } from '@/router';

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <div className="grid min-h-screen bg-surface-2">
        <RouterProvider router={router} />
      </div>
    </QueryClientProvider>
  );
}
