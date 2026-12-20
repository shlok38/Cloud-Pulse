import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` (port 5173) forwards /api to the backend, like nginx does in Docker.
export default defineConfig({
  plugins: [react()],
  // Recharts makes the single bundle ~550 kB; fine for a local demo.
  build: { chunkSizeWarningLimit: 800 },
  server: {
    port: 5173,
    proxy: {
      "/api": process.env.VITE_API_PROXY || "http://localhost:8000",
    },
  },
});
