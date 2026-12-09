// Govee settings. SERVER-ONLY.
//
// GOVEE_API_KEY is the household's Govee developer key (Govee Home app,
// Profile, Settings, Apply for API Key; asking for a new key switches the old
// one off, and the Ember bridge on the home server holds the same key, so a new
// key goes to both). Without it the Lights page says the lights aren't
// connected and nothing is fetched.

/** The Govee developer key, or "" when the lights aren't set up. */
export function goveeKey(): string {
  return process.env.GOVEE_API_KEY?.trim() ?? "";
}

/** True in development when HEARTH_LIGHTS_MOCK=1: pretend lights, kept in memory, no network. */
export function lightsMockOn(): boolean {
  return process.env.NODE_ENV !== "production" && process.env.HEARTH_LIGHTS_MOCK === "1";
}

/** Govee's API address. GOVEE_API_URL can point it at a fake in development only. */
export function goveeBaseUrl(): string {
  const override = process.env.GOVEE_API_URL?.trim();
  if (override && process.env.NODE_ENV !== "production") return override.replace(/\/+$/, "");
  return "https://openapi.api.govee.com";
}
