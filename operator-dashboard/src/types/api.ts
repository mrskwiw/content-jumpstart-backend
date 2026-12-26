export interface User {
  id: string;
  email: string;
  fullName: string;
  isSuperuser: boolean;
  isActive: boolean;
  createdAt: string;
  updatedAt?: string;
}

export interface LoginRequest {
  email: string;
  password: string;
  totp_code?: string;
}

/** Body of `POST /api/auth/register` (backend `UserCreate`). */
export interface RegisterRequest {
  email: string;
  password: string;
  full_name: string;
}

/**
 * Body of `POST /api/auth/login` and `/register` (backend `LoginResponse`).
 * Tokens are never in the body: the session lives in httpOnly cookies (AUTH-COOKIES).
 */
export interface LoginResponse {
  user: User;
  mfa_setup_required?: boolean;
}

export interface RefreshTokenRequest {
  refresh_token: string;
}

export interface ApiError {
  detail: string;
  status_code?: number;
}
