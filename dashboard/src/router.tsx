import { createBrowserRouter } from 'react-router';
import { SessionPage } from '@/features/auth/SessionPage';

export const router = createBrowserRouter([
  {
    path: '/',
    element: <SessionPage />,
  },
]);
