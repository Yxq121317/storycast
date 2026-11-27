import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 开发期把 /api 与 /assets 代理到本地 FastAPI（http://127.0.0.1:8000）；
// 生产构建由后端挂载 frontend/dist（同源，无需代理）。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/assets': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 900,
    // 后端把 /assets 用来托管生成素材（角色图/抠图），前端构建产物必须换一个目录，
    // 否则生产模式（后端直接托管 dist）会被 /assets 静态挂载抢先匹配。
    assetsDir: 'static',
  },
});
