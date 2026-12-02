import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { App } from './App';
import { ToastProvider } from './components/Toast';
import { routerFuture } from './lib/routerFuture';
import { ChatStreamProvider } from './stores/ChatStreamProvider';
import './styles/index.css';

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false } },
});

const root = document.getElementById('root');
if (!root) throw new Error('Missing #root element');

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <ChatStreamProvider>
        <ToastProvider>
          <BrowserRouter future={routerFuture}>
            <App />
          </BrowserRouter>
        </ToastProvider>
      </ChatStreamProvider>
    </QueryClientProvider>
  </StrictMode>,
);
