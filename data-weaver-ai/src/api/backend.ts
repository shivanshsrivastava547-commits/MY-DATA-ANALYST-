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

// If the stored JWT has expired (24h), clear the stale session and send the
// user back to the login page instead of showing confusing 401 errors.
backend.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response?.status === 401) {
      authService.removeToken();
      localStorage.removeItem("jwt_user_email");
      localStorage.removeItem("jwt_user_id");
      if (!window.location.pathname.startsWith("/auth")) {
        window.location.assign("/auth");
      }
    }
    return Promise.reject(error);
  }
);
