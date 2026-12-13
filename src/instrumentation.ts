// Runs once when a Hearth server process starts (Next's instrumentation hook).
// The one thing Hearth does on its own clock lives here: the lights'
// schedules (src/lib/govee/schedules.ts). Only in the Node.js runtime.

export async function register(): Promise<void> {
  if (process.env.NEXT_RUNTIME !== "nodejs") return;
  const { startLightScheduler } = await import("@/lib/govee/schedules");
  startLightScheduler();
}
