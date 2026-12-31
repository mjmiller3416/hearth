import { toResponse } from "@/lib/action";
import { takeAmazonText } from "@/lib/amazon/actions";
import { requireAmazonToken } from "@/lib/amazon/auth";

// POST /api/amazon/outbox : { count, text }. Mitchell's iPhone shortcut asks for
// the next text to send to Alexa Shopping (its own token). What it is handed is
// marked sent there and then, so no thing is ever texted twice; `text` is ""
// when there is nothing to send.
export const dynamic = "force-dynamic";

export async function POST(req: Request) {
  const denied = await requireAmazonToken(req);
  if (denied) return denied;
  return toResponse(await takeAmazonText());
}
