import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import { fileURLToPath, URL } from 'node:url'

// 项目根目录（本文件所在目录）
const rootDir = fileURLToPath(new URL('.', import.meta.url))

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  // Vite 不会把 .env* 注入 process.env；必须用 loadEnv 读，否则 .env.local 里的
  // VITE_PROXY_TARGET 会被静默忽略（文档写的是改这个变量）
  const env = loadEnv(mode, rootDir, 'VITE_')

  return {
    plugins: [react()],
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    server: {
      port: 5173,
      host: true,
      // 开发环境把 /api 代理到本地后端，避免跨域
      proxy: {
        '/api': {
          target: env.VITE_PROXY_TARGET ?? 'http://127.0.0.1:8000',
          changeOrigin: true,
        },
      },
    },
    build: {
      outDir: 'dist',
      sourcemap: false,
    },
  }
})
