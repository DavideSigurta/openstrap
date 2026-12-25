import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles/app.css';
import { App } from './App';
import { I18nProvider } from './lib/i18n';

const rootEl = document.getElementById('root');
if (!rootEl) {
  throw new Error('Root container not found');
}

createRoot(rootEl).render(
  <StrictMode>
    <I18nProvider>
      <App />
    </I18nProvider>
  </StrictMode>,
);
