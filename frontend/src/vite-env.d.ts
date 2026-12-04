/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Backend origin when it is not same-origin (e.g. https://support-api.example.com). Unset in dev. */
  readonly VITE_API_BASE_URL?: string;
  /** "true" runs the in-browser mock agent with demo data, no backend or sign-in. */
  readonly VITE_USE_MOCK?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
