import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The UI calls relative paths. In development Vite forwards them to FastAPI; in Docker both share one origin.
const api = "http://127.0.0.1:8000";
const paths = ["/chat", "/rag", "/prompts", "/eval", "/finetuning", "/health", "/config"];

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: Object.fromEntries(paths.map((path) => [path, api])) },
});
