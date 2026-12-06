import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const target = process.env.RICHMAN_API_TARGET || process.env.RICHMAN_STOCKS_API_TARGET || 'http://127.0.0.1:8000';
const proxy = {
  '/api/v1/live/': { target, ws: true },
  '/api': { target, changeOrigin: true },
};

export default defineConfig({
  plugins: [react()],
  server: { proxy },
  preview: { proxy },
});
