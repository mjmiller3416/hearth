import { LightsView } from "@/components/lights/LightsView";
import { requireAuthorizedPage } from "@/lib/auth";

// Lights: the household's Govee lights, one tile per room. Reached from the
// Lights tab in the wall's dock. The auth guard MUST stay the first statement.
export default async function LightsPage() {
  await requireAuthorizedPage();
  return <LightsView />;
}
