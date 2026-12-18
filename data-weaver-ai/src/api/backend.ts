import axios from "axios";
import { authService } from "@/services/authService";

export const backend = axios.create({
  baseURL: import.meta.env.VITE_BACKEND_URL ?? "https://data-analytics-agent-7w17.onrender.com/",
  headers: {
    "Content-Type": "application/json",
  },
});

backend.interceptors.request.use((config) => {
  const token = authService.getStoredToken();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});
